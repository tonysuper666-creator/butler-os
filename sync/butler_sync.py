#!/usr/bin/env python3
from __future__ import annotations
"""Butler v3 本地脱敏同步器（零第三方依赖，Python 3.9+）。
支持两种模式：
  --mode newmbp : 在新 MBP 本地极速采集主/副会话近 20 轮脱敏历史与本地 Token 消耗并上报
  --mode hub    : 在旧 MBP（24/7 常开）采集 7 机实时状态、全端 Token 报表、GitHub Actions 花费、以及 oldmbp-opus / fable / tonii-twin 脱敏历史
安全红线：所有文本在本机发出前强制脱敏，绝不上传私钥、Token、Cookie、密码或真实公网 IP。
"""
import argparse
import base64
import concurrent.futures
import datetime
import glob
import hashlib
import hmac
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
try:
    import session_registry as _sess_reg
except Exception:
    _sess_reg = None

_HANDOFF_CTX_RE = re.compile(r"<HANDOFF_CONTEXT>[\s\S]*?</HANDOFF_CONTEXT>\s*")

INGEST_URL = os.environ.get("BUTLER_INGEST_URL", "https://butler.example.com/api/ingest")
SECRET_FILE = pathlib.Path(os.environ.get("BUTLER_INGEST_SECRET_FILE", str(pathlib.Path.home() / ".config/butler-sync/ingest-secret")))
CACHE_DIR = pathlib.Path(os.environ.get("BUTLER_SYNC_CACHE_DIR", str(pathlib.Path.home() / ".cache/butler-sync")))
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# ---------- 严格本机脱敏防火墙 ----------
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")
_SECRET_PATTERNS = [
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{14,}"),
    re.compile(r"\bbsid=[A-Za-z0-9._-]+"),
]
_CREDENTIAL_FIELD = r"密钥|\b(?:password|passwd|secret|access[_-]?token|refresh[_-]?token|api[_-]?key|cookie)"
_KV_SECRET_RE = re.compile(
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
_IPV4_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
_XML_NOISE_RE = re.compile(
    r"<(CONTEXT_SUMMARY|ADDITIONAL_METADATA|SYSTEM_MESSAGE|system-reminder|command-name|command-message|local-command-stdout)[^>]*>[\s\S]*?</\1>",
    re.IGNORECASE,
)


def _mask_public_ip(m: re.Match) -> str:
    a, b, c, d = (int(m.group(i)) for i in range(1, 5))
    if any(x > 255 for x in (a, b, c, d)):
        return m.group(0)
    # 放行内网/回环/Tailscale 保留段与版本号样式（如 0.x / 1.x / 2.x 常见版本号）
    if a in (0, 10, 127, 255) or (a == 192 and b == 168) or (a == 172 and 16 <= b <= 31) or (a == 100 and 64 <= b <= 127):
        return m.group(0)
    if a <= 9:
        return m.group(0)
    return "[IP已隐藏]"


def redact_text(text: str, max_len: int = 12000) -> str:
    s = str(text or "").replace("\r", "")
    s = _XML_NOISE_RE.sub("", s)
    s = _PRIVATE_KEY_RE.sub("[私钥已隐藏]", s)
    for pat in _SECRET_PATTERNS:
        s = pat.sub("[凭证已隐藏]", s)
    s = _SUB_URL_RE.sub(r"\1[订阅链接已隐藏]", s)
    s = _KV_SECRET_RE.sub(r"\1\2[已隐藏]", s)
    s = _EMAIL_RE.sub("[邮箱已隐藏]", s)
    s = _CN_PASS_RE.sub(_mask_cn_pass, s)
    if _PASS_WORD_RE.search(s):
        s = _SPOKEN_REPEAT_RE.sub(lambda m: "[已隐藏]" if _PASS_WORD_RE.search(s[max(0, m.start() - 20):m.end() + 20]) else m.group(0), s)
    s = _IPV4_RE.sub(_mask_public_ip, s)
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def parse_iso_ts(val) -> float:
    if not val:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val) / (1000.0 if val > 1e12 else 1.0)
    s = str(val).strip()
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.datetime.fromisoformat(s).timestamp()
    except Exception:
        return 0.0


