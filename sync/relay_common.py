#!/usr/bin/env python3
from __future__ import annotations
"""Mac Studio 三家 24/7 中继共享工具库（relay_common.py · Butler v4 真流式版）。
提供：
  - 脱敏防火墙（redact）
  - 极速唤醒 + 停止信号查询（fetch_signals / check_aborted）
  - 内存级真流式推送器 StreamReporter（逐字草稿 + 工具步骤时间线 + 思考预览 + 完成轨迹持久化）
  - Multica 附件安全落地
  - 全员对话共享摘要刷新
"""
import datetime
import hashlib
import hmac
import json
import os
import pathlib
import re
import signal
import subprocess
import time
import threading
import urllib.parse
import urllib.request

HOME = pathlib.Path.home()
HUB_DIR = HOME / "brain-hub"
HUB_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR = HUB_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
try:
    os.chmod(UPLOAD_DIR, 0o700)
except Exception:
    pass

CONTEXT_FILE = HUB_DIR / "BRAIN_CONTEXT.md"
DIGEST_FILE = HUB_DIR / "ALL_CHATS_DIGEST.md"

MULTICA_CANDIDATES = [
    str(HOME / ".local/bin/multica"),
    "/Applications/Multica.app/Contents/Resources/app.asar.unpacked/resources/bin/multica",
]
MULTICA_BIN = next((p for p in MULTICA_CANDIDATES if os.path.exists(p)), MULTICA_CANDIDATES[0])
MULTICA_PROFILE = "desktop-api.multica.ai"
MULTICA_WS = "00000000-0000-4000-8000-000000000057"
CHAT_PROJECT = "00000000-0000-4000-8000-000000000058"

BUTLER_BASE = os.environ.get("BUTLER_BASE_URL", "https://butler.example.com").rstrip("/")
INGEST_URL = os.environ.get("BUTLER_INGEST_URL", f"{BUTLER_BASE}/api/ingest")
STREAM_URL = os.environ.get("BUTLER_STREAM_URL", f"{BUTLER_BASE}/api/relay/stream")
ABORTS_URL = os.environ.get("BUTLER_ABORTS_URL", f"{BUTLER_BASE}/api/relay/aborts")
SECRET_FILE = HOME / ".config/butler-sync/ingest-secret"

_PRIV_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")
_SEC_PATS = [
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{14,}"),
    re.compile(r"\bbsid=[A-Za-z0-9._-]+"),
]
_IPV4_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
_CREDENTIAL_FIELD = r"密钥|\b(?:password|passwd|secret|access[_-]?token|refresh[_-]?token|api[_-]?key|cookie)"
_KV_SEC_RE = re.compile(
    rf"(?i)({_CREDENTIAL_FIELD})\s*([:：=])\s*"
    # A quoted value may span lines. Unquoted key fragments can be separated by a space or a line wrap.
    r"""(?:"(?:\\[\s\S]|[^"\\])*(?:"|\\?\Z)|'(?:\\[\s\S]|[^'\\])*(?:'|\\?\Z)|`[^`]*(?:`|\Z)|"""
    r"""[^\s'"`]+(?:(?<![,;，；。])(?:[ \t]*\r?\n[ \t]*|[ \t]+)"""
    rf"""(?!(?:{_CREDENTIAL_FIELD})\s*[:：=])(?=[!-~])[^\s'"`]+)*)""")
_URL_CHARS = r"""[^\s<>"'`()，。；、）】]"""
_SUB_URL_RE = re.compile(
    rf"((?:订阅(?:链接|地址)?)\s*[:：=]?\s*)https?://{_URL_CHARS}+"
    rf"|https?://{_URL_CHARS}+?/(?:sub|subscribe|subscription)(?=[/?#]){_URL_CHARS}+", re.I)