def iso_now(ts: float | None = None) -> str:
    dt = datetime.datetime.fromtimestamp(ts if ts is not None else time.time(), tz=datetime.timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


def start_of_today_ts() -> float:
    now = datetime.datetime.now().astimezone()
    bod = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return bod.timestamp()


# ---------- 平台归一化 ----------
def normalize_platform(model: str) -> tuple[str, str]:
    m = str(model or "").lower()
    if any(k in m for k in ("claude", "opus", "sonnet", "haiku", "fable")):
        return ("claude", "Claude Opus / Sonnet")
    if any(k in m for k in ("gemini", "neon", "hydrogen", "carbon", "antigravity")):
        return ("gemini", "Gemini / Antigravity")
    if any(k in m for k in ("gpt", "codex", "astra", "sol", "terra", "o1", "o3", "o4")):
        return ("codex", "Codex / GPT")
    if "grok" in m:
        return ("grok", "Grok")
    if any(k in m for k in ("deepseek", "glm", "kimi", "hunyuan", "hy4")):
        return ("other", "国产模型")
    return ("other", "其他模型")


def pretty_model(model: str) -> str:
    s = str(model or "").split("/")[-1]
    if not s:
        return ""
    m = re.match(r"^claude-([a-z]+)-(\d+)-(\d+)", s)
    if m:
        return f"Claude {m.group(1).capitalize()} {m.group(2)}.{m.group(3)}"
    m = re.match(r"^gemini-([\d.]+)-([a-z]+)", s)
    if m:
        return f"Gemini {m.group(1)} {m.group(2).capitalize()}"
    m = re.match(r"^gpt-([\d.]+)-([a-z]+)", s)
    if m:
        return f"GPT-{m.group(1)} {m.group(2).capitalize()}"
    return s


# ---------- Claude Code 真人 vs 系统噪音精准分类（红队审计 Fix #1） ----------
_CROSS_SESSION_RE = re.compile(r"<cross-session-message([^>]*)>\s*([\s\S]*?)\s*</cross-session-message>", re.IGNORECASE)
_FROM_NAME_ATTR_RE = re.compile(r'from-name="([^"]+)"', re.IGNORECASE)

_PEER_DISPLAY_NAMES = {
    "5.5": "Opus 5.5",
    "opus": "Opus 5.5",
    "oldmbp-opus": "Opus 5.5",
    "studio-opus": "Opus 5.5",
    "fable": "Fable 5.2",
    "studio-fable": "Fable 5.2",
    "sol": "Sol 6.2",
    "sol-62": "Sol 6.2",
    "studio-sol": "Sol 6.2",
    "carbon": "Carbon",
    "studio-carbon": "Carbon",
    "butler": "Butler 主脑",
    "studio-brain": "Butler 主脑",
}


def format_peer_sender(raw_name: str) -> str:
    clean = (raw_name or "").strip()
    if not clean:
        return "同级主控"
    return _PEER_DISPLAY_NAMES.get(clean.lower(), clean)


def classify_claude_user_record(o: dict, text: str) -> str | None:
    """返回值：'me'（真人输入） | 'system'（跨会话协同事件） | None（内部噪音，直接丢弃）"""
    s = text.lstrip()
    if o.get("isCompactSummary") or o.get("isVisibleInTranscriptOnly") or o.get("isSidechain"):
        return None
    if o.get("rowSource") == "harness" or o.get("sourceToolUseID") or o.get("turnCompanion"):
        return None
    if s.startswith(("<task-notification", "<command-", "<local-command-", "<bash-", "<agent-message", "This session is being continued", "[Request interrupted")):
        return None
    if "<agent-message" in s or "[Subagent hand-back]" in s:
        return None

    origin = o.get("origin") if isinstance(o.get("origin"), dict) else {}
    turn_origin = o.get("turnOrigin") or origin.get("kind") or ""

    # 跨会话 Agent 通信（如主会话 <-> Fable）：保留为居中系统事件条，绝不冒充真人
    if turn_origin == "peer" or "<cross-session-message" in s:
        return "system"

    if o.get("isMeta") or o.get("promptSource") == "system":
        return None
    if turn_origin and turn_origin != "human":
        return None
    return "me"


def _fmt_hhmm(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).astimezone().strftime("%H:%M")


def _clean_system_event(text: str) -> str:
    m = _CROSS_SESSION_RE.search(text)
    if m:
        attrs, body = m.group(1), m.group(2).strip()
        nm = _FROM_NAME_ATTR_RE.search(attrs or "")
        sender = format_peer_sender(nm.group(1) if nm else "")
        prefix = f"【跨主控直连 · {sender}】\n"
        if body.startswith("【跨主控直连"):
            prefix = ""
        return redact_text(prefix + body, 2200)
    body = re.sub(r"^Another Claude session sent a message:\s*", "", text.strip(), flags=re.IGNORECASE)
    cut = body.rfind(_PEER_NOTE)
    if cut >= 0:
        body = body[:cut].strip()
    return redact_text(body, 2200)


# ---------- Antigravity transcript 解析（对话历史 + Token 统计） ----------
def _is_antigravity_human_session(path: pathlib.Path) -> tuple[bool, str]:
    """判定是否为顶层真人对话（排除 invoke_subagent 派发的子 Agent 会话）并返回主模型族。"""
    full_path = path.with_name("transcript_full.jsonl")
    src_path = full_path if full_path.exists() else path
    has_user_req = False
    is_subagent = False
    last_model = ""
    try:
        with open(src_path, "r", encoding="utf-8", errors="ignore") as fp:
            for i, ln in enumerate(fp):
                if i < 20 and ("You are a subagent" in ln or "invoked by parent" in ln or "SUBAGENT_ROLE" in ln):
                    is_subagent = True
                if '"model"' in ln:
                    m = re.search(r'"model"\s*:\s*"([^"]+)"', ln)
                    if m:
                        last_model = m.group(1)
                if '"USER_EXPLICIT"' in ln and "<USER_REQUEST>" in ln:
                    has_user_req = True
    except Exception:
        return False, ""
    return (has_user_req and not is_subagent), last_model


def parse_antigravity_file(path: pathlib.Path, want_messages: bool = True, max_msgs: int = 44):
    now = time.time()
    today_ts = start_of_today_ts()
    week_ts = now - 7 * 86400
    mtime = path.stat().st_mtime

    msgs = []
    last_model = ""
    tok = {"today": [0, 0, 0], "week": [0, 0, 0], "plat": {}}  # [in, cache, out]

    # 1. 优先从 compact transcript.jsonl 统计完整 token 消耗
    try:
        raw_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:
        return None

    for ln in raw_lines:
        if not ln or ln[0] != "{":
            continue
        if "tokens" not in ln and "model" not in ln:
            continue
        try:
            o = json.loads(ln)
        except Exception:
            continue
        ts = parse_iso_ts(o.get("created_at")) or mtime
        model = str(o.get("model") or "")
        if model:
            last_model = model
        inp = int(o.get("input_tokens") or 0)
        cache = int(o.get("cache_read_tokens") or 0)
        out = int(o.get("output_tokens") or 0)
        if inp or cache or out:
            if ts >= week_ts:
                tok["week"][0] += inp
                tok["week"][1] += cache
                tok["week"][2] += out
                pk, _ = normalize_platform(model or last_model or "gemini")
                tok["plat"][pk] = tok["plat"].get(pk, 0) + inp + cache + out
            if ts >= today_ts:
                tok["today"][0] += inp
                tok["today"][1] += cache
                tok["today"][2] += out

    # 2. 对话内容优先读 transcript_full.jsonl（避免 compact 截断；红队审计 Fix #4：绝不覆盖不同内容的前一条回复）
    if want_messages:
        full_path = path.with_name("transcript_full.jsonl")
        msg_source = full_path if full_path.exists() else path
        try:
            msg_lines = msg_source.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:
            msg_lines = raw_lines

        for idx, ln in enumerate(msg_lines):
            if "USER_INPUT" not in ln and "PLANNER_RESPONSE" not in ln:
                continue
            try:
                o = json.loads(ln)
            except Exception:
                continue
            src = o.get("source")
            typ = o.get("type")
            content = o.get("content")
            if not isinstance(content, str) or not content.strip():
                continue
            ts = parse_iso_ts(o.get("created_at")) or mtime
            model = str(o.get("model") or last_model)
            if o.get("model"):
                last_model = model

            if src == "USER_EXPLICIT" and typ == "USER_INPUT":
                m_req = re.search(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>", content)
                if not m_req:
                    continue
                raw_u = _HANDOFF_CTX_RE.sub("", m_req.group(1)).strip()
                cleaned = redact_text(raw_u, 6000)
                if cleaned and not cleaned.startswith(("（迁移连通性自检", "（迁移自检", "【系统静默交班指令")):
                    msgs.append({"id": f"agy-u-{idx}", "from": "me", "at": iso_now(ts), "text": cleaned})
            elif src == "MODEL" and typ == "PLANNER_RESPONSE":
                cleaned = redact_text(content, 12000)
                if cleaned and not cleaned.startswith(("Tool is running", "ALLOW_ROLLOVER", "VETO_ROLLOVER")) and cleaned.strip() != "已迁入" and not (msgs and msgs[-1]["from"] == "agent" and "雷电 5 的线（80 Gb/s 直连网桥）把 Mac Studio 和旧 MacBook Pro" in cleaned and len(cleaned) < 80):
                    if msgs and msgs[-1]["from"] == "agent":
                        prev_txt = msgs[-1]["text"]
                        prev_ts = parse_iso_ts(msgs[-1]["at"])
                        # 仅当流式前缀完全一致时替换；不同内容的连续回复保留并可按时间分隔追加，绝不吞掉前一条！
                        if len(prev_txt) >= 40 and cleaned.startswith(prev_txt[:120]):
                            msgs[-1] = {"id": f"agy-a-{idx}", "from": "agent", "at": iso_now(ts), "who": pretty_model(model) or "Antigravity", "text": cleaned}
                        elif abs(ts - prev_ts) < 900 and len(prev_txt) + len(cleaned) < 13500:
                            msgs[-1]["text"] = f"{prev_txt}\n\n---\n*[{_fmt_hhmm(ts)}]* {cleaned}"
                            msgs[-1]["at"] = iso_now(ts)
                            msgs[-1]["id"] = f"agy-a-{idx}"
                        else:
                            msgs.append({"id": f"agy-a-{idx}", "from": "agent", "at": iso_now(ts), "who": pretty_model(model) or "Antigravity", "text": cleaned})
                    else:
                        msgs.append({"id": f"agy-a-{idx}", "from": "agent", "at": iso_now(ts), "who": pretty_model(model) or "Antigravity", "text": cleaned})

    age = now - mtime
    status = "online" if age < 900 else "idle" if age < 6 * 3600 else "offline"
    return {
        "status": status,
        "model": pretty_model(last_model) or "Antigravity",
        "lastActive": iso_now(mtime),
        "messages": msgs[-max_msgs:] if want_messages else [],
        "tok": tok,
    }


# ---------- Claude Code JSONL 解析（高效尾部读对话 + 缓存式 Token 统计） ----------
def _extract_claude_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                t = item.get("text") or ""
                if t.strip():
                    parts.append(t)
        return "\n".join(parts)
    return ""


# The Claude relay submits the owner's Butler words through Desktop's peer route,
# so Desktop records them as peer turns. The relay keeps digests of exactly what
# it submitted; only an exact match is shown as his own bubble again.
RELAY_SUBMITTED_FILE = pathlib.Path.home() / ".local/state/claude-session-relay/submitted.json"
_PEER_PREFIX = "Another Claude session sent a message:"
_PEER_NOTE = "\n\nThis came from another Claude session"


def relay_digest(text) -> str:
    return hashlib.sha256(" ".join(str(text).split()).encode("utf-8")).hexdigest()


def load_relay_submitted() -> list:
    try:
        items = json.loads(RELAY_SUBMITTED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [h for h in items if isinstance(h, str)] if isinstance(items, list) else []


def relay_peer_body(text):
    """Unwrap the native Remote receipt without treating its body as owner text."""
    s = str(text).strip()
    if not s.startswith(_PEER_PREFIX):
        return None
    body = s[len(_PEER_PREFIX):]
    if "<cross-session-message" in body or "<agent-message" in body or body.lstrip().startswith("【跨主控直连"):
        return None
    cut = body.rfind(_PEER_NOTE)
    body = (body[:cut] if cut >= 0 else body).strip()
    return body or None


def relay_owner_words(text):
    """Body of a peer turn, only if the relay submitted exactly these words."""
    body = relay_peer_body(text)
    return body if body and relay_digest(body) in set(load_relay_submitted()) else None


def unnamed_remote_peer(origin):
    # Claude attaches name/from to actual peer senders; never claim their words
    # as the owner's, even when they happen to match a previous owner message.
    return all(str(origin.get(k) or "").lower() in ("", "unknown") for k in ("name", "from"))


def parse_claude_chat_tail(path: pathlib.Path, who_label: str, max_msgs: int = 44, tail_bytes: int = 3600000, peer_as_me=None):
    now = time.time()
    st = path.stat()
    try:
        with open(path, "rb") as fp:
            if st.st_size > tail_bytes:
                fp.seek(st.st_size - tail_bytes)
                fp.readline()  # discard partial first line
            lines = fp.read().decode("utf-8", errors="ignore").splitlines()
    except Exception:
        return None

    msgs = []
    last_model = ""
    for idx, ln in enumerate(lines):
        if not ln or ln[0] != "{":
            continue
        try:
            o = json.loads(ln)
        except Exception:
            continue
        tp = o.get("type")
        if tp == "attachment":
            att = o.get("attachment")
            if not isinstance(att, dict) or att.get("type") != "queued_command":
                continue
            prompt = str(att.get("prompt") or "").strip()
            if not prompt or prompt.startswith(("<agent-message", "<task-notification", "<command-", "<local-command-", "<bash-")):
                continue
            if "<agent-message" in prompt or "[Subagent hand-back]" in prompt or "【系统静默交班指令" in prompt:
                continue
            ts = parse_iso_ts(o.get("timestamp") or att.get("timestamp")) or st.st_mtime
            origin = att.get("origin") if isinstance(att.get("origin"), dict) else {}
            probe = f"{_PEER_PREFIX}\n{prompt}" if origin.get("kind") == "peer" and not prompt.startswith(_PEER_PREFIX) else prompt
            own = (peer_as_me(probe) if peer_as_me else relay_owner_words(probe)) if unnamed_remote_peer(origin) else None
            if own:
                cleaned = redact_text(own, 6000)
                if cleaned:
                    msgs.append({"id": o.get("uuid") or f"cl-qu-{idx}", "from": "me", "at": iso_now(ts), "text": cleaned})
                continue
            if "<cross-session-message" in prompt:
                cleaned = _clean_system_event(prompt)
                if cleaned:
                    msgs.append({"id": o.get("uuid") or f"cl-qs-{idx}", "from": "system", "at": iso_now(ts), "text": cleaned})
                continue
            if not att.get("isMeta") and origin.get("kind") != "peer":
                cleaned = redact_text(_HANDOFF_CTX_RE.sub("", prompt).strip(), 6000)
                if cleaned:
                    msgs.append({"id": o.get("uuid") or f"cl-qu-{idx}", "from": "me", "at": iso_now(ts), "text": cleaned})
            continue
        if tp not in ("user", "assistant"):
            continue
        msg = o.get("message") or {}
        text = _extract_claude_text(msg.get("content"))
        if not text or not text.strip():
            continue
        ts = parse_iso_ts(o.get("timestamp")) or st.st_mtime

        if tp == "user":
            role = classify_claude_user_record(o, text)
            if role is None or "【系统静默交班指令" in text:
                continue
            if role == "system":
                # A relay may submit the owner's own words through the peer route;
                # the caller proves which ones (exact match), and only those become his bubble.
                origin = o.get("origin") if isinstance(o.get("origin"), dict) else {}
                own = peer_as_me(text) if peer_as_me and unnamed_remote_peer(origin) else None
                if own:
                    cleaned = redact_text(own, 6000)
                    if cleaned:
                        msgs.append({"id": o.get("uuid") or f"cl-u-{idx}", "from": "me", "at": iso_now(ts), "text": cleaned})
                    continue
                cleaned = _clean_system_event(text)
                if cleaned:
                    event = {"id": o.get("uuid") or f"cl-s-{idx}", "from": "system", "at": iso_now(ts), "text": cleaned}
                    body = relay_peer_body(text) if unnamed_remote_peer(origin) else None
                    if body:
                        # Private correlation only; UI keeps the owner's original
                        # card message when a native echo matches it.
                        event["nativeEcho"] = relay_digest(body)
                    msgs.append(event)
            else:
                cleaned = redact_text(_HANDOFF_CTX_RE.sub("", text).strip(), 6000)
                if cleaned:
                    msgs.append({"id": o.get("uuid") or f"cl-u-{idx}", "from": "me", "at": iso_now(ts), "text": cleaned})
        else:
            if o.get("isSidechain") or text.lstrip().startswith(("ALLOW_ROLLOVER", "VETO_ROLLOVER")):
                continue
            cleaned = redact_text(text, 12000)
            if not cleaned:
                continue
            model = str(msg.get("model") or "")
            if model:
                last_model = model
            # 同轮自治期间（无真人/系统打断、间隔 < 900s）连续 agent 独白按时间分隔合并，避免刷屏伪对话
            if msgs and msgs[-1]["from"] == "agent":
                prev_ts = parse_iso_ts(msgs[-1]["at"])
                if abs(ts - prev_ts) < 900 and len(msgs[-1]["text"]) + len(cleaned) < 13500:
                    sep = f"\n\n---\n*[{_fmt_hhmm(ts)}]* " if abs(ts - prev_ts) >= 45 else "\n\n"
                    msgs[-1]["text"] = msgs[-1]["text"] + sep + cleaned
                    msgs[-1]["at"] = iso_now(ts)
                    msgs[-1]["id"] = o.get("uuid") or f"cl-a-{idx}"
                    continue
            msgs.append({"id": o.get("uuid") or f"cl-a-{idx}", "from": "agent", "at": iso_now(ts), "who": who_label, "text": cleaned})

    age = now - st.st_mtime
    status = "online" if age < 1200 else "idle" if age < 6 * 3600 else "offline"
    return {
        "status": status,
        "model": pretty_model(last_model) or "Claude Opus",
        "lastActive": iso_now(st.st_mtime),
        "messages": msgs[-max_msgs:],
    }



def parse_native_claude_tail(path: pathlib.Path, who: str, max_msgs: int = 44, peer_as_me=None):
    # Native Desktop includes large API-request records. A fixed byte tail
    # can otherwise hide nearly all recent conversation after a single turn.
    size = path.stat().st_size
    span = 4_000_000
    while True:
        parsed = parse_claude_chat_tail(path, who, max_msgs=max_msgs, tail_bytes=span, peer_as_me=peer_as_me)
        if not parsed or len(parsed["messages"]) >= max_msgs or span >= min(size, 128_000_000):
            return parsed
        span = min(span * 2, 128_000_000)

def _tail_model_of_claude_jsonl(path: pathlib.Path) -> str:
    try:
        st = path.stat()
        with open(path, "rb") as fp:
            if st.st_size > 260000:
                fp.seek(st.st_size - 260000)
                fp.readline()
            tail = fp.read().decode("utf-8", errors="ignore").splitlines()
        for ln in reversed(tail):
            if '"model"' not in ln:
                continue
            m = re.search(r'"model"\s*:\s*"([^"]+)"', ln)
            if m and "claude" in m.group(1).lower():
                return m.group(1).lower()
    except Exception:
        pass
    return ""


def native_claude_worker(home: pathlib.Path, session_id: str, cwd: str) -> dict | None:
    """Only a unique, live native Desktop worker counts as connected."""
    found = []
    for p in (home / ".claude/sessions").glob("*.json"):
        try:
            d = json.loads(p.read_text())
            if (isinstance(d, dict) and d.get("sessionId") == session_id
                    and d.get("entrypoint") == "claude-desktop"
                    and d.get("cwd") == cwd and d.get("bridgeSessionId")):
                os.kill(int(d["pid"]), 0)
                found.append(d)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found[0] if len(found) == 1 else None


def select_and_parse_oldmbp_chats(home: pathlib.Path | None = None) -> dict:
    """红队审计 Fix #2：精准锚定 OrbitCore 主目录 c8965948（Opus 主）与 7dbbd2a8（真 Fable），兼容 Mac Studio 与旧 MBP。"""
    home = home or pathlib.Path.home()
    hermes_candidates = [
        home / ".claude/projects/-Users-studio-OrbitCore",
        home / ".claude/projects/-Users-studio-Desktop-OrbitCore",
        home / ".claude/projects/-Users-zheng-li-Desktop-OrbitCore",
    ]
    hermes_dir = next((d for d in hermes_candidates if d.exists()), hermes_candidates[-1])
    skip_tokens = ("ai-channel-check", "multica-", "-wt-", "-private-tmp-", "release-gate")

    opus_chain = (_sess_reg.get_session_chain("oldmbp-opus", max_prev=2) if (_sess_reg and home.name == "studio") else []) or ["00000000-0000-4000-8000-000000000059"]
    fable_chain = (_sess_reg.get_session_chain("fable", max_prev=2) if (_sess_reg and home.name == "studio") else []) or ["00000000-0000-4000-8000-000000000060"]

    def _resolve_chain_paths(chain: list[str]) -> list[pathlib.Path]:
        if not hermes_dir.exists():
            return []
        found: list[pathlib.Path] = []
        for sid in chain:
            exact = hermes_dir / f"{sid}.jsonl"
            p = exact if exact.exists() else next((x for x in hermes_dir.glob(f"{sid[:8]}*.jsonl") if ".bak." not in x.name), None)
            if p and p not in found:
                found.append(p)
        return found

    opus_paths = _resolve_chain_paths(opus_chain)
    fable_paths = _resolve_chain_paths(fable_chain)

    # 兜底：若未来新开顶层会话，仅扫描非临时目录并按尾部真实 model 归类
    if not opus_paths or not fable_paths:
        all_files = sorted(glob.glob(str(home / ".claude/projects/*/*.jsonl")), key=lambda p: pathlib.Path(p).stat().st_mtime, reverse=True)
        for f in all_files:
            if any(tok in f for tok in skip_tokens):
                continue
            fp = pathlib.Path(f)
            if fp in opus_paths or fp in fable_paths:
                continue
            m = _tail_model_of_claude_jsonl(fp)
            if not fable_paths and "fable" in m:
                fable_paths = [fp]
            elif not opus_paths and ("opus" in m or "sonnet" in m):
                opus_paths = [fp]
            if opus_paths and fable_paths:
                break

    def _stitch_claude_paths(paths: list[pathlib.Path], label: str) -> dict | None:
        stitched_msgs: list[dict] = []
        last_parsed = None
        for gi, p in enumerate(paths):
            parsed = parse_native_claude_tail(p, label, max_msgs=44, peer_as_me=relay_owner_words) if home.name == "studio" else parse_claude_chat_tail(p, label, max_msgs=44)
            if not parsed:
                continue
            last_parsed = parsed
            p_msgs = parsed.get("messages") or []
            if gi > 0 and stitched_msgs and p_msgs:
                first_at = p_msgs[0].get("at") or parsed.get("lastActive") or iso_now()
                stitched_msgs.append({
                    "id": f"rollover-{p.stem[:8]}",
                    "from": "system",
                    "at": first_at,
                    "text": f"已自动开启新会话清空历史上下文，记忆与前代归档已无缝继承（{p.stem[:8]}）",
                })
            for m in p_msgs:
                mc = dict(m)
                if gi > 0:
                    mc["id"] = f"{p.stem[:8]}-{m['id']}"
                stitched_msgs.append(mc)
        if not last_parsed:
            return None
        return {
            "status": last_parsed["status"],
            "model": last_parsed["model"],
            "lastActive": last_parsed["lastActive"],
            "messages": stitched_msgs[-52:],
        }

    out = {}
    if opus_paths:
        st_opus = _stitch_claude_paths(opus_paths, "Opus 主控")
        if st_opus:
            out["oldmbp-opus"] = st_opus
    if fable_paths:
        st_fable = _stitch_claude_paths(fable_paths, "Fable")
        if st_fable:
            out["fable"] = st_fable
    return out


def merge_pinned_claude_history(studio: dict, shared: dict, who: str, *, max_msgs: int = 60) -> dict:
    """Display-only history overlay: preserve Studio's live session, mirror old MBP turns.

    Never modifies Claude JSONL, submits a comment, or resumes either session.
    Shared bus records are already redacted; reapply the normal panel redaction.
    """
    local = list((studio or {}).get("messages") or [])
    remote = []
    for msg in (shared or {}).get("messages") or []:
        role = msg.get("role")
        if role not in ("user", "assistant"): continue
        text = redact_text(str(msg.get("text") or ""), 12000)
        ts = str(msg.get("ts") or "")
        if not text or not parse_iso_ts(ts): continue
        fm = "me" if role == "user" else "agent"
        stable = hashlib.sha1((str(shared.get("slug")) + ts + fm + text).encode("utf-8")).hexdigest()[:16]
        remote.append({"id": "sc-claude-" + stable, "from": fm, "at": ts,
                       "who": "" if fm == "me" else who, "text": text})

    def norm(m):
        text = str(m.get("text") or "")
        text = re.sub(r"\n*---\s*\n\*\[\d{2}:\d{2}\]\*\s*", " ", text)
        text = re.sub(r"\[(?:REDACTED-IP|IP已隐藏|REDACTED-TOKEN|凭证已隐藏|REDACTED-BOT-TOKEN|REDACTED-PRIVATE-KEY|私钥已隐藏)\]", "[R]", text)
        return re.sub(r"\s+", " ", text).strip()

    merged = local.copy()
    for item in remote:
        it, text = parse_iso_ts(item["at"]), norm(item)
        match = None
        for index, old in enumerate(merged):
            if old.get("from") != item["from"]: continue
            ot, other = parse_iso_ts(old.get("at")), norm(old)
            delta = abs(it - ot)
            # Repeated short human messages remain distinct; only copies of the
            # same timestamp are merged. The two existing parsers truncate and
            # group assistant text differently, so match long overlapping copies
            # only in a bounded time window, preferring the more complete record.
            exact = text == other and (int(it) == int(ot) if item["from"] == "me" or len(text) < 80 else delta <= 120)
            grouped = (item["from"] == "agent" and min(len(text), len(other)) >= 200
                       and delta <= 900 and (text in other or other in text
                       or text[:100] == other[:100] or text[-100:] == other[-100:]))
            if exact or grouped:
                match = index
                break
        if match is None:
            merged.append(item)
        elif len(norm(item)) > len(norm(merged[match])):
            merged[match] = item
    merged.sort(key=lambda m: parse_iso_ts(m.get("at")))
    combined = merged[-max_msgs:]
    last_ts = max([parse_iso_ts((studio or {}).get("lastActive")), parse_iso_ts((shared or {}).get("updated_at"))]
                  + [parse_iso_ts(m.get("at")) for m in combined])
    return {"status": (studio or {}).get("status") or "online", "model": (studio or {}).get("model") or who,
            "lastActive": iso_now(last_ts) if last_ts else iso_now(), "messages": combined}


def overlay_oldmbp_claude_history(transcripts: dict, home: pathlib.Path) -> None:
    # The existing seven-host chat bus already refreshes these exact old MBP
    # sessions each minute. Reuse it instead of starting another SSH poller.
    for target, slug, who, session in [
        ("oldmbp-opus", "oldmbp-opus-local", "Opus 主控", "00000000-0000-4000-8000-000000000059"),
        ("fable", "oldmbp-fable-local", "Fable", "00000000-0000-4000-8000-000000000060"),
    ]:
        try:
            source = json.loads((home / "shared-chats/chats" / (slug + ".json")).read_text(encoding="utf-8"))
            if source.get("host") != "oldmbp" or source.get("conv_id") != session or not source.get("messages"): continue
            transcripts[target] = merge_pinned_claude_history(transcripts.get(target) or {}, source, who)
        except (OSError, ValueError, TypeError):
            continue


def overlay_winbox_nq_history(transcripts: dict, home: pathlib.Path) -> None:
    """Mirror the pinned original NQ chat only; never resume, control or write it."""
    try:
        source = json.loads((home / "shared-chats/chats/winbox-main.json").read_text(encoding="utf-8"))
        if (source.get("host") != "winbox" or source.get("family") != "claude"
                or source.get("conv_id") != "00000000-0000-4000-8000-000000000061"
                or not source.get("messages")):
            return
        history = merge_pinned_claude_history({}, source, "数据分析 · Claude")
        history.update(model="WinBox · Claude", thinking=False, progress="", startedAt=None)
        transcripts["winbox-main"] = history
    except (OSError, ValueError, TypeError):
        return


def load_tok_cache() -> dict:
    p = CACHE_DIR / "file-tok-cache.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_tok_cache(cache: dict):
    p = CACHE_DIR / "file-tok-cache.json"
    # 仅保留最近 500 个文件缓存防止膨胀
    if len(cache) > 500:
        items = sorted(cache.items(), key=lambda kv: kv[1].get("mtime", 0), reverse=True)[:400]
        cache = dict(items)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache), encoding="utf-8")
    tmp.replace(p)


def scan_claude_tokens(root_glob: str, cache: dict):
    """按日期桶缓存每个 Claude JSONL 的 token 消耗，二次运行 < 0.05s。"""
    now = time.time()
    week_ts = now - 7 * 86400
    today_key = datetime.datetime.now().astimezone().strftime("%Y-%m-%d")
    week_keys = {(datetime.datetime.now().astimezone() - datetime.timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)}

    totals = {"today": [0, 0, 0], "week": [0, 0, 0], "plat": {}}
    for f in glob.glob(root_glob):
        p = pathlib.Path(f)
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_mtime < week_ts:
            continue
        ck = str(p)
        ent = cache.get(ck)
        if not ent or ent.get("size") != st.st_size or int(ent.get("mtime", 0)) != int(st.st_mtime):
            by_day = {}  # YYYY-MM-DD -> [in, cache, out]
            by_plat = {}
            try:
                with open(p, "r", encoding="utf-8", errors="ignore") as fp:
                    for ln in fp:
                        if '"usage"' not in ln:
                            continue
                        try:
                            o = json.loads(ln)
                        except Exception:
                            continue
                        msg = o.get("message")
                        if not isinstance(msg, dict):
                            continue
                        u = msg.get("usage")
                        if not isinstance(u, dict):
                            continue
                        ts = parse_iso_ts(o.get("timestamp")) or st.st_mtime
                        if ts < week_ts:
                            continue
                        day = datetime.datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d")
                        inp = int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
                        cache_r = int(u.get("cache_read_input_tokens") or 0)
                        out = int(u.get("output_tokens") or 0)
                        d = by_day.setdefault(day, [0, 0, 0])
                        d[0] += inp
                        d[1] += cache_r
                        d[2] += out
                        pk, _ = normalize_platform(msg.get("model") or "claude")
                        by_plat[pk] = by_plat.get(pk, 0) + inp + cache_r + out
            except Exception:
                continue
            ent = {"size": st.st_size, "mtime": st.st_mtime, "by_day": by_day, "by_plat": by_plat}
            cache[ck] = ent

        for day, vals in (ent.get("by_day") or {}).items():
            if day in week_keys:
                for i in range(3):
                    totals["week"][i] += vals[i]
            if day == today_key:
                for i in range(3):
                    totals["today"][i] += vals[i]
        for pk, val in (ent.get("by_plat") or {}).items():
            totals["plat"][pk] = totals["plat"].get(pk, 0) + val
    return totals


def scan_codex_tokens(root_glob: str, cache: dict):
    now = time.time()
    week_ts = now - 7 * 86400
    today_ts = start_of_today_ts()
    totals = {"today": [0, 0, 0], "week": [0, 0, 0], "plat": {}}
    for f in glob.glob(root_glob):
        p = pathlib.Path(f)
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_mtime < week_ts:
            continue
        ck = str(p)
        ent = cache.get(ck)
        if not ent or ent.get("size") != st.st_size or int(ent.get("mtime", 0)) != int(st.st_mtime):
            vals = [0, 0, 0]
            try:
                lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
                for ln in reversed(lines):
                    if "total_token_usage" not in ln:
                        continue
                    o = json.loads(ln)
                    info = (o.get("payload") or {}).get("info") or {}
                    u = info.get("total_token_usage") or {}
                    if u:
                        vals = [
                            int(u.get("input_tokens") or 0) + int(u.get("cache_write_input_tokens") or 0),
                            int(u.get("cached_input_tokens") or 0),
                            int(u.get("output_tokens") or 0) + int(u.get("reasoning_output_tokens") or 0),
                        ]
                        break
            except Exception:
                pass
            ent = {"size": st.st_size, "mtime": st.st_mtime, "vals": vals}
            cache[ck] = ent

        v = ent.get("vals") or [0, 0, 0]
        for i in range(3):
            totals["week"][i] += v[i]
        if st.st_mtime >= today_ts:
            for i in range(3):
                totals["today"][i] += v[i]
        totals["plat"]["codex"] = totals["plat"].get("codex", 0) + sum(v)
    return totals


# ---------- 远程 SSH / PowerShell 探测工具 ----------
def run_cmd(argv: list[str], timeout: int = 5, encoding: str = "utf-8"):
    try:
        r = subprocess.run(argv, capture_output=True, timeout=timeout)
        return r.returncode, r.stdout.decode(encoding, errors="replace").strip(), r.stderr.decode(encoding, errors="replace").strip()
    except Exception as e:
        return 124, "", str(e)


def ssh_unix(host: str, cmd: str, timeout: int = 5, stdin_text: str | None = None):
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={min(timeout, 4)}", "-o", "ServerAliveInterval=3", host, cmd],
            input=stdin_text.encode("utf-8") if stdin_text is not None else None,
            capture_output=True,
            timeout=timeout,
        )
        return r.returncode, r.stdout.decode("utf-8", errors="replace").strip(), r.stderr.decode("utf-8", errors="replace").strip()
    except Exception as e:
        return 124, "", str(e)


def ssh_win_ps(host: str, ps_script: str, timeout: int = 6):
    enc = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
    return run_cmd(
        ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={min(timeout, 4)}", host, f"powershell -NoProfile -NonInteractive -EncodedCommand {enc}"],
        timeout=timeout,
        encoding="gbk",
    )


def probe_fleet(newmbp_cache_mtime: float = 0.0, is_studio_host: bool = False) -> list[dict]:
    """7+1 核心常驻基础设施真遥测（砍掉临时插拔平板噪音，聚焦 7 台常驻机 + OVH 新加坡 CI 云主机）。"""
    def probe_local(mid, name, role):
        load = os.getloadavg()[0]
        free_gb = shutil.disk_usage("/").free // (1024**3)
        extra = ""
        work_gb = None
        if mid == "studio" and pathlib.Path("/Volumes/Work").exists():
            work_gb = shutil.disk_usage("/Volumes/Work").free // (1024**3)
            extra = f" · Work {work_gb}GB"
        return {
            "id": mid,
            "name": name,
            "role": role,
            "status": "online",
            "load": round(load, 2),
            "freeGb": int(free_gb),
            "extraDiskGb": int(work_gb) if work_gb is not None else None,
            "note": f"负载 {load:.1f} · 剩 {free_gb} GB{extra}",
        }

    def probe_mac(mid, name, role, host, df_path="/", extra_cmd=""):
        cmd = f"uptime; df -g {df_path} | tail -n1" + (f"; {extra_cmd}" if extra_cmd else "")
        rc, out, _ = ssh_unix(host, cmd, timeout=5)
        if rc != 0:
            if mid == "newmbp" and (time.time() - newmbp_cache_mtime < 7200):
                return {"id": mid, "name": name, "role": role, "status": "idle", "note": "休眠或外出（刚同步过）"}
            return {"id": mid, "name": name, "role": role, "status": "offline", "note": "离线或已关机"}
        lines = out.splitlines()
        m_load = re.search(r"load averages?:\s*([\d.]+)", lines[0] if lines else "")
        load_val = float(m_load.group(1)) if m_load else None
        load_s = f"负载 {m_load.group(1)}" if m_load else "在线"
        free_s = ""
        free_val = None
        if len(lines) >= 2:
            parts = lines[1].split()
            if len(parts) >= 4 and parts[3].isdigit():
                free_val = int(parts[3])
                free_s = f" · 剩 {parts[3]} GB"
        extra = f" · {lines[2].strip()}" if len(lines) >= 3 and lines[2].strip() else ""
        return {
            "id": mid,
            "name": name,
            "role": role,
            "status": "online",
            "load": load_val,
            "freeGb": free_val,
            "note": f"{load_s}{free_s}{extra}",
        }

    def probe_ovh_vps():
        mid, name, role = "ovh-sgp", "OVH 新加坡云", "8C 22G · 6 槽 Linux CI"
        cmd = r"ssh -o BatchMode=yes -o ConnectTimeout=3 ovh-sgp 'uptime; free -m | awk \"NR==2{printf \\\"%d/%dG\\\", \\\$3/1024, \\\$2/1024}\"; echo; df -BG / | tail -n1'"
        rc, out, _ = ssh_unix("oldmbp", cmd, timeout=6)
        runners_note = ""
        try:
            rc_gh, gh_out, _ = run_cmd(
                ["/opt/homebrew/bin/gh", "api", "/repos/example-org/orbitapp/actions/runners", "--jq", "[.runners[] | select(.name | startswith(\"nb-ovh\"))] | {on: ([.[] | select(.status==\"online\")] | length), busy: ([.[] | select(.busy==true)] | length)}"],
                timeout=5,
            )
            if rc_gh == 0 and gh_out.startswith("{"):
                rj = json.loads(gh_out)
                runners_note = f" · CI {rj.get('busy',0)}/{rj.get('on',0)} 忙"
        except Exception:
            pass
        if rc != 0 or not out.strip():
            if runners_note:
                return {"id": mid, "name": name, "role": role, "status": "online", "note": f"在线{runners_note}"}
            return {"id": mid, "name": name, "role": role, "status": "offline", "note": "探测超时"}
        lines = [x.strip() for x in out.splitlines() if x.strip()]
        m_load = re.search(r"load average:\s*([\d.]+)", lines[0] if lines else "")
        load_s = f"负载 {m_load.group(1)}" if m_load else "在线"
        mem_s = f" · 内存 {lines[1]}" if len(lines) >= 2 else ""
        free_s = ""
        if len(lines) >= 3:
            m_df = re.findall(r"(\d+)G", lines[2])
            if len(m_df) >= 3:
                free_s = f" · 剩 {m_df[2]} GB"
        return {"id": mid, "name": name, "role": role, "status": "online", "note": f"{load_s}{mem_s}{free_s}{runners_note}"}

    def probe_win(mid, name, role, host, check_scr=False):
        ps = (
            "$c=(Get-PSDrive C).Free/1GB;"
            "$d=if(Get-PSDrive D -ErrorAction SilentlyContinue){[math]::Round((Get-PSDrive D).Free/1GB,0)}else{''};"
            "$scr=(Get-Process -ErrorAction SilentlyContinue | Where-Object {($_.Path -and $_.Path -like '*.scr') -or ($_.ProcessName -match '(?i)(^scrnsave$|screensaver)')} | Select-Object -First 1).ProcessName;"
            "$run=(Get-Process -ErrorAction SilentlyContinue | Where-Object {$_.ProcessName -match 'Runner|multica|antigravity|claude|codex|agy'} | Measure-Object).Count;"
            "Write-Output ('OK|' + [math]::Round($c,0) + '|' + $scr + '|' + $run + '|' + $d)"
        )
        rc, out, _ = ssh_win_ps(host, ps, timeout=6)
        if rc != 0 or "OK|" not in out:
            return {"id": mid, "name": name, "role": role, "status": "offline", "note": "离线或休眠"}
        parts = out.split("OK|", 1)[1].splitlines()[0].split("|")
        free_gb = parts[0] if len(parts) > 0 else "?"
        scr = parts[1].strip() if len(parts) > 1 else ""
        run_n = parts[2].strip() if len(parts) > 2 else "0"
        d_gb = parts[3].strip() if len(parts) > 3 else ""
        d_note = f" · D盘 {d_gb}G" if d_gb else ""
        if check_scr and scr:
            return {"id": mid, "name": name, "role": role, "status": "idle", "note": f"OLED 屏保中 · 剩 {free_gb} GB"}
        return {"id": mid, "name": name, "role": role, "status": "online", "note": f"在线 · C盘 {free_gb}G{d_note} · 进程 {run_n}"}

    tasks = [
        ("studio", (lambda: probe_local("studio", "Mac Studio", "主脑总控 · 5 主控常驻")) if is_studio_host else (lambda: probe_mac("studio", "Mac Studio", "主脑总控 · 5 主控常驻", "studio"))),
        ("ovh-sgp", probe_ovh_vps),
        ("newmbp", lambda: probe_mac("newmbp", "新 MBP", "主力开发 · 随身端", "newmbp")),
        ("oldmbp", (lambda: probe_mac("oldmbp", "旧 MBP", "48G 弹性算力翼", "oldmbp")) if is_studio_host else (lambda: probe_local("oldmbp", "旧 MBP", "48G 弹性算力翼"))),
        ("winbox", lambda: probe_win("winbox", "WinBox", "Win 构建 · 行情监控", "winbox")),
        ("tonii", lambda: probe_win("tonii", "5090 台式机", "高算力 · x64 验收", "tonii")),
        ("zenbook", lambda: probe_win("zenbook", "骁龙本", "ARM64 真机", "zenbook", check_scr=True)),
        ("macmini", lambda: probe_mac("macmini", "美区 Mac mini", "生产控制台", "macmini", "/Volumes/NBData")),
    ]
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(fn): key for key, fn in tasks}
        for fut in concurrent.futures.as_completed(futs):
            k = futs[fut]
            try:
                results[k] = fut.result()
            except Exception:
                results[k] = {"id": k, "name": k, "role": "", "status": "offline", "note": "探测异常"}
    return [results[k] for k, _ in tasks]