_DIGITS = r"\d零〇幺一二两三四五六七八九"
_PASSWORD_CHAR = rf"[A-Za-z{_DIGITS}!@#$%^&*_+=.\-]"
_SEPARATORS = r"[\s、，,;；·・•‧/／]"
_SPOKEN_NUMBER = rf"[{_DIGITS}](?:{_SEPARATORS}*[{_DIGITS}]){{3,}}(?:\s*个\s*[{_DIGITS}])?"
# Leave counts such as 四个人 intact; 四个七 is handled by the spoken-repeat rule.
_SEPARATED_DIGIT = rf"{_SEPARATORS}+(?![{_DIGITS}十]+\s*个)[{_DIGITS}]"
_PASSWORD_UNIT = rf"(?:{_PASSWORD_CHAR}|{_SEPARATED_DIGIT})"
# Speech recognition may split a Latin prefix into short tokens. Only join
# those tokens when followed by digits, without changing the existing rule.
_SHORT_LATIN_PREFIX = r"(?:[A-Za-z]{1,3}[ \t]+)+"
_SHORT_SPOKEN_PASS = rf"{_SHORT_LATIN_PREFIX}(?![{_DIGITS}十]+\s*个)[{_DIGITS}]{_PASSWORD_UNIT}*"
_CN_PASS_RE = re.compile(
    r"((?:密码|口令)(?:\s*(?:是|为|设为|设成|改成|改为|[:：=]))?\s*)"
    # Count at least four value characters. A separator belongs to the value only before a spoken digit.
    rf"(?:(?P<short>{_SHORT_SPOKEN_PASS})"
    rf"|(?:{_SPOKEN_NUMBER}|{_PASSWORD_CHAR}{_PASSWORD_UNIT}{{3}}){_PASSWORD_UNIT}*)")


def _mask_cn_pass(m: re.Match) -> str:
    short = m.group("short")
    if short is not None and len(re.findall(_PASSWORD_CHAR, short)) < 4:
        return m.group(0)
    return m.group(1) + "[已隐藏]"

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_PASS_WORD_RE = re.compile(r"(?i)密码|口令|password|passwd")
_SPOKEN_REPEAT_RE = re.compile(r"[\d零一二两三四五六七八九十]{1,3}\s*个\s*[\d零一二两三四五六七八九](?![.A-Za-z])")


def redact(text: str) -> str:
    s = _PRIV_RE.sub("[私钥已隐藏]", str(text or ""))
    for pat in _SEC_PATS:
        s = pat.sub("[凭证已隐藏]", s)
    s = _SUB_URL_RE.sub(r"\1[订阅链接已隐藏]", s)
    s = _KV_SEC_RE.sub(r"\1\2[已隐藏]", s)
    s = _EMAIL_RE.sub("[邮箱已隐藏]", s)
    s = _CN_PASS_RE.sub(_mask_cn_pass, s)
    if _PASS_WORD_RE.search(s):
        s = _SPOKEN_REPEAT_RE.sub(lambda m: "[已隐藏]" if _PASS_WORD_RE.search(s[max(0, m.start() - 20):m.end() + 20]) else m.group(0), s)

    def mask_ip(m: re.Match) -> str:
        a, b, c, d = (int(m.group(i)) for i in range(1, 5))
        if any(x > 255 for x in (a, b, c, d)):
            return m.group(0)
        if a in (0, 10, 127, 255) or a <= 9 or (a == 192 and b == 168) or (a == 172 and 16 <= b <= 31) or (a == 100 and 64 <= b <= 127):
            return m.group(0)
        return "[IP已隐藏]"

    return _IPV4_RE.sub(mask_ip, s).strip()


def iso_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def log(*args):
    print(iso_now(), *args, flush=True)


def _hmac_headers(body: bytes) -> dict:
    secret = SECRET_FILE.read_text(encoding="utf-8").strip().encode("utf-8")
    ts = str(int(time.time() * 1000))
    sig = hmac.new(secret, ts.encode("utf-8") + b"." + body, hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json; charset=utf-8",
        "x-butler-ts": ts,
        "x-butler-sig": sig,
    }