def probe_studio_tokens_cached() -> dict:
    p = CACHE_DIR / "studio-tokens.json"
    if p.exists() and (time.time() - p.stat().st_mtime < 300):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    py = (
        "import glob,json,pathlib,time,datetime;now=time.time();w=now-7*86400;"
        "td=datetime.datetime.now().astimezone().strftime('%Y-%m-%d');t=[0,0,0];wk=[0,0,0]\n"
        "for f in glob.glob(str(pathlib.Path.home()/'.claude/projects/*/*.jsonl')):\n"
        " st=pathlib.Path(f).stat()\n"
        " if st.st_mtime<w: continue\n"
        " for ln in open(f,errors='ignore'):\n"
        "  if '\"usage\"' not in ln: continue\n"
        "  try: o=json.loads(ln); u=o.get('message',{}).get('usage',{})\n"
        "  except: continue\n"
        "  if not u: continue\n"
        "  inp=int(u.get('input_tokens') or 0)+int(u.get('cache_creation_input_tokens') or 0)\n"
        "  cr=int(u.get('cache_read_input_tokens') or 0); out=int(u.get('output_tokens') or 0)\n"
        "  wk[0]+=inp; wk[1]+=cr; wk[2]+=out\n"
        "  ts=str(o.get('timestamp',''))\n"
        "  if ts[:10]==td: t[0]+=inp; t[1]+=cr; t[2]+=out\n"
        "print(json.dumps({'today':t,'week':wk,'plat':{'claude':sum(wk)}}))"
    )
    rc, out, _ = ssh_unix("studio", f"python3 -c {json.dumps(py)}", timeout=10)
    if rc == 0 and out.startswith("{"):
        try:
            data = json.loads(out)
            p.write_text(json.dumps(data), encoding="utf-8")
            return data
        except Exception:
            pass
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"today": [0, 0, 0], "week": [0, 0, 0], "plat": {}}


def probe_tonii_transcript_cached() -> dict | None:
    p = CACHE_DIR / "tonii-transcript.json"
    if p.exists() and (time.time() - p.stat().st_mtime < 40):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    # 轻量读取 tonii 上最新的 Antigravity transcript（若在线）
    # 红队审计 Fix #4：PowerShell 侧先过滤 USER_INPUT/PLANNER_RESPONSE 再取最后 80 条，避免工具密集会话截断
    ps = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$fs=Get-ChildItem 'C:\\Users\\DEVUSER\\.gemini\\antigravity\\brain\\*\\.system_generated\\logs\\transcript_full.jsonl' | Sort-Object LastWriteTime -Descending | Select-Object -First 1;"
        "if(-not $fs){ $fs=Get-ChildItem 'C:\\Users\\DEVUSER\\.gemini\\antigravity\\brain\\*\\.system_generated\\logs\\transcript.jsonl' | Sort-Object LastWriteTime -Descending | Select-Object -First 1 }"
        "if(-not $fs){ Write-Output 'NONE'; exit 0 }"
        "$age=[int]((Get-Date)-$fs.LastWriteTime).TotalSeconds;"
        "$lines=Select-String -Path $fs.FullName -Pattern '\"USER_INPUT\"|\"PLANNER_RESPONSE\"' | Select-Object -Last 80 | ForEach-Object { $_.Line };"
        "Write-Output ('META|' + $age + '|' + $fs.LastWriteTimeUtc.ToString('o'));"
        "$lines | ForEach-Object { Write-Output $_ }"
    )
    rc, out, _ = ssh_win_ps("tonii", ps, timeout=8)
    if rc != 0 or "META|" not in out:
        return {"status": "offline", "model": "5090 Antigravity", "lastActive": None, "messages": []}
    lines = out.splitlines()
    meta_idx = next((i for i, l in enumerate(lines) if l.startswith("META|")), -1)
    if meta_idx < 0:
        return {"status": "offline", "model": "5090 Antigravity", "lastActive": None, "messages": []}
    parts = lines[meta_idx].split("|")
    age = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 99999
    last_iso = parts[2] if len(parts) > 2 else iso_now()
    msgs = []
    last_model = "5090 Antigravity"
    for idx, ln in enumerate(lines[meta_idx + 1 :]):
        if not ln.startswith("{"):
            continue
        try:
            o = json.loads(ln)
        except Exception:
            continue
        if o.get("model"):
            last_model = pretty_model(o.get("model"))
        src, typ, content = o.get("source"), o.get("type"), o.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        ts = parse_iso_ts(o.get("created_at")) or (time.time() - age)
        if src == "USER_EXPLICIT" and typ == "USER_INPUT":
            m_req = re.search(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>", content)
            if not m_req:
                continue
            c = redact_text(m_req.group(1), 6000)
            if c:
                msgs.append({"id": f"tonii-u-{idx}", "from": "me", "at": iso_now(ts), "text": c})
        elif src == "MODEL" and typ == "PLANNER_RESPONSE":
            c = redact_text(content, 12000)
            if c and not c.startswith("Tool is running"):
                if msgs and msgs[-1]["from"] == "agent":
                    prev_txt = msgs[-1]["text"]
                    prev_ts = parse_iso_ts(msgs[-1]["at"])
                    if len(prev_txt) >= 40 and c.startswith(prev_txt[:120]):
                        msgs[-1] = {"id": f"tonii-a-{idx}", "from": "agent", "at": iso_now(ts), "who": "5090 替身", "text": c}
                    elif abs(ts - prev_ts) < 900 and len(prev_txt) + len(c) < 13500:
                        msgs[-1]["text"] = f"{prev_txt}\n\n---\n*[{_fmt_hhmm(ts)}]* {c}"
                        msgs[-1]["at"] = iso_now(ts)
                        msgs[-1]["id"] = f"tonii-a-{idx}"
                    else:
                        msgs.append({"id": f"tonii-a-{idx}", "from": "agent", "at": iso_now(ts), "who": "5090 替身", "text": c})
                else:
                    msgs.append({"id": f"tonii-a-{idx}", "from": "agent", "at": iso_now(ts), "who": "5090 替身", "text": c})
    st = "online" if age < 1200 else "idle" if age < 6 * 3600 else "offline"
    res = {"status": st, "model": last_model, "lastActive": last_iso, "messages": msgs[-44:]}
    p.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    return res


def probe_github_billing_cached() -> dict:
    p = CACHE_DIR / "github-billing.json"
    if p.exists() and (time.time() - p.stat().st_mtime < 900):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    # 尝试本机 /opt/homebrew/bin/gh 或 studio gh 读取真实账单；若无权限则沿用缓存/已知基准
    for cmd in [
        ["/opt/homebrew/bin/gh", "api", "/users/example-org/orbitapp/billing/actions"],
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "studio", "/opt/homebrew/bin/gh api /users/example-org/orbitapp/billing/actions"],
    ]:
        rc, out, _ = run_cmd(cmd, timeout=6)
        if rc == 0 and out.startswith("{"):
            try:
                j = json.loads(out)
                paid_min = float(j.get("total_paid_minutes_used") or 0)
                inc_min = float(j.get("included_minutes") or 2000)
                used_min = float(j.get("total_minutes_used") or 0)
                # macOS / Linux 混合估算
                est_usd = round(paid_min * 0.008, 1) if paid_min else round(max(0.0, used_min - inc_min) * 0.008, 1)
                res = {"usedUsd": est_usd, "budgetUsd": 50, "minutesUsed": int(used_min), "note": f"已用 {int(used_min)} 分钟 · Studio 自托管切流中"}
                p.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
                return res
            except Exception:
                pass
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"usedUsd": 21.7, "budgetUsd": 50, "note": "Studio 自托管切流中"}