def mc(*args, stdin_text: str | None = None):
    env = dict(os.environ, MULTICA_WORKSPACE_ID=MULTICA_WS)
    env["PATH"] = f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    r = subprocess.run(
        [MULTICA_BIN, "--profile", MULTICA_PROFILE, *args, "--output", "json"],
        input=stdin_text,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    if r.returncode != 0:
        raise RuntimeError(f"multica {' '.join(args[:3])} failed: {r.stderr[:240]}")
    return json.loads(r.stdout) if r.stdout.strip() else None


def push_status(target_key: str, thinking: bool, progress: str = "", model: str = "", started_at: str | None = None) -> dict:
    try:
        tr = {
            "status": "online",
            "thinking": thinking,
            "progress": progress if thinking else "",
            "lastActive": iso_now(),
        }
        if model:
            tr["model"] = model
        if started_at is not None:
            tr["startedAt"] = started_at
        elif not thinking:
            tr["startedAt"] = None
        body = json.dumps({"transcripts": {target_key: tr}}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(INGEST_URL, data=body, method="POST", headers=_hmac_headers(body))
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
    except Exception as e:
        log("push_status err:", target_key, e)
        return {}


def _request_signal_snapshot(cursor: str = "", wait_ms: int = 0) -> dict:
    url = ABORTS_URL
    if cursor and wait_ms:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(
            {"cursor": cursor, "wait_ms": wait_ms})
    req = urllib.request.Request(url, method="GET", headers=_hmac_headers(b""))
    with urllib.request.urlopen(req, timeout=5 + wait_ms / 1000) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
    if not isinstance(data, dict) or data.get("ok") is not True:
        raise ValueError("invalid relay signal response")
    return data


def fetch_signals_v2() -> tuple[dict, dict, dict]:
    """Immediate canonical lookup for active turn cancellation; never wait."""
    try:
        data = _request_signal_snapshot()
        return data.get("aborts") or {}, data.get("wakes") or {}, data.get("steers") or {}
    except Exception:
        return {}, {}, {}


class _IdleSignalSubscriber:
    """One long-poll connection per relay process, shared by its idle channels.

    Fall back to the former sub-second polling cadence when talking to an old
    server, a busy server, or during reconnect. Active cancellation still uses
    the immediate authenticated lookup above.
    """
    def __init__(self, request=_request_signal_snapshot):
        self.request = request
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.snapshot = ({}, {})
        self.cursor = ""

    def _poll(self) -> float:
        start = time.monotonic()
        previous = self.cursor
        try:
            data = self.request(previous, 25_000 if previous else 0)
            cursor = data.get("cursor")
            self.cursor = cursor if isinstance(cursor, str) and 0 < len(cursor) <= 128 else ""
            with self.lock:
                self.snapshot = (data.get("aborts") or {}, data.get("wakes") or {})
            # A changed version is immediately followed by another long poll.
            # No version / premature same-version reply: pace as in legacy mode.
            if self.cursor and self.cursor != previous:
                return 0.0
        except Exception:
            self.cursor = ""
            with self.lock:
                self.snapshot = ({}, {})
        return max(0.0, 0.6 - (time.monotonic() - start))

    def _run(self):
        while not self.stop.is_set():
            self.stop.wait(self._poll())

    def read(self) -> tuple[dict, dict]:
        with self.lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._run,
                                               name="relay-idle-signals", daemon=True)
                self.thread.start()
            # Callers may retain a mapping; the subscriber only swaps snapshots.
            return self.snapshot


_IDLE_SIGNALS = _IdleSignalSubscriber()


def fetch_signals() -> tuple[dict, dict]:
    """Idle wake lookup, sharing one authenticated long poll per process."""
    return _IDLE_SIGNALS.read()


def check_turn_signal(target_key: str, since_ms: int) -> str:
    """检查当前轮次是否收到实时引导转向（steer）或手动中止（abort）。返回 'steer' | 'abort' | ''。"""
    aborts, _, steers = fetch_signals_v2()
    if int(steers.get(target_key) or 0) >= since_ms:
        return "steer"
    if int(aborts.get(target_key) or 0) >= since_ms:
        return "abort"
    return ""


def check_aborted(target_key: str, since_ms: int) -> bool:
    return check_turn_signal(target_key, since_ms) == "abort"


class StreamReporter:
    """真流式推送器：向 Butler VPS /api/relay/stream 推送逐字草稿、实时工具步骤轨迹与思考预览。"""

    def __init__(self, target_key: str, model_label: str, started_iso: str, turn_start_ms: int):
        self.target_key = target_key
        self.model_label = model_label
        self.started_iso = started_iso
        self.turn_start_ms = turn_start_ms
        self.run_id = f"run-{turn_start_ms}"
        self.status_text = "正在分析指令…"
        self.thinking_text = ""
        self.draft_text = ""
        self.steps: list[dict] = []
        self._step_started: dict[str, float] = {}
        self.usage: dict | None = None
        self.aborted = False
        self.steered = False
        self._last_flush = 0.0
        self._dirty = False

    def set_status(self, text: str, force: bool = False) -> bool:
        clean_t = redact(text)[:220]
        if clean_t and clean_t != self.status_text:
            self.status_text = clean_t
            self._dirty = True
        return self.flush(force=force)

    def start_step(self, step_id: str, kind: str, title: str, detail: str = "") -> bool:
        sid = str(step_id or f"s-{len(self.steps)}")[:48]
        now = time.time()
        # 自动结束同类型未收尾的旧 running 步骤（避免长串卡在 running）
        for s in self.steps:
            if s["status"] == "running" and s["id"] != sid and kind != "parallel":
                s["status"] = "done"
                st0 = self._step_started.get(s["id"])
                if st0:
                    s["ms"] = max(1, int((now - st0) * 1000))
        existing = next((s for s in self.steps if s["id"] == sid), None)
        d_clean = redact(detail).replace("\n", " ")[:220] if detail else ""
        t_clean = redact(title)[:100]
        if existing:
            existing["title"] = t_clean
            if d_clean:
                existing["detail"] = d_clean
            existing["status"] = "running"
        else:
            self.steps.append({
                "id": sid,
                "kind": kind[:24],
                "title": t_clean,
                "detail": d_clean,
                "status": "running",
                "ms": None,
            })
            self._step_started[sid] = now
            if len(self.steps) > 40:
                self.steps = self.steps[-40:]
        self.status_text = f"{t_clean}{(' · ' + d_clean[:48]) if d_clean else ''}"
        self._dirty = True
        return self.flush(force=True)

    def finish_step(self, step_id: str, status: str = "done", detail: str | None = None, duration_ms: int | None = None) -> bool:
        sid = str(step_id)[:48]
        now = time.time()
        for s in reversed(self.steps):
            if s["id"] == sid:
                s["status"] = "err" if status == "err" else "done"
                if detail is not None:
                    s["detail"] = redact(detail).replace("\n", " ")[:220]
                if duration_ms is not None:
                    s["ms"] = max(0, int(duration_ms))
                elif sid in self._step_started:
                    s["ms"] = max(1, int((now - self._step_started[sid]) * 1000))
                self._dirty = True
                break
        return self.flush(force=False)

    def finish_all_running(self):
        now = time.time()
        for s in self.steps:
            if s["status"] == "running":
                s["status"] = "done"
                st0 = self._step_started.get(s["id"])
                if st0 and s.get("ms") is None:
                    s["ms"] = max(1, int((now - st0) * 1000))

    def append_thinking(self, delta: str) -> bool:
        if not delta:
            return self.aborted
        self.thinking_text = (self.thinking_text + delta)[-1500:]
        self._dirty = True
        return self.flush(force=False)

    def append_text(self, delta: str) -> bool:
        if not delta:
            return self.aborted
        self.draft_text = (self.draft_text + delta)[-30000:]
        self.status_text = "正在回复…"
        self._dirty = True
        return self.flush(force=False)

    def set_text(self, text: str) -> bool:
        if not text:
            return self.aborted
        self.draft_text = text[-30000:]
        self.status_text = "正在回复…"
        self._dirty = True
        return self.flush(force=False)

    def set_usage(self, usage: dict):
        if isinstance(usage, dict) and usage:
            self.usage = usage
            self._dirty = True

    def flush(self, force: bool = False) -> bool:
        now = time.time()
        if not force:
            if not self._dirty and (now - self._last_flush < 2.2):
                return self.aborted
            if self._dirty and (now - self._last_flush < 0.28):
                return self.aborted
        self._last_flush = now
        self._dirty = False
        payload = {
            "target": self.target_key,
            "active": True,
            "runId": self.run_id,
            "startedAt": self.started_iso,
            "model": self.model_label,
            "statusText": self.status_text,
            "thinkingText": redact(self.thinking_text) if self.thinking_text else "",
            "draftText": redact(self.draft_text) if self.draft_text else "",
            "steps": self.steps[-30:],
            "usage": self.usage,
        }
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(STREAM_URL, data=body, method="POST", headers=_hmac_headers(body))
            with urllib.request.urlopen(req, timeout=5) as resp:
                r = json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
            if r.get("steered") and int(r.get("steerTs") or 0) >= self.turn_start_ms:
                self.steered = True
            elif r.get("aborted") and int(r.get("abortTs") or 0) >= self.turn_start_ms:
                self.aborted = True
        except Exception:
            pass
        return self.aborted or self.steered

    def build_steer_handoff_context(self) -> str:
        """提取被实时引导打断瞬间已完成的步骤与草稿片段，确保新轮次 0 失忆无缝转向。"""
        parts: list[str] = []
        if self.steps:
            step_lines = [f"- {s.get('title')}{(' (' + s['detail'][:80] + ')') if s.get('detail') else ''}" for s in self.steps[-10:]]
            parts.append("上一轮中途已执行的动作：\n" + "\n".join(step_lines))
        if self.draft_text and len(self.draft_text.strip()) >= 12:
            parts.append("上一轮中途刚写到一半的草稿片段：\n" + redact(self.draft_text.strip())[-3000:])
        return "\n\n".join(parts)

    def reset_for_steer(self, steer_summary: str):
        """无缝重置流式状态机进入实时引导新轮次（不断开 SSE 流、不闪现空闲态）。"""
        self.finish_all_running()
        self.turn_start_ms = int(time.time() * 1000)
        self.aborted = False
        self.steered = False
        self.draft_text = ""
        self.thinking_text = ""
        sid = f"steer-{len(self.steps) + 1}"
        self.start_step(sid, "system", "⚡ 收到实时引导，立即转向", steer_summary[:100])
        self.finish_step(sid, "done", steer_summary[:100], 0)
        self.status_text = "⚡ 已按你的最新引导转向执行…"
        self._dirty = True
        self.flush(force=True)

    def close(self):
        try:
            body = json.dumps({"target": self.target_key, "active": False}, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(STREAM_URL, data=body, method="POST", headers=_hmac_headers(body))
            with urllib.request.urlopen(req, timeout=5):
                pass
        except Exception:
            pass

    def trace_footer(self) -> str:
        self.finish_all_running()
        dur_sec = round(max(0.1, (time.time() * 1000 - self.turn_start_ms) / 1000.0), 1)
        compact_steps = [
            {
                "kind": s["kind"],
                "title": s["title"],
                "detail": s["detail"][:120],
                "status": s["status"],
                "ms": s["ms"],
            }
            for s in self.steps[-24:]
        ]
        if not compact_steps and not self.usage and dur_sec < 2.0:
            return ""
        meta = {
            "model": self.model_label,
            "durationSec": dur_sec,
            "steps": compact_steps,
            "usage": self.usage,
        }
        raw = json.dumps(meta, ensure_ascii=False, separators=(",", ":"))
        # 避免破坏 HTML 注释边界
        raw = raw.replace("-->", "->")
        return f"\n\n<!-- butler-trace:{raw} -->"


def terminate_proc(proc: subprocess.Popen):
    if proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    for _ in range(30):
        if proc.poll() is not None:
            return
        time.sleep(0.1)
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _prune_old_uploads(max_age_sec: int = 7 * 86400):
    cutoff = time.time() - max_age_sec
    try:
        for p in UPLOAD_DIR.iterdir():
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
    except Exception:
        pass


def download_attachments(comments: list[dict]) -> list[dict]:
    """将 Multica 评论中的图片/文件附件下载到本地 /Users/studio/brain-hub/uploads/（0700）。
    优先使用 `multica attachment download <id>` 自动走鉴权签名链接（修复 CLI 返回相对路径 /api/attachments/... 漏下载的问题），失败再回退直连 URL。
    """
    _prune_old_uploads()
    saved = []
    env = dict(os.environ, MULTICA_WORKSPACE_ID=MULTICA_WS)
    env["PATH"] = f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    for c in comments:
        cid_short = str(c.get("id") or "x")[:8]
        for idx, att in enumerate(c.get("attachments") or []):
            att_id = str(att.get("id") or "").strip()
            raw_name = str(att.get("filename") or f"attachment-{idx}.bin")
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name).strip("._") or f"att-{idx}.bin"
            ctype = str(att.get("content_type") or "")
            is_img = ctype.startswith("image/") or safe_name.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif"))
            dest = UPLOAD_DIR / f"{int(time.time())}-{cid_short}-{idx}-{safe_name}"

            ok = False
            if att_id:
                tmp_sub = UPLOAD_DIR / f".dl-{int(time.time() * 1000)}-{idx}"
                try:
                    tmp_sub.mkdir(parents=True, exist_ok=True)
                    r = subprocess.run(
                        [MULTICA_BIN, "--profile", MULTICA_PROFILE, "attachment", "download", att_id, "-o", str(tmp_sub)],
                        capture_output=True,
                        text=True,
                        env=env,
                        timeout=25,
                    )
                    files = [p for p in tmp_sub.iterdir() if p.is_file()] if tmp_sub.exists() else []
                    if r.returncode == 0 and files:
                        files[0].replace(dest)
                        os.chmod(dest, 0o600)
                        saved.append({"path": str(dest), "name": raw_name, "is_image": is_img})
                        ok = True
                except Exception as e:
                    log("multica attachment download fallback:", raw_name, e)
                finally:
                    try:
                        for p in tmp_sub.glob("*"):
                            p.unlink(missing_ok=True)
                        tmp_sub.rmdir()
                    except Exception:
                        pass
            if ok:
                continue

            # 回退：挑选以 https:// 开头的签名 URL 或直链
            cand_urls = [u for u in (att.get("download_url"), att.get("url"), att.get("markdown_url")) if isinstance(u, str) and u.startswith("https://")]
            for url in cand_urls:
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "ButlerStudioRelay/1.0"})
                    with urllib.request.urlopen(req, timeout=20) as resp:
                        data = resp.read(20 * 1024 * 1024)
                    dest.write_bytes(data)
                    os.chmod(dest, 0o600)
                    saved.append({"path": str(dest), "name": raw_name, "is_image": is_img})
                    break
                except Exception as e:
                    log("download attachment err:", raw_name, e)
    return saved