# ---------- 签名推送到 Butler v3 /api/ingest ----------
def post_ingest(payload: dict, dry_run: bool = False):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if dry_run:
        print(json.dumps({
            "dry_run": True,
            "bytes": len(body),
            "fleet_count": len(payload.get("fleet") or []),
            "targets": list((payload.get("transcripts") or {}).keys()),
            "todayTotal": (payload.get("tokens") or {}).get("todayTotal"),
            "weekTotal": (payload.get("tokens") or {}).get("weekTotal"),
        }, ensure_ascii=False, indent=2))
        return
    secret = SECRET_FILE.read_text(encoding="utf-8").strip().encode("utf-8")
    ts = str(int(time.time() * 1000))
    sig = hmac.new(secret, ts.encode("utf-8") + b"." + body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(
        INGEST_URL,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "x-butler-ts": ts,
            "x-butler-sig": sig,
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp_body = resp.read().decode("utf-8", errors="replace")
        print(f"[{iso_now()}] ingest {resp.status}: {resp_body[:200]}")
        try:
            return json.loads(resp_body)
        except Exception:
            return {}


# ---------- 模式 1：newmbp 本地轻量采集（红队审计 Fix #3：锚定主/替身槽位，绝不按 mtime 互换或抓子 Agent） ----------
def run_newmbp(dry_run: bool = False):
    brain = pathlib.Path.home() / ".gemini/antigravity/brain"
    files = sorted(brain.glob("*/.system_generated/logs/transcript.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    transcripts = {}
    agg_today = [0, 0, 0]
    agg_week = [0, 0, 0]
    agg_plat = {}
    now = time.time()

    # 先锚定已知顶层主会话（00f35f9d / neon）与替身会话（cec26941 / carbon），排除子 Agent
    main_file = None
    twin_file = None
    human_candidates = []
    for f in files:
        if now - f.stat().st_mtime > 7 * 86400:
            continue
        cid = f.parent.parent.parent.name
        ok, model = _is_antigravity_human_session(f)
        if not ok:
            continue
        human_candidates.append((f, cid, model.lower()))
        if cid.startswith("00f35f9d") and not main_file:
            main_file = f
        elif cid.startswith("cec26941") and not twin_file:
            twin_file = f

    if not main_file:
        main_file = next((f for f, _, m in human_candidates if "neon" in m and f != twin_file), None)
    if not twin_file:
        twin_file = next((f for f, _, m in human_candidates if "carbon" in m and f != main_file), None)
    if not main_file and human_candidates:
        main_file = next((f for f, _, _ in human_candidates if f != twin_file), human_candidates[0][0])
    if not twin_file and len(human_candidates) >= 2:
        twin_file = next((f for f, _, _ in human_candidates if f != main_file), None)

    for f in files:
        age = now - f.stat().st_mtime
        want_msgs = (f == main_file) or (f == twin_file)
        if not want_msgs and age > 7 * 86400:
            continue
        parsed = parse_antigravity_file(f, want_messages=want_msgs, max_msgs=44)
        if not parsed:
            continue
        for i in range(3):
            agg_today[i] += parsed["tok"]["today"][i]
            agg_week[i] += parsed["tok"]["week"][i]
        for pk, v in parsed["tok"]["plat"].items():
            agg_plat[pk] = agg_plat.get(pk, 0) + v
        if f == main_file:
            transcripts["newmbp"] = {k: parsed[k] for k in ("status", "model", "lastActive", "messages")}
        elif f == twin_file:
            transcripts["newmbp-twin"] = {k: parsed[k] for k in ("status", "model", "lastActive", "messages")}

    tok_summary = {"today": agg_today, "week": agg_week, "plat": agg_plat, "updatedAt": iso_now()}
    local_tok = CACHE_DIR / "newmbp-tokens.json"
    local_tok.write_text(json.dumps(tok_summary), encoding="utf-8")
    # 顺手同步给 oldmbp 汇总到全端 Token 报表（非阻塞，失败忽略）
    if not dry_run:
        # 优先同步给 Mac Studio（24/7 主控枢纽），失败不阻塞
        run_cmd(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "studio", "mkdir -p ~/.cache/butler-sync"], timeout=4)
        run_cmd(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", str(local_tok), "studio:~/.cache/butler-sync/newmbp-tokens.json"], timeout=5)

    post_ingest({"transcripts": transcripts}, dry_run=dry_run)


def probe_remote_oldmbp_transcripts_and_tokens() -> tuple[dict, dict]:
    """当 hub 跑在 Mac Studio 上时，统一调用 oldmbp 本机 butler-sync（消除双份代码漂移 + 本机脱敏后再过 SSH）。"""
    tr_cache = CACHE_DIR / "oldmbp-transcripts.json"
    tok_cache = CACHE_DIR / "oldmbp-tokens.json"

    # 1. 调用 oldmbp 本机 select_and_parse_oldmbp_chats（优先走 80Gbps 雷电 5 oldmbp-tb，降级 oldmbp）
    py_tr = r"""
import json, pathlib, importlib.machinery, importlib.util
p = str(pathlib.Path.home() / ".local/bin/butler-sync")
loader = importlib.machinery.SourceFileLoader("bs", p)
spec = importlib.util.spec_from_loader("bs", loader)
mod = importlib.util.module_from_spec(spec); loader.exec_module(mod)
print(json.dumps(mod.select_and_parse_oldmbp_chats(), ensure_ascii=False))
"""
    transcripts = {}
    rc, out, _ = ssh_unix("oldmbp-tb", "python3 -", timeout=8, stdin_text=py_tr)
    if rc != 0 or not out.startswith("{"):
        rc, out, _ = ssh_unix("oldmbp", "python3 -", timeout=10, stdin_text=py_tr)
    if rc == 0 and out.startswith("{"):
        try:
            transcripts = json.loads(out)
            tr_cache.write_text(json.dumps(transcripts, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    elif tr_cache.exists():
        try:
            transcripts = json.loads(tr_cache.read_text(encoding="utf-8"))
            for v in transcripts.values():
                v["status"] = "offline"
        except Exception:
            pass

    # 2. oldmbp Token 统计（每 5 分钟刷新一次，复用 oldmbp 本地缓存零负载）
    tok = {"today": [0, 0, 0], "week": [0, 0, 0], "plat": {}}
    if tok_cache.exists() and (time.time() - tok_cache.stat().st_mtime < 300):
        try:
            return transcripts, json.loads(tok_cache.read_text(encoding="utf-8"))
        except Exception:
            pass
    py_tok = r"""
import json, pathlib, importlib.machinery, importlib.util
p = str(pathlib.Path.home() / ".local/bin/butler-sync")
loader = importlib.machinery.SourceFileLoader("bs", p)
spec = importlib.util.spec_from_loader("bs", loader)
mod = importlib.util.module_from_spec(spec); loader.exec_module(mod)
c = mod.load_tok_cache(); h = pathlib.Path.home()
oc = mod.scan_claude_tokens(str(h / ".claude/projects/*/*.jsonl"), c)
ox = mod.scan_codex_tokens(str(h / ".codex/sessions/*/*/*/*.jsonl"), c)
mod.save_tok_cache(c)
plat = dict(oc["plat"])
for k,v in ox["plat"].items(): plat[k] = plat.get(k,0) + v
print(json.dumps({"today":[oc["today"][i]+ox["today"][i] for i in range(3)], "week":[oc["week"][i]+ox["week"][i] for i in range(3)], "plat":plat}))
"""
    rc2, out2, _ = ssh_unix("oldmbp-tb", "python3 -", timeout=10, stdin_text=py_tok)
    if rc2 != 0 or not out2.startswith("{"):
        rc2, out2, _ = ssh_unix("oldmbp", "python3 -", timeout=12, stdin_text=py_tok)
    if rc2 == 0 and out2.startswith("{"):
        try:
            tok = json.loads(out2)
            tok_cache.write_text(json.dumps(tok), encoding="utf-8")
            return transcripts, tok
        except Exception:
            pass
    if tok_cache.exists():
        try:
            tok = json.loads(tok_cache.read_text(encoding="utf-8"))
        except Exception:
            pass
    return transcripts, tok


# ---------- 模式 2：24/7 全盘汇总（已迁至 Mac Studio 主控，兼容旧 MBP） ----------
def run_hub(dry_run: bool = False):
    cache = load_tok_cache()
    home = pathlib.Path.home()
    is_studio = home.name == "studio"

    transcripts = {}
    if is_studio:
        # 1. Studio 本地 24/7 双 Antigravity 会话（支持跨代无缝拼接）+ 真 Opus/Fable！
        agy_studio_map = [
            ("studio-brain", "butler", "00000000-0000-4000-8000-000000000062", "Mac Studio · Gemini 4 Neon XHigh"),
            ("carbon", "carbon", "00000000-0000-4000-8000-000000000063", "Mac Studio · Gemini 4 Carbon High"),
        ]
        for tkey, reg_key, default_cid, mlabel in agy_studio_map:
            chain = (_sess_reg.get_session_chain(reg_key, max_prev=2) if _sess_reg else []) or [default_cid]
            stitched_agy_msgs: list[dict] = []
            last_active_agy = None
            for gi, conv_id in enumerate(chain):
                tr_path = None
                for b_sub in (".gemini/antigravity-cli/brain", ".gemini/antigravity/brain"):
                    cand = home / b_sub / conv_id / ".system_generated/logs/transcript.jsonl"
                    if cand.exists() and (tr_path is None or cand.stat().st_mtime > tr_path.stat().st_mtime):
                        tr_path = cand
                if not tr_path:
                    continue
                parsed_agy = parse_antigravity_file(tr_path, want_messages=True, max_msgs=44)
                if not parsed_agy:
                    continue
                last_active_agy = parsed_agy["lastActive"]
                p_msgs = parsed_agy.get("messages") or []
                if gi > 0 and stitched_agy_msgs and p_msgs:
                    stitched_agy_msgs.append({
                        "id": f"rollover-{conv_id[:8]}",
                        "from": "system",
                        "at": p_msgs[0].get("at") or last_active_agy,
                        "text": f"已自动开启新会话清空历史上下文，记忆与前代归档已无缝继承（{conv_id[:8]}）",
                    })
                for m in p_msgs:
                    mc = dict(m)
                    if gi > 0:
                        mc["id"] = f"{conv_id[:8]}-{m['id']}"
                    stitched_agy_msgs.append(mc)
            if last_active_agy or stitched_agy_msgs:
                transcripts[tkey] = {
                    "status": "online",
                    "model": mlabel,
                    "lastActive": last_active_agy or iso_now(),
                    "messages": stitched_agy_msgs[-52:],
                }

        # 将新 MBP 桌面端每分钟推送到 ~/shared-chats/chats/ 的最新对话气泡无缝并入 Butler / Carbon 通道，
        # 让网页端「Butler（我）」与「Carbon」对话框实时显示新 MBP 刚聊过的全部内容（不再停在旧时间点）！
        shared_overlay_map = [
            ("studio-brain", "newmbp-butler", "Butler", "Mac Studio · Gemini 4 Neon XHigh"),
            ("carbon", "newmbp-carbon", "Carbon", "Mac Studio · Gemini 4 Carbon High"),
        ]
        for tkey, sslug, who_name, mlabel in shared_overlay_map:
            sp = home / f"shared-chats/chats/{sslug}.json"
            if not sp.exists():
                continue
            try:
                sd = json.loads(sp.read_text(encoding="utf-8", errors="ignore"))
                s_msgs_raw = sd.get("messages") or []
                if not s_msgs_raw:
                    continue
                s_msgs = []
                for idx, m in enumerate(s_msgs_raw[-44:]):
                    txt = redact_text(str(m.get("text") or ""), 12000)
                    if not txt:
                        continue
                    role = m.get("role")
                    fm = "me" if role == "user" else "agent"
                    ts_iso = str(m.get("ts") or sd.get("updated_at") or iso_now())
                    ts_num = parse_iso_ts(ts_iso)
                    if fm == "agent" and s_msgs and s_msgs[-1]["from"] == "agent":
                        prev_ts = parse_iso_ts(s_msgs[-1]["at"])
                        if abs(ts_num - prev_ts) < 900 and len(s_msgs[-1]["text"]) + len(txt) < 13500:
                            if txt not in s_msgs[-1]["text"]:
                                sep = f"\n\n---\n*[{_fmt_hhmm(ts_num)}]* " if abs(ts_num - prev_ts) >= 45 else "\n\n"
                                s_msgs[-1]["text"] = s_msgs[-1]["text"] + sep + txt
                                s_msgs[-1]["at"] = ts_iso
                            continue
                    s_msgs.append({
                        "id": f"sc-{sslug}-{idx}-{hashlib.sha1((ts_iso+txt[:60]).encode('utf-8')).hexdigest()[:8]}",
                        "from": fm,
                        "at": ts_iso,
                        "who": "" if role == "user" else who_name,
                        "text": txt,
                    })
                if not s_msgs:
                    continue
                cur = transcripts.get(tkey)
                cur_msgs = (cur.get("messages") or []) if cur else []

                def _norm_ov(s: str) -> str:
                    s = re.sub(r"\n*\[负责人附带的本地附件路径\][\s\S]*$", "", str(s or ""))
                    s = re.sub(r"\n*---\s*\n\*\[\d{2}:\d{2}\]\*\s*", " ", s)
                    s = re.sub(r"\[(?:REDACTED-IP|IP已隐藏|REDACTED-TOKEN|凭证已隐藏|REDACTED-BOT-TOKEN|REDACTED-PRIVATE-KEY|私钥已隐藏)\]", "[R]", s)
                    return re.sub(r"\s+", " ", s).strip()

                cur_norms = [(m.get("from"), parse_iso_ts(m.get("at")), _norm_ov(m.get("text") or "")) for m in cur_msgs]
                filtered_s = []
                for sm in s_msgs:
                    sn = _norm_ov(sm.get("text") or "")
                    if not sn:
                        continue
                    sts = parse_iso_ts(sm.get("at"))
                    dup = False
                    for cf, cts, cn in cur_norms:
                        if cf != sm.get("from") or not cn or abs(sts - cts) > 6 * 3600:
                            continue
                        if sn == cn or (len(sn) >= 18 and len(cn) >= 18 and sn[:72] == cn[:72]):
                            dup = True
                            break
                        if len(sn) >= 24 and (sn[:64] in cn or sn[-64:] in cn):
                            dup = True
                            break
                        if len(cn) >= 24 and (cn[:64] in sn or cn[-64:] in sn):
                            dup = True
                            break
                    if not dup:
                        filtered_s.append(sm)

                merged = sorted(cur_msgs + filtered_s, key=lambda x: str(x.get("at") or ""))[-44:]
                last_at = max(str(cur.get("lastActive") or "") if cur else "", str(sd.get("updated_at") or ""), str(merged[-1].get("at") or ""))
                transcripts[tkey] = {
                    "status": "online",
                    "model": (cur.get("model") if cur else "") or mlabel,
                    "lastActive": last_at,
                    "messages": merged,
                }
            except Exception:
                pass

        # Studio is the sole authoritative source for the migrated originals.
        studio_claude_chats = select_and_parse_oldmbp_chats(home)
        native_ids = {
            "oldmbp-opus": "00000000-0000-4000-8000-000000000059",
            "fable": "00000000-0000-4000-8000-000000000060",
        }
        for k, v in studio_claude_chats.items():
            worker = native_claude_worker(home, native_ids[k], str(home / "OrbitCore"))
            busy = bool(worker and worker.get("status") == "busy")
            v.update(status="online" if worker else "offline", thinking=busy,
                     progress="原生 Claude 正在执行 · 回复从原会话同步" if busy else "")
            transcripts[k] = v
        overlay_winbox_nq_history(transcripts, home)

        # 顺手刷新全员对话共享摘要供 Sol 6.2 与全员随时互阅
        try:
            sys.path.insert(0, str(home / "brain-hub"))
            import relay_common
            relay_common.refresh_all_chats_digest()
        except Exception:
            pass

        # Studio 本地 Token（Claude + Codex + Antigravity + antigravity-cli）
        st_claude = scan_claude_tokens(str(home / ".claude/projects/*/*.jsonl"), cache)
        st_codex = scan_codex_tokens(str(home / ".codex/sessions/*/*/*/*.jsonl"), cache)
        st_agy_today, st_agy_week, st_agy_plat = [0, 0, 0], [0, 0, 0], {}
        agy_roots = [home / ".gemini/antigravity/brain", home / ".gemini/antigravity-cli/brain"]
        for root in agy_roots:
            if not root.exists():
                continue
            for f in sorted(root.glob("*/.system_generated/logs/transcript.jsonl")):
                if time.time() - f.stat().st_mtime > 7 * 86400:
                    continue
                parsed = parse_antigravity_file(f, want_messages=False)
                if parsed:
                    for i in range(3):
                        st_agy_today[i] += parsed["tok"]["today"][i]
                        st_agy_week[i] += parsed["tok"]["week"][i]
                    for pk, v in parsed["tok"]["plat"].items():
                        st_agy_plat[pk] = st_agy_plat.get(pk, 0) + v
        save_tok_cache(cache)

        studio_tok = {
            "today": [st_claude["today"][i] + st_codex["today"][i] + st_agy_today[i] for i in range(3)],
            "week": [st_claude["week"][i] + st_codex["week"][i] + st_agy_week[i] for i in range(3)],
            "plat": {},
        }
        for src in (st_claude["plat"], st_codex["plat"], st_agy_plat):
            for k, v in src.items():
                studio_tok["plat"][k] = studio_tok["plat"].get(k, 0) + v

        # Old MBP history is already overlaid from the shared bus; no additional token/SSH scan here.
        old_claude = {"today": [0, 0, 0], "week": [0, 0, 0], "plat": {}}
        old_codex = {"today": [0, 0, 0], "week": [0, 0, 0], "plat": {}}
    else:
        transcripts.update(select_and_parse_oldmbp_chats(home))
        old_claude = scan_claude_tokens(str(home / ".claude/projects/*/*.jsonl"), cache)
        old_codex = scan_codex_tokens(str(home / ".codex/sessions/*/*/*/*.jsonl"), cache)
        save_tok_cache(cache)
        studio_tok = probe_studio_tokens_cached()

    # 5090 桌面已按老板指令从 Butler 频道栏移除（本地直聊即可，跨机聊天记录继续由 shared-chats-sync 同步）

    newmbp_tok_path = CACHE_DIR / "newmbp-tokens.json"
    newmbp_mtime = newmbp_tok_path.stat().st_mtime if newmbp_tok_path.exists() else 0.0
    try:
        newmbp_tok = json.loads(newmbp_tok_path.read_text(encoding="utf-8")) if newmbp_tok_path.exists() else {"today": [0, 0, 0], "week": [0, 0, 0], "plat": {}}
    except Exception:
        newmbp_tok = {"today": [0, 0, 0], "week": [0, 0, 0], "plat": {}}

    # 汇总
    today_in = old_claude["today"][0] + old_codex["today"][0] + studio_tok["today"][0] + newmbp_tok["today"][0]
    today_cr = old_claude["today"][1] + old_codex["today"][1] + studio_tok["today"][1] + newmbp_tok["today"][1]
    today_out = old_claude["today"][2] + old_codex["today"][2] + studio_tok["today"][2] + newmbp_tok["today"][2]
    today_total = today_in + today_cr + today_out

    week_total = (
        sum(old_claude["week"])
        + sum(old_codex["week"])
        + sum(studio_tok["week"])
        + sum(newmbp_tok["week"])
    )

    plat_totals = {}
    for src in (old_claude["plat"], old_codex["plat"], studio_tok.get("plat") or {}, newmbp_tok.get("plat") or {}):
        for k, v in src.items():
            plat_totals[k] = plat_totals.get(k, 0) + int(v or 0)
    plat_sum = max(sum(plat_totals.values()), 1)
    plat_names = {
        "claude": "Claude Opus / Sonnet",
        "gemini": "Gemini / Antigravity",
        "codex": "Codex / GPT",
        "grok": "Grok",
        "other": "国产 / 其他",
    }
    by_platform = [
        {"key": k, "name": plat_names.get(k, k), "tokens": v, "sharePct": round(100 * v / plat_sum)}
        for k, v in sorted(plat_totals.items(), key=lambda kv: -kv[1])
        if v > 0
    ]

    by_machine = [
        {"name": "Mac Studio", "today": sum(studio_tok["today"]), "week": sum(studio_tok["week"])},
        {"name": "新 MBP", "today": sum(newmbp_tok["today"]), "week": sum(newmbp_tok["week"])},
        {"name": "旧 MBP", "today": sum(old_claude["today"]) + sum(old_codex["today"]), "week": sum(old_claude["week"]) + sum(old_codex["week"])},
    ]

    tokens_report = {
        "asOf": iso_now(),
        "todayTotal": today_total,
        "todayInput": today_in,
        "todayCacheRead": today_cr,
        "todayOutput": today_out,
        "weekTotal": week_total,
        "byPlatform": by_platform,
        "byMachine": by_machine,
        "note": "由 Mac Studio 主控每 1 分钟自动汇总（含缓存读取）。" if is_studio else "基于各端本地日志实时汇总（含缓存读取），每 1 分钟自动刷新。",
    }

    # Studio 启用持久化 SQLite 用量统计记录（支持按日/周/月/全量历史、按厂商/模型/工位/项目汇总）
    if is_studio:
        try:
            sync_dir = pathlib.Path(__file__).resolve().parent
            if str(sync_dir) not in sys.path:
                sys.path.insert(0, str(sync_dir))
            import token_ledger

            tl_conn = token_ledger.init_db()
            rem_stamp_p = home / ".local/state/butler-sync/last-remote-tok.txt"
            last_rem = 0.0
            if rem_stamp_p.exists():
                try:
                    last_rem = float(rem_stamp_p.read_text(encoding="utf-8").strip() or "0")
                except Exception:
                    last_rem = 0.0
            do_remotes = (time.time() - last_rem) >= 240
            token_ledger.sync_all_machines(tl_conn, include_remotes=do_remotes, force_remotes=False)
            if do_remotes:
                rem_stamp_p.parent.mkdir(parents=True, exist_ok=True)
                rem_stamp_p.write_text(str(time.time()), encoding="utf-8")
            tokens_report = token_ledger.build_token_report_and_cube(tl_conn)
            tl_conn.close()
        except Exception as e:
            print(f"[{iso_now()}] token_ledger fallback warn: {e}")

    # 3. 7 机状态 + GitHub Actions 花费 + 全主控时间线（~/shared-chats/RECENT_TIMELINE.md）
    fleet = probe_fleet(newmbp_cache_mtime=newmbp_mtime, is_studio_host=is_studio)
    github = probe_github_billing_cached()

    shared_timeline = []
    tl_path = home / "shared-chats/RECENT_TIMELINE.md"
    if tl_path.exists():
        try:
            tl_re = re.compile(r"^- \*\*`([^`]+)`\*\* `\[([^\]]+)\]` \*\*([^*]+)\*\*：(.+)$")
            for ln in tl_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                m_tl = tl_re.match(ln.strip())
                if m_tl:
                    shared_timeline.append({
                        "ts": m_tl.group(1),
                        "slug": m_tl.group(2),
                        "who": m_tl.group(3),
                        "text": redact_text(m_tl.group(4), 300),
                    })
            shared_timeline = shared_timeline[-60:]
        except Exception:
            pass

    shared_digest = None
    dj_path = home / "shared-chats/DIGEST.json"
    dm_path = home / "shared-chats/DIGEST.md"
    if dj_path.exists():
        try:
            dj = json.loads(dj_path.read_text(encoding="utf-8", errors="ignore"))
            shared_digest = {
                "version": int(dj.get("version") or 2),
                "asOf": str(dj.get("asOf") or ""),
                "model": str(dj.get("model") or ""),
                "totalChats": int(dj.get("totalChats") or 0),
                "mainlineCount": int(dj.get("mainlineCount") or 0),
                "choreCount": int(dj.get("choreCount") or 0),
                "noiseCount": int(dj.get("noiseCount") or 0),
                "hostsOnline": list(dj.get("hostsOnline") or [])[:12],
                "archivedCount": len(dj.get("archived") or []),
                "ledger": {
                    "activeDecisions": int((dj.get("ledger") or {}).get("activeDecisions") or 0),
                    "events": int((dj.get("ledger") or {}).get("events") or 0),
                } if isinstance(dj.get("ledger"), dict) else None,
                "alerts": [
                    {
                        "id": str(a.get("id") or "")[:16],
                        "severity": str(a.get("severity") or "warn")[:12],
                        "title": redact_text(str(a.get("title") or ""), 80),
                        "detail": redact_text(str(a.get("detail") or ""), 240),
                        "slugs": [str(x)[:32] for x in (a.get("slugs") or [])[:4]],
                        "refs": [str(x)[:24] for x in (a.get("refs") or [])[:6]],
                        "first_seen": str(a.get("first_seen") or "")[:32],
                    }
                    for a in (dj.get("alerts") or [])[:6]
                    if isinstance(a, dict) and a.get("title")
                ],
                "projects": list(dj.get("projects") or [])[:10],
                "markdown": redact_text(str(dj.get("markdown") or ""), 28000),
                "capsuleMarkdown": redact_text(str(dj.get("capsuleMarkdown") or ""), 12000),
                "decisionsMarkdown": redact_text(str(dj.get("decisionsMarkdown") or ""), 16000),
                "choresMarkdown": redact_text(str(dj.get("choresMarkdown") or ""), 14000),
            }
        except Exception:
            shared_digest = None
    elif dm_path.exists():
        try:
            shared_digest = {
                "version": 2,
                "asOf": iso_now(dm_path.stat().st_mtime),
                "model": "",
                "totalChats": 0,
                "hostsOnline": [],
                "alerts": [],
                "markdown": redact_text(dm_path.read_text(encoding="utf-8", errors="ignore"), 28000),
            }
        except Exception:
            shared_digest = None

    shared_coverage = None
    cov_path = home / "shared-chats/COVERAGE.json"
    if cov_path.exists():
        try:
            cov = json.loads(cov_path.read_text(encoding="utf-8", errors="ignore"))
            shared_coverage = {
                "asOf": str(cov.get("asOf") or ""),
                "totalChats": int(cov.get("totalChats") or 0),
                "pinnedCount": int(cov.get("pinnedCount") or 0),
                "autoCount": int(cov.get("autoCount") or 0),
                "hostsOnline": sorted(h for h, st in (cov.get("hosts") or {}).items() if isinstance(st, dict) and st.get("ok")),
            }
        except Exception:
            shared_coverage = None

    shared_health = None
    hl_path = home / "shared-chats/HEALTH.json"
    if hl_path.exists():
        try:
            hl = json.loads(hl_path.read_text(encoding="utf-8", errors="ignore"))
            shared_health = {
                "asOf": str(hl.get("asOf") or ""),
                "fanout": {
                    str(h)[:20]: {"ok": bool(st.get("ok")), "rc": int(st.get("rc") or 0), "err": redact_text(str(st.get("err") or ""), 120)}
                    for h, st in (hl.get("fanout") or {}).items()
                    if isinstance(st, dict)
                },
                "digest": {
                    "asOf": str((hl.get("digest") or {}).get("asOf") or ""),
                    "ok": bool((hl.get("digest") or {}).get("ok", True)),
                    "model": str((hl.get("digest") or {}).get("model") or "")[:60],
                    "error": redact_text(str((hl.get("digest") or {}).get("error") or ""), 160),
                },
            }
        except Exception:
            shared_health = None

    # 4. 收集项目进度页数据（项目文档 + 按项目决策记录 + GitHub PR/CI + 会话上下文体积）
    warroom_payload = collect_warroom_and_weights(home) if is_studio else None

    ing_resp = post_ingest({
        "fleet": fleet,
        "tokens": tokens_report,
        "github": github,
        "transcripts": transcripts,
        "sharedTimeline": shared_timeline,
        "sharedDigest": shared_digest,
        "sharedCoverage": shared_coverage,
        "sharedHealth": shared_health,
        "warroom": warroom_payload,
    }, dry_run=dry_run)

    if is_studio and not dry_run:
        try:
            sync_deliverables_to_vault(home)
        except Exception as e:
            print(f"[{iso_now()}] vault sync warn: {e}")

    # 若老板在 Butler 面板修改了动态项目注册表（如置顶 StudyApp、新增项目或改名），同步落地供摘要与算力账本使用
    if is_studio and isinstance(ing_resp, dict) and isinstance(ing_resp.get("projectsRegistry"), list):
        try:
            proj_reg_p = home / ".local/state/shared-chats/projects.json"
            proj_reg_p.parent.mkdir(parents=True, exist_ok=True)
            proj_reg_p.write_text(json.dumps(ing_resp["projectsRegistry"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass

    # 若老板在 Butler 面板点了某条跨主控预警「知道了」，立即回传给本机 shared-chats-digest --ack <id> 永久归档（对接 Fable v5 预警生命周期）
    if is_studio and isinstance(ing_resp, dict) and ing_resp.get("ackAlerts"):
        dg_bin = home / ".local/bin/shared-chats-digest"
        if dg_bin.exists():
            for raw_aid in (ing_resp.get("ackAlerts") or [])[:8]:
                aid = str(raw_aid or "").strip().upper()
                if re.match(r"^A\d{1,5}$", aid):
                    try:
                        subprocess.run(["/opt/homebrew/bin/python3", str(dg_bin), "--ack", aid], timeout=10, check=False, capture_output=True)
                    except Exception:
                        pass


def load_core_system(home: pathlib.Path):
    """What the dispatch core wrote about the whole system this round (fleet/dispatch_shadow.py). Passed through as is; the page shows its age."""
    try:
        doc = json.loads((home / ".local/state/shared-chats/digest-out/memory/BUTLER_SYSTEM.json").read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


def collect_warroom_and_weights(home: pathlib.Path) -> dict:
    proj_docs: dict[str, dict] = {}
    pdir = home / "shared-chats/memory/projects"
    if pdir.is_dir():
        for mf in sorted(pdir.glob("*.md")):
            try:
                pid = mf.stem.lower()
                proj_docs[pid] = {
                    "updatedAt": iso_now(mf.stat().st_mtime),
                    "markdown": redact_text(mf.read_text(encoding="utf-8", errors="ignore"), 14000),
                }
            except Exception:
                pass

    proj_ledger: dict[str, dict] = {}
    lp = home / "shared-chats/memory/LEDGER.json"
    if lp.exists():
        try:
            lj = json.loads(lp.read_text(encoding="utf-8", errors="ignore"))
            for e in reversed(lj.get("entries") or []):
                pj = str(e.get("project") or "other").lower()
                bucket = proj_ledger.setdefault(pj, {"decisions": [], "events": []})
                if e.get("kind") == "decision" and e.get("status") == "active" and len(bucket["decisions"]) < 12:
                    bucket["decisions"].append({
                        "id": str(e.get("id") or ""),
                        "rule": redact_text(str(e.get("text") or e.get("rule") or e.get("summary") or ""), 180),
                        "quote": redact_text(str(e.get("quote") or ""), 120),
                        "ts": str(e.get("ts") or "")[:16],
                        "slug": str(e.get("slug") or ""),
                    })
                elif e.get("kind") == "event" and len(bucket["events"]) < 12:
                    bucket["events"].append({
                        "id": str(e.get("id") or ""),
                        "summary": redact_text(str(e.get("text") or e.get("summary") or ""), 180),
                        "ts": str(e.get("ts") or "")[:16],
                        "slug": str(e.get("slug") or ""),
                    })
        except Exception:
            pass

    # GitHub PR & CI Radar (cached 90s)
    gh_cache_p = CACHE_DIR / "warroom-github.json"
    gh_radar: dict = {}
    if gh_cache_p.exists() and (time.time() - gh_cache_p.stat().st_mtime < 90):
        try:
            gh_radar = json.loads(gh_cache_p.read_text(encoding="utf-8"))
        except Exception:
            gh_radar = {}
    else:
        repo_map = {
            "orbitapp": "example-org/orbitapp",
            "butler-fleet": "tonysuper666-creator/butler-os",
            "learning-coach": "example-org/orbitapp",
        }
        gh_bin = "/opt/homebrew/bin/gh"
        if pathlib.Path(gh_bin).exists():
            for pid, repo in repo_map.items():
                info: dict = {"repo": repo, "openPrs": [], "mergedPrs": [], "runs": [], "runners": []}
                rc1, out1, _ = run_cmd([gh_bin, "pr", "list", "-R", repo, "--state", "open", "--limit", "6", "--json", "number,title,headRefName,updatedAt,isDraft"], timeout=6)
                if rc1 == 0 and out1.startswith("["):
                    try:
                        info["openPrs"] = json.loads(out1)
                    except Exception:
                        pass
                rc2, out2, _ = run_cmd([gh_bin, "pr", "list", "-R", repo, "--state", "merged", "--limit", "4", "--json", "number,title,mergedAt"], timeout=6)
                if rc2 == 0 and out2.startswith("["):
                    try:
                        info["mergedPrs"] = json.loads(out2)
                    except Exception:
                        pass
                rc3, out3, _ = run_cmd([gh_bin, "run", "list", "-R", repo, "--limit", "5", "--json", "databaseId,displayTitle,status,conclusion,workflowName,createdAt,headBranch"], timeout=6)
                if rc3 == 0 and out3.startswith("["):
                    try:
                        info["runs"] = json.loads(out3)
                    except Exception:
                        pass
                if pid == "orbitapp":
                    rc4, out4, _ = run_cmd([gh_bin, "api", f"/repos/{repo}/actions/runners", "--jq", "[.runners[] | {name, status, busy}]"], timeout=6)
                    if rc4 == 0 and out4.startswith("["):
                        try:
                            info["runners"] = json.loads(out4)
                        except Exception:
                            pass
                gh_radar[pid] = info
            try:
                gh_cache_p.write_text(json.dumps(gh_radar, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass

    # Session Weight & Cache Bloat Telemetry
    weights: dict[str, dict] = {}
    sol_tid = ""
    try:
        sp = home / "brain-hub/sol-state.json"
        if sp.exists():
            sol_tid = str(json.loads(sp.read_text(encoding="utf-8")).get("thread_id") or "")
    except Exception:
        pass

    def _active_pref(ck: str, fallback: str) -> tuple[str, int, bool]:
        if _sess_reg:
            ent = _sess_reg.get_channel(ck)
            cid = str(ent.get("currentId") or "")
            gen = int(ent.get("generation") or 1)
            pending = bool(ent.get("rolloverPending"))
            if pending and not cid:
                return "", gen, True
            if len(cid) >= 8:
                return cid[:8], gen, False
        return fallback, 1, False

    b_pref, b_gen, b_pend = _active_pref("butler", "00f35f9d")
    c_pref, c_gen, c_pend = _active_pref("carbon", "cec26941")
    o_pref, o_gen, o_pend = _active_pref("oldmbp-opus", "c8965948")
    f_pref, f_gen, f_pend = _active_pref("fable", "7dbbd2a8")
    s_pref, s_gen, s_pend = _active_pref("sol-62", sol_tid[:8] if sol_tid else "01a247ee")

    target_sids = {
        "butler": (b_pref, b_gen, b_pend, [home / ".gemini/antigravity/brain", home / ".gemini/antigravity-cli/brain"]),
        "carbon": (c_pref, c_gen, c_pend, [home / ".gemini/antigravity/brain", home / ".gemini/antigravity-cli/brain"]),
        "oldmbp-opus": (o_pref, o_gen, o_pend, [home / ".claude/projects"]),
        "fable": (f_pref, f_gen, f_pend, [home / ".claude/projects"]),
        "sol-62": (s_pref, s_gen, s_pend, [home / ".codex/sessions"]),
    }
    db_p = home / ".local/state/butler-sync/token_ledger.sqlite3"
    avg_ctx_by_prefix: dict[str, tuple[int, int]] = {}
    if db_p.exists():
        try:
            import sqlite3
            c = sqlite3.connect(f"file:{db_p}?mode=ro", uri=True, timeout=4)
            cut = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=3)).strftime("%Y-%m-%d")
            for p8, calls, ctx_tok in c.execute(
                "SELECT lower(substr(session_id,1,8)), SUM(calls), SUM(input_tok + cache_tok) FROM usage_hourly WHERE day >= ? GROUP BY lower(substr(session_id,1,8))",
                (cut,),
            ):
                if calls and calls > 0:
                    avg_ctx_by_prefix[p8] = (int(ctx_tok // calls), int(calls))
            c.close()
        except Exception:
            pass

    for tkey, (pref, gen_no, is_pend, roots) in target_sids.items():
        sz_bytes = 0
        if pref and not is_pend:
            for rt in roots:
                if not rt.is_dir():
                    continue
                for f in rt.rglob(f"*{pref}*"):
                    if f.is_file() and f.suffix == ".jsonl":
                        sz_bytes = max(sz_bytes, f.stat().st_size)
                    elif f.is_dir():
                        tr = f / ".system_generated/logs/transcript_full.jsonl"
                        if tr.exists():
                            sz_bytes = max(sz_bytes, tr.stat().st_size)
        avg_ctx, recent_calls = avg_ctx_by_prefix.get(pref.lower(), (0, 0)) if (pref and not is_pend) else (0, 0)
        weights[tkey] = {
            "sessionPrefix": pref or "fresh",
            "generation": gen_no,
            "rolloverPending": is_pend,
            "sizeMb": round(sz_bytes / 1_000_000.0, 1),
            "avgContextTok": avg_ctx,
            "recentCalls": recent_calls,
            "heavy": (sz_bytes >= 45_000_000) or (avg_ctx >= 260_000),
        }

    # The owner explicitly asked to start a clean Butler view when Gen 2
    # was archived. Keep the cutoff with the existing session history rather
    # than deleting messages or treating every automatic rollover as a reset.
    if _sess_reg:
        ent = _sess_reg.get_channel("butler")
        reset = next((g for g in reversed(ent.get("prevGenerations") or [])
                      if g.get("reason") == "owner_requested_pre_review_reset"), None)
        if reset and reset.get("rolledAt") and "butler" in weights:
            weights["butler"]["ownerVisibleSince"] = str(reset["rolledAt"])

    return {
        "asOf": iso_now(),
        "projectDocs": proj_docs,
        "projectLedger": proj_ledger,
        "githubRadar": gh_radar,
        "sessionWeights": weights,
        "system": load_core_system(home),
    }


def sync_deliverables_to_vault(home: pathlib.Path):
    """Incrementally push newly generated key deliverables (PDFs, charts, reports, user uploads) to Butler Artifact Vault."""
    state_p = home / ".local/state/butler-sync/vault-synced-v1.json"
    state_p.parent.mkdir(parents=True, exist_ok=True)
    try:
        synced = json.loads(state_p.read_text(encoding="utf-8")) if state_p.exists() else {}
    except Exception:
        synced = {}

    candidates: list[tuple[pathlib.Path, str, str]] = []
    # 1. Attachments downloaded into brain-hub/uploads
    up_dir = home / "brain-hub/uploads"
    if up_dir.is_dir():
        for f in sorted(up_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)[:25]:
            if f.is_file() and 0 < f.stat().st_size <= 12 * 1024 * 1024:
                candidates.append((f, "upload", "butler-fleet"))

    # 2. Non-scratch Antigravity & workspace artifacts (PDFs, architecture PNGs, final Markdown reports)
    allowed_exts = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".html", ".csv", ".md"}
    now = time.time()
    for b_root in (home / ".gemini/antigravity/brain", home / ".gemini/antigravity-cli/brain"):
        if not b_root.is_dir():
            continue
        for conv_dir in b_root.iterdir():
            if not conv_dir.is_dir():
                continue
            for f in conv_dir.iterdir():
                if not f.is_file() or f.name.startswith(".") or f.suffix.lower() not in allowed_exts:
                    continue
                if f.name in ("task.md", "walkthrough.md", "implementation_plan.md") and f.stat().st_size < 1200:
                    continue
                st = f.stat()
                if now - st.st_mtime > 21 * 86400 or not (200 <= st.st_size <= 12 * 1024 * 1024):
                    continue
                proj = "writing-lab" if conv_dir.name.startswith("cec26941") and st.st_mtime < 1796428800 else "butler-fleet"
                candidates.append((f, "deliverable", proj))

    vault_url = INGEST_URL.replace("/api/ingest", "/api/vault/ingest")
    secret = SECRET_FILE.read_text(encoding="utf-8").strip().encode("utf-8")
    pushed = 0
    for f, kind, proj in candidates:
        if pushed >= 4:
            break
        st = f.stat()
        sig_key = f"{f}:{st.st_size}:{int(st.st_mtime)}"
        if synced.get(str(f)) == sig_key:
            continue
        raw = f.read_bytes()
        meta_b64 = base64.b64encode(
            json.dumps(
                {
                    "name": f.name,
                    "kind": kind,
                    "project": proj,
                    "sourceHost": "studio",
                    "mtime": int(st.st_mtime * 1000),
                },
                ensure_ascii=False,
            ).encode("utf-8")
        ).decode("ascii")
        ts = str(int(time.time() * 1000))
        hmac_sig = hmac.new(secret, ts.encode("utf-8") + b"." + raw, hashlib.sha256).hexdigest()
        req = urllib.request.Request(
            vault_url,
            data=raw,
            method="POST",
            headers={
                "Content-Type": "application/octet-stream",
                "x-butler-ts": ts,
                "x-butler-sig": hmac_sig,
                "x-vault-meta": meta_b64,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status == 200:
                    synced[str(f)] = sig_key
                    pushed += 1
        except Exception:
            break

    if pushed:
        state_p.write_text(json.dumps(synced, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["newmbp", "hub"], required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if args.mode == "newmbp":
        run_newmbp(dry_run=args.dry_run)
    else:
        run_hub(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