def _read_agy_recent(conv_id: str, limit: int = 10) -> list[tuple[str, str]]:
    base = HOME / ".gemini/antigravity-cli/brain" / conv_id / ".system_generated/logs"
    src = base / "transcript_full.jsonl"
    if not src.exists():
        src = base / "transcript.jsonl"
    if not src.exists():
        return []
    out = []
    try:
        for ln in src.read_text(encoding="utf-8", errors="ignore").splitlines():
            if "USER_INPUT" not in ln and "PLANNER_RESPONSE" not in ln:
                continue
            try:
                o = json.loads(ln)
            except Exception:
                continue
            src_k, typ, content = o.get("source"), o.get("type"), o.get("content")
            if not isinstance(content, str) or not content.strip():
                continue
            if src_k == "USER_EXPLICIT" and typ == "USER_INPUT":
                m = re.search(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>", content)
                if m:
                    t = redact(m.group(1))
                    if t and not t.startswith("（迁移"):
                        out.append(("负责人", t[:900]))
            elif src_k == "MODEL" and typ == "PLANNER_RESPONSE":
                t = redact(content)
                if t and not t.startswith("Tool is running"):
                    if out and out[-1][0] == "AI" and len(out[-1][1]) >= 30 and t.startswith(out[-1][1][:80]):
                        out[-1] = ("AI", t[:1100])
                    else:
                        out.append(("AI", t[:1100]))
    except Exception:
        pass
    return out[-limit:]


def _read_claude_recent(session_prefix: str, limit: int = 10) -> list[tuple[str, str]]:
    hdir = HOME / ".claude/projects/-Users-studio-OrbitCore"
    if not hdir.exists():
        return []
    path = next(iter(hdir.glob(f"{session_prefix}*.jsonl")), None)
    if not path:
        return []
    out = []
    try:
        st = path.stat()
        with open(path, "rb") as fp:
            if st.st_size > 1_800_000:
                fp.seek(st.st_size - 1_800_000)
                fp.readline()
            lines = fp.read().decode("utf-8", errors="ignore").splitlines()
        for ln in lines:
            if not ln.startswith("{"):
                continue
            try:
                o = json.loads(ln)
            except Exception:
                continue
            tp = o.get("type")
            if tp not in ("user", "assistant") or o.get("isSidechain"):
                continue
            msg = o.get("message") or {}
            content = msg.get("content")
            if isinstance(content, list):
                txt = "\n".join(x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") == "text")
            elif isinstance(content, str):
                txt = content
            else:
                txt = ""
            txt = txt.strip()
            if not txt:
                continue
            if tp == "user":
                if o.get("isMeta") or o.get("isCompactSummary") or o.get("rowSource") == "harness" or o.get("sourceToolUseID"):
                    continue
                if txt.startswith(("<task-notification", "<command-", "<local-command-", "<bash-", "This session is being continued")):
                    continue
                origin = o.get("origin") if isinstance(o.get("origin"), dict) else {}
                to = o.get("turnOrigin") or origin.get("kind") or ""
                if to and to != "human":
                    continue
                out.append(("负责人", redact(txt)[:900]))
            else:
                out.append(("AI", redact(txt)[:1100]))
    except Exception:
        pass
    return out[-limit:]


def refresh_all_chats_digest() -> pathlib.Path:
    """生成 /Users/studio/brain-hub/ALL_CHATS_DIGEST.md，优先嵌入 ~/shared-chats/DIGEST.md 供全主控随时同步。"""
    shared_digest = HOME / "shared-chats" / "DIGEST.md"
    if shared_digest.exists():
        try:
            content = shared_digest.read_text(encoding="utf-8", errors="ignore").strip()
            if len(content) > 120:
                tmp = DIGEST_FILE.with_suffix(".tmp")
                tmp.write_text(content + "\n", encoding="utf-8")
                tmp.replace(DIGEST_FILE)
                return DIGEST_FILE
        except Exception:
            pass

    try:
        import session_registry as _rc_reg
        b_id = _rc_reg.get_active_or_latest_id("butler") or "00000000-0000-4000-8000-000000000062"
        c_id = _rc_reg.get_active_or_latest_id("carbon") or "00000000-0000-4000-8000-000000000063"
        o_id = (_rc_reg.get_active_or_latest_id("oldmbp-opus") or "c8965948")[:8]
        f_id = (_rc_reg.get_active_or_latest_id("fable") or "7dbbd2a8")[:8]
    except Exception:
        b_id, c_id, o_id, f_id = "00000000-0000-4000-8000-000000000062", "00000000-0000-4000-8000-000000000063", "c8965948", "7dbbd2a8"

    sections = [
        (f"Butler（Gemini 4 Neon XHigh · {b_id[:8]}）", _read_agy_recent(b_id, 10)),
        (f"Carbon（Gemini 4 Carbon High · {c_id[:8]}）", _read_agy_recent(c_id, 10)),
        (f"Opus 主控（Claude Opus 5.5 · {o_id}）", _read_claude_recent(o_id, 10)),
        (f"Fable（Claude Fable 5.2 · {f_id}）", _read_claude_recent(f_id, 10)),
    ]
    lines = [
        "# Mac Studio 全员近期对话同步摘要",
        f"- 自动更新时间：{iso_now()}",
        "- 全机活跃对话总目录：`~/shared-chats/INDEX.md`，智能摘要：`~/shared-chats/DIGEST.md`，跨对话时间线：`~/shared-chats/RECENT_TIMELINE.md`。",
        "",
    ]
    for title, turns in sections:
        lines.append(f"## {title}")
        if not turns:
            lines.append("（暂无记录）")
        else:
            for role, txt in turns:
                one = re.sub(r"\n{3,}", "\n\n", txt).strip()
                lines.append(f"- **{role}**：{one}")
        lines.append("")
    tmp = DIGEST_FILE.with_suffix(".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    tmp.replace(DIGEST_FILE)
    return DIGEST_FILE
