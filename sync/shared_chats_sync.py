#!/usr/bin/env python3
"""
Mac Studio Shared Brain Bus v2 (shared-chats-sync)
Full-coverage auto-discovery + pinned main control conversations across ALL 7 machines
(studio, newmbp, oldmbp, winbox, tonii, macmini, zenbook) + Multica Butler channels & Boss Decisions.
Scrubs secrets/public IPs, generates INDEX.md + RECENT_TIMELINE.md + chats/<slug>.{md,json} +
COVERAGE.json + read_chat.py, preserves DIGEST.md / summaries/ from shared-chats-digest,
and atomically mirrors ~/shared-chats/ to all active machines.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import session_registry as _sess_reg
except Exception:
    _sess_reg = None

HANDOFF_CTX_RE = re.compile(r"<HANDOFF_CONTEXT>[\s\S]*?</HANDOFF_CONTEXT>\s*")

HOME = Path.home()
OUT_DIR = HOME / "shared-chats"
INBOX_DIR = HOME / ".cache" / "shared-chats-inbox"
STATE_DIR = HOME / ".local" / "state" / "shared-chats"
DIGEST_OUT_DIR = STATE_DIR / "digest-out"
MULTICA_BIN = str(HOME / ".local" / "bin" / "multica")
WORKSPACE_ID = "00000000-0000-4000-8000-000000000057"
CHAT_PROJECT_ID = "00000000-0000-4000-8000-000000000058"

AUTO_DAYS = 10
MAX_TURNS = 80
MAX_CHARS = 6000
MAX_TOTAL_CHATS = 24

SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"), "[REDACTED-PRIVATE-KEY]"),
    (re.compile(r"\b(?:sk-(?:ant-|proj-)?|ghp_|gho_|ghu_|github_pat_|AIza|xox[baprs]-)[A-Za-z0-9_\-]{16,}\b"), "[REDACTED-TOKEN]"),
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{32,}\b"), "[REDACTED-BOT-TOKEN]"),
    (re.compile(r"(?i)\b(authorization\s*:\s*bearer\s+|cookie\s*:\s*|password\s*[=:]\s*|api[_-]?key\s*[=:]\s*|secret\s*[=:]\s*)([^\s\"';,]{8,})"), r"\1[REDACTED]"),
    # TON-2799 (12-08): same rules as shared_chats_digest.py — emails and passwords said in Chinese
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"), "[REDACTED-EMAIL]"),
    (re.compile(r"((?:密码|口令)\s*(?:是|为|设为|设成|改成|改为|[:：=])?\s*)([A-Za-z0-9!@#$%^&*_+=.\-]{4,})"), r"\1[REDACTED]"),
]
PASSWORD_WORD_RE = re.compile(r"(?i)密码|口令|password|passwd")
SPOKEN_REPEAT_RE = re.compile(r"(\d)\s*个\s*\1|([零一二两三四五六七八九])\s*个\s*\2")   # "N 个 N": a password said aloud (same digit both sides)
PASSWORD_NEAR = 20                                     # ...and only that close to a word for password: long texts mention both apart
IPV4_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
SYS_REMINDER_RE = re.compile(r"<system-reminder>[\s\S]*?</system-reminder>\s*")
SYSTEM_NOISE_RE = re.compile(
    r"^(?:<task-notification>|<command-name>|<local-command|Base directory for this skill:|This session is being continued from a previous conversation)",
    re.S,
)
BOT_PROMPT_RE = re.compile(
    r"(?:You are running as a local coding agent for a Multica workspace|Reply with exactly:\s*OK|只回一个字|只回两个字：收到|Explain only the selected course passage|\[SHARED-CHATS-DIGEST\])",
    re.I,
)
HTML_TAG_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->\s*")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cutoff_iso(days: int = AUTO_DAYS) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def scrub_secrets(text: str) -> str:
    if not text:
        return ""
    s = text
    for pat, rep in SECRET_PATTERNS:
        s = pat.sub(rep, s)
    if PASSWORD_WORD_RE.search(s):
        s = SPOKEN_REPEAT_RE.sub(lambda m: "[REDACTED]" if PASSWORD_WORD_RE.search(
            s[max(0, m.start() - PASSWORD_NEAR):m.end() + PASSWORD_NEAR]) else m.group(0), s)

    def _ip_rep(m: re.Match[str]) -> str:
        o = [int(m.group(i)) for i in range(1, 5)]
        if any(x > 255 for x in o):
            return m.group(0)
        if (
            o[0] in (0, 10, 127)
            or (o[0] == 192 and o[1] == 168)
            or (o[0] == 172 and 16 <= o[1] <= 31)
            or (o[0] == 100 and 64 <= o[1] <= 127)
            or (o[0] == 169 and o[1] == 254)
        ):
            return m.group(0)
        return "[REDACTED-IP]"

    return IPV4_RE.sub(_ip_rep, s)


def norm_ts(val) -> str:
    if not val:
        return ""
    if isinstance(val, (int, float)):
        return datetime.fromtimestamp(val / (1000 if val > 1e12 else 1), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    s = str(val).strip()
    if len(s) >= 19 and s[4] == "-" and s[10] in ("T", " "):
        return s[:19].replace(" ", "T") + "Z"
    return s[:20]


def short_label(text: str, fallback: str) -> str:
    clean = " ".join(re.sub(r"[#`*>\[\]|]+", " ", text or "").split())
    return (clean[:26] + ("…" if len(clean) > 26 else "")) if clean else fallback


def tail_file_text(path: Path, max_bytes: int = 5_000_000) -> str:
    size = path.stat().st_size
    with path.open("rb") as f:
        if size > max_bytes:
            f.seek(size - max_bytes)
            f.readline()
        return f.read().decode("utf-8", "ignore")


def _relay_owner_peer_body(content: object) -> str | None:
    try:
        import butler_sync as _bs
        raw = content if isinstance(content, str) else "\n".join(
            str(b.get("text") or "") for b in (content if isinstance(content, list) else []) if isinstance(b, dict)
        )
        return _bs.relay_owner_words(raw)
    except Exception:
        return None


def _format_cross_session_peer_body(content: object) -> str | None:
    try:
        import butler_sync as _bs
        raw = content if isinstance(content, str) else "\n".join(
            str(b.get("text") or "") for b in (content if isinstance(content, list) else []) if isinstance(b, dict)
        )
        if "<agent-message" in raw or "[Subagent hand-back]" in raw:
            return None
        if "<cross-session-message" not in raw:
            return None
        return _bs._clean_system_event(raw)
    except Exception:
        return None


def parse_claude_jsonl_text(raw_text: str, max_turns: int = MAX_TURNS) -> tuple[list[dict], str]:
    msgs: list[dict] = []
    custom_title = ""
    for line in raw_text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        rec_type = obj.get("type")
        if rec_type == "custom-title" and obj.get("customTitle"):
            custom_title = str(obj["customTitle"]).strip()
            continue
        if rec_type == "attachment":
            att = obj.get("attachment")
            if not isinstance(att, dict) or att.get("type") != "queued_command":
                continue
            prompt = str(att.get("prompt") or "").strip()
            if not prompt or "<agent-message" in prompt or "[Subagent hand-back]" in prompt:
                continue
            ts = norm_ts(obj.get("timestamp") or att.get("timestamp"))
            origin = att.get("origin") if isinstance(att.get("origin"), dict) else {}
            probe = f"Another Claude session sent a message:\n{prompt}" if origin.get("kind") == "peer" and not prompt.startswith("Another Claude session sent a message:") else prompt
            own_peer = _relay_owner_peer_body(probe)
            if own_peer:
                text = scrub_secrets(own_peer)[:MAX_CHARS]
                if text:
                    msgs.append({"role": "user", "ts": ts, "text": text})
                continue
            peer_msg = _format_cross_session_peer_body(prompt)
            if peer_msg:
                text = scrub_secrets(peer_msg)[:MAX_CHARS]
                if text:
                    msgs.append({"role": "user", "ts": ts, "text": text})
                continue
            origin = att.get("origin") if isinstance(att.get("origin"), dict) else {}
            if not att.get("isMeta") and origin.get("kind") != "peer" and not SYSTEM_NOISE_RE.match(prompt):
                text = scrub_secrets(HANDOFF_CTX_RE.sub("", prompt).strip())[:MAX_CHARS]
                if text:
                    msgs.append({"role": "user", "ts": ts, "text": text})
            continue
        if rec_type not in ("user", "assistant"):
            continue
        if obj.get("isCompactSummary"):
            continue
        ts = norm_ts(obj.get("timestamp"))
        content = (obj.get("message") or {}).get("content", "")
        if obj.get("isMeta"):
            own_peer = _relay_owner_peer_body(content) if rec_type == "user" else None
            if own_peer:
                content = own_peer
            else:
                peer_msg = _format_cross_session_peer_body(content) if rec_type == "user" else None
                if not peer_msg:
                    continue
                content = peer_msg
        elif rec_type == "user":
            raw_str = content if isinstance(content, str) else ""
            if "<agent-message" in raw_str or "[Subagent hand-back]" in raw_str:
                continue
            peer_msg = _format_cross_session_peer_body(content)
            if peer_msg:
                content = peer_msg
        text = ""
        if isinstance(content, str):
            text = SYS_REMINDER_RE.sub("", content).strip()
        elif isinstance(content, list):
            parts = []
            has_tool_result_only = True
            for blk in content:
                if not isinstance(blk, dict):
                    continue
                btype = blk.get("type")
                if btype == "text" and blk.get("text"):
                    cleaned = SYS_REMINDER_RE.sub("", str(blk["text"])).strip()
                    if cleaned:
                        parts.append(cleaned)
                        has_tool_result_only = False
                elif btype != "tool_result":
                    has_tool_result_only = False
            if rec_type == "user" and has_tool_result_only:
                continue
            text = "\n".join(parts).strip()
        if not text:
            continue
        if rec_type == "user":
            text = HANDOFF_CTX_RE.sub("", text).strip()
            if not text or "【系统静默交班指令" in text or SYSTEM_NOISE_RE.match(text) or "[Request interrupted by user" in text:
                continue
        elif text.lstrip().startswith(("ALLOW_ROLLOVER", "VETO_ROLLOVER")):
            continue
        text = scrub_secrets(text)[:MAX_CHARS]
        if rec_type == "assistant" and msgs and msgs[-1]["role"] == "assistant":
            if text not in msgs[-1]["text"]:
                msgs[-1]["text"] = (msgs[-1]["text"] + "\n\n" + text)[-MAX_CHARS:]
                if ts:
                    msgs[-1]["ts"] = ts
            continue
        msgs.append({"role": rec_type, "ts": ts, "text": text})
    return msgs[-max_turns:], custom_title


def parse_codex_jsonl_text(raw_text: str, max_turns: int = MAX_TURNS) -> list[dict]:
    msgs: list[dict] = []
    for line in raw_text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        ts = norm_ts(obj.get("timestamp"))
        ptype = obj.get("type")
        payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
        if ptype == "response_item" and payload.get("type") == "message":
            role = payload.get("role")
            if role not in ("user", "assistant"):
                continue
            parts = [str(it.get("text")) for it in (payload.get("content") or []) if isinstance(it, dict) and it.get("text")]
            text = "\n".join(parts).strip()
            if not text:
                continue
            if role == "user":
                text = HANDOFF_CTX_RE.sub("", text).strip()
                if not text or "【系统静默交班指令" in text or SYSTEM_NOISE_RE.match(text) or "# AGENTS.md instructions" in text or "<environment_context>" in text:
                    continue
            elif text.lstrip().startswith(("ALLOW_ROLLOVER", "VETO_ROLLOVER")):
                continue
            text = scrub_secrets(text)[:MAX_CHARS]
            if msgs and msgs[-1]["role"] == role and msgs[-1]["text"] == text:
                continue
            msgs.append({"role": role, "ts": ts, "text": text})
        elif ptype == "event_msg" and payload.get("type") in ("user_message", "agent_message"):
            role = "user" if payload["type"] == "user_message" else "assistant"
            text = scrub_secrets(str(payload.get("message") or "").strip())[:MAX_CHARS]
            if not text:
                continue
            if msgs and msgs[-1]["role"] == role and msgs[-1]["text"] == text:
                continue
            msgs.append({"role": role, "ts": ts, "text": text})
    return msgs[-max_turns:]


def is_human_msgs(msgs: list[dict], pinned: bool = False) -> bool:
    if not msgs:
        return False
    if pinned:
        return True
    users = [m for m in msgs if m.get("role") == "user"]
    if not users:
        return False
    first_u = users[0].get("text") or ""
    if BOT_PROMPT_RE.search(first_u):
        return False
    return True


def run_ssh(host: str, cmd: str, timeout: int = 14) -> tuple[int, str]:
    try:
        r = subprocess.run(
            ["ssh", "-n", "-o", "ConnectTimeout=4", "-o", "BatchMode=yes", host, cmd],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
        return r.returncode, r.stdout
    except Exception:
        return 1, ""


def mc_json(*args: str) -> object | None:
    env = dict(os.environ, MULTICA_WORKSPACE_ID=WORKSPACE_ID)
    try:
        r = subprocess.run(
            [MULTICA_BIN, "--profile", "desktop-api.multica.ai", *args, "--output", "json"],
            capture_output=True,
            text=True,
            timeout=15,
            env=env,
        )
        if r.returncode != 0:
            return None
        return json.loads(r.stdout)
    except Exception:
        return None


def parse_multica_comments(comments: list[dict], max_turns: int = MAX_TURNS) -> list[dict]:
    msgs: list[dict] = []
    for c in comments:
        raw = str(c.get("content") or "").strip()
        if not raw:
            continue
        # Transport status belongs in Butler's delivery UI, not in the shared
        # transcript as an apparent new owner instruction.
        if re.match(r"^<!--\s*claude-delivery:[a-z0-9-]+\s*-->", raw, re.I):
            continue
        is_assistant = (
            raw.startswith("<!-- studio-brain-reply -->")
            or raw.startswith("<!-- carbon-reply -->")
            or raw.startswith("<!-- claude-relay-reply -->")
            or raw.startswith("<!-- claude-reply:")
            or raw.startswith("<!-- codex-relay-reply -->")
            or raw.startswith("<!-- sol-relay-reply -->")
            # Every relay marks its replies "<!-- <name>-reply[:<key>] -->" (same rule as the panel server).
            or re.match(r"<!--\s*[a-z0-9-]*reply(?::[a-z0-9._-]+)?\s*-->", raw, re.I) is not None
            or str(c.get("author_type") or "") == "agent"
        )
        clean = HTML_TAG_COMMENT_RE.sub("", raw).strip()
        if not is_assistant:
            clean = HANDOFF_CTX_RE.sub("", clean).strip()
        if not clean:
            continue
        clean = scrub_secrets(clean)[:MAX_CHARS]
        ts = norm_ts(c.get("created_at"))
        msgs.append({"role": "assistant" if is_assistant else "user", "ts": ts, "text": clean})
    return msgs[-max_turns:]


def collect_inbox(chats: dict[str, dict], host_status: dict[str, dict]) -> None:
    if not INBOX_DIR.is_dir():
        return
    # Prefer structured newmbp/ subdir; fallback to legacy root json files only if subdir empty
    newmbp_dir = INBOX_DIR / "newmbp"
    files = sorted(newmbp_dir.glob("*.json")) if newmbp_dir.is_dir() and any(newmbp_dir.glob("*.json")) else sorted(INBOX_DIR.glob("*.json"))
    cnt = 0
    for p in files:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            slug = d.get("slug") or p.stem
            if d.get("messages"):
                chats[slug] = d
                cnt += 1
        except Exception:
            pass
    host_status["newmbp"] = {"ok": cnt > 0, "chats": cnt, "mode": "push-inbox"}


def collect_claude_pair(
    chats: dict[str, dict],
    slug: str,
    title: str,
    session_ids: str | list[str],
) -> None:
    """Studio 侧已独立收口 Opus 与 Fable；跨代无缝拼接最近 80 轮，旧 MBP 本地续聊由远端采集独立同步。"""
    id_list = [session_ids] if isinstance(session_ids, str) else [x for x in session_ids if x]
    if not id_list:
        return
    all_msgs: list[dict] = []
    latest_mtime = 0.0
    latest_sid = id_list[-1]
    for sid in id_list:
        studio_p = HOME / ".claude" / "projects" / "-Users-studio-OrbitCore" / f"{sid}.jsonl"
        if not studio_p.exists():
            continue
        latest_mtime = max(latest_mtime, studio_p.stat().st_mtime)
        latest_sid = sid
        raw_text = tail_file_text(studio_p, 5_000_000)
        if not raw_text:
            continue
        msgs, _ = parse_claude_jsonl_text(raw_text)
        all_msgs.extend(msgs)
    if not all_msgs:
        return
    chats[slug] = {
        "slug": slug,
        "title": title,
        "family": "claude",
        "host": "studio",
        "conv_id": latest_sid,
        "pinned": True,
        "updated_at": all_msgs[-1].get("ts") or norm_ts(latest_mtime),
        "messages": all_msgs[-MAX_TURNS:],
    }


def collect_multica_channels_and_decisions(chats: dict[str, dict]) -> None:
    cut = cutoff_iso(AUTO_DAYS)
    raw_issues = mc_json("issue", "list", "--project", CHAT_PROJECT_ID, "--limit", "50")
    issues = raw_issues.get("issues") if isinstance(raw_issues, dict) else raw_issues
    if isinstance(issues, list):
        for iss in issues:
            iid = iss.get("id")
            title = str(iss.get("title") or "").strip()
            if not iid or not title:
                continue
            meta = iss.get("metadata") or {}
            if not isinstance(meta, dict):
                meta = {}
            ch_key = str(meta.get("butler_channel") or meta.get("channel") or "").strip().lower()
            tlow = title.lower()
            upd_iss = norm_ts(iss.get("updated_at"))

            # Opus / Fable cards supplement JSONL if card has newer turns
            if iid in ("00000000-0000-4000-8000-000000000066", "00000000-0000-4000-8000-000000000067"):
                comments = mc_json("issue", "comment", "list", iid)
                if isinstance(comments, list) and comments:
                    cmsgs = parse_multica_comments(comments)
                    target_slug = "studio-opus" if iid == "00000000-0000-4000-8000-000000000066" else "studio-fable"
                    if target_slug in chats and cmsgs:
                        last_ts = chats[target_slug].get("updated_at") or ""
                        extra = [m for m in cmsgs if (m.get("ts") or "") > last_ts]
                        if extra:
                            chats[target_slug]["messages"] = (chats[target_slug]["messages"] + extra)[-MAX_TURNS:]
                            chats[target_slug]["updated_at"] = extra[-1].get("ts") or last_ts
                continue

            slug = None
            display = title
            family = "antigravity"
            pinned = False
            if iid == "00000000-0000-4000-8000-000000000064" or "studio-brain" in tlow or "studio 主脑" in title or "butler（我" in tlow:
                slug = "studio-brain"
                display = "Mac Studio · Butler 主脑（Antigravity 24/7）"
                family = "antigravity"
                pinned = True
            elif "carbon" in ch_key or "carbon" in tlow:
                slug = "studio-carbon"
                display = "Mac Studio · Carbon 替身通道（Butler 直连）"
                family = "antigravity"
                pinned = True
            elif "sol" in ch_key or "sol" in tlow or "codex" in ch_key or "codex" in tlow:
                slug = "studio-sol"
                display = "Mac Studio · Sol 6.2 Extra High 主控（Codex）"
                family = "codex"
                pinned = True
            elif ch_key or (upd_iss >= cut and iss.get("status") not in ("cancelled", "done")):
                slug = re.sub(r"[^a-z0-9_-]+", "-", ch_key or f"butler-card-{iid[:8]}").strip("-")
                display = f"Butler 频道 · {title}"
                family = str(meta.get("family") or "butler")
            else:
                continue

            comments = mc_json("issue", "comment", "list", iid)
            if not isinstance(comments, list) or not comments:
                continue
            msgs = parse_multica_comments(comments)
            if not msgs:
                continue
            if not pinned and (msgs[-1].get("ts") or "") < cut:
                continue
            chats[slug] = {
                "slug": slug,
                "title": display,
                "family": family,
                "host": "studio",
                "conv_id": iid,
                "pinned": pinned,
                "updated_at": msgs[-1].get("ts") or now_iso(),
                "messages": msgs,
            }

    # Consolidate recent Boss Decisions / Butler Asks across all projects (last 10 days)
    all_raw = mc_json("issue", "list", "--limit", "60")
    all_issues = all_raw.get("issues") if isinstance(all_raw, dict) else all_raw
    decision_msgs: list[dict] = []
    if isinstance(all_issues, list):
        for iss in all_issues:
            meta = iss.get("metadata") or {}
            if not isinstance(meta, dict):
                continue
            if not meta.get("ask") and not meta.get("bossask") and not meta.get("boss_decision") and not meta.get("ask_answer"):
                continue
            upd = norm_ts(iss.get("updated_at"))
            if upd < cut:
                continue
            ident = iss.get("identifier") or ""
            title = str(iss.get("title") or "").strip()
            ask_raw = str(meta.get("ask") or meta.get("bossask") or "")
            q_text = title
            try:
                ao = json.loads(ask_raw) if ask_raw.startswith("{") else {}
                if ao.get("q"):
                    q_text = str(ao["q"])
            except Exception:
                pass
            ans = str(meta.get("boss_decision") or "").strip()
            if not ans and meta.get("ask_answer"):
                aa_raw = str(meta.get("ask_answer"))
                try:
                    aa = json.loads(aa_raw) if aa_raw.startswith("{") else {}
                    ans = " / ".join(x for x in (aa.get("choice"), aa.get("text")) if x).strip() or aa_raw
                except Exception:
                    ans = aa_raw
            if ans:
                decision_msgs.append({"role": "user", "ts": upd, "text": scrub_secrets(f"[{ident}] 拍板「{q_text}」→ {ans}")})
            else:
                decision_msgs.append({"role": "assistant", "ts": upd, "text": scrub_secrets(f"[{ident}] 待老板拍板：{q_text}（状态：{iss.get('status')}）")})
    if decision_msgs:
        decision_msgs.sort(key=lambda x: x["ts"])
        chats["butler-decisions"] = {
            "slug": "butler-decisions",
            "title": "Butler 拍板台 · 老板近期决策与待拍板",
            "family": "butler",
            "host": "butler-panel",
            "conv_id": "butler-decisions",
            "pinned": False,
            "updated_at": decision_msgs[-1]["ts"],
            "messages": decision_msgs[-40:],
        }


def collect_studio_local_auto(chats: dict[str, dict], host_status: dict[str, dict]) -> None:
    cut_ts = time.time() - AUTO_DAYS * 86400
    cut_iso = cutoff_iso(AUTO_DAYS)
    seen_cids = {str(d.get("conv_id") or "") for d in chats.values()}
    # Known duplicate fork of Fable from smoke probe (skip if main studio-fable already exists)
    seen_cids.add("00000000-0000-4000-8000-000000000068")
    added = 0
    # The Sol channel answers from its own Codex thread: that thread is the same conversation
    # as studio-sol and must not be listed a second time under another slug.
    try:
        sol_thread = str(json.loads((HOME / "brain-hub" / "sol-state.json").read_text(encoding="utf-8")).get("thread_id") or "")
    except Exception:
        sol_thread = ""
    try:
        agy_st = json.loads((HOME / "brain-hub" / "state.json").read_text(encoding="utf-8"))
        for ch_ent in (agy_st.get("channels") or {}).values():
            if ch_ent.get("conversation_id"):
                seen_cids.add(str(ch_ent["conversation_id"]))
    except Exception:
        pass
    if _sess_reg:
        seen_cids.update(_sess_reg.get_all_known_ids())
    seen_cids.update({
        "00000000-0000-4000-8000-000000000062",
        "00000000-0000-4000-8000-000000000063",
        "00000000-0000-4000-8000-000000000059",
        "00000000-0000-4000-8000-000000000060",
    })

    # Local Codex (fill studio-sol if sparse, plus any other human Codex session)
    sess_root = HOME / ".codex" / "sessions"
    if sess_root.is_dir():
        for p in sorted(sess_root.rglob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)[:25]:
            if p.stat().st_mtime < cut_ts:
                continue
            try:
                raw = tail_file_text(p, 2_000_000)
                if "multica_workspaces" in raw[:4000]:
                    continue
                msgs = parse_codex_jsonl_text(raw)
                if not is_human_msgs(msgs):
                    continue
                upd = msgs[-1].get("ts") or norm_ts(p.stat().st_mtime)
                if upd < cut_iso:
                    continue
                if "studio-sol" not in chats or len(chats["studio-sol"].get("messages") or []) <= 2:
                    chats["studio-sol"] = {
                        "slug": "studio-sol",
                        "title": "Mac Studio · Sol 6.2 Extra High 主控（Codex）",
                        "family": "codex",
                        "host": "studio",
                        "conv_id": p.stem,
                        "pinned": True,
                        "updated_at": upd,
                        "messages": msgs,
                    }
                    seen_cids.add(p.stem)
                    added += 1
                    continue
                if p.stem in seen_cids or (sol_thread and (p.stem.endswith(sol_thread) or sol_thread in p.stem)):
                    continue
                first_u = next((m["text"] for m in msgs if m["role"] == "user"), "")
                slug = f"studio-codex-{p.stem[-8:]}"
                chats[slug] = {
                    "slug": slug,
                    "title": f"Mac Studio · {short_label(first_u, p.stem[-8:])}（Codex）",
                    "family": "codex",
                    "host": "studio",
                    "conv_id": p.stem,
                    "pinned": False,
                    "updated_at": upd,
                    "messages": msgs,
                }
                seen_cids.add(p.stem)
                added += 1
            except Exception:
                continue

    # Local Claude non-worker human sessions on Studio
    croot = HOME / ".claude" / "projects"
    if croot.is_dir():
        for p in sorted(croot.glob("*/*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)[:40]:
            sp = str(p)
            if any(x in sp for x in ("subagents", "ai-channel-check", "workdir", "multica")):
                continue
            if p.stat().st_mtime < cut_ts or p.stem in seen_cids or p.stem.startswith("2a7cff01"):
                continue
            try:
                raw = tail_file_text(p, 4_000_000)
                msgs, ctitle = parse_claude_jsonl_text(raw)
                if not is_human_msgs(msgs):
                    continue
                upd = msgs[-1].get("ts") or norm_ts(p.stat().st_mtime)
                if upd < cut_iso:
                    continue
                first_u = next((m["text"] for m in msgs if m["role"] == "user"), "")
                slug = f"studio-claude-{p.stem[:8]}"
                chats[slug] = {
                    "slug": slug,
                    "title": f"Mac Studio · {short_label(ctitle or first_u, p.stem[:8])}（Claude）",
                    "family": "claude",
                    "host": "studio",
                    "conv_id": p.stem,
                    "pinned": False,
                    "updated_at": upd,
                    "messages": msgs,
                }
                seen_cids.add(p.stem)
                added += 1
            except Exception:
                continue

    host_status["studio"] = {"ok": True, "chats": sum(1 for d in chats.values() if "studio" in str(d.get("host", ""))), "auto_added": added}


# Universal remote collector script run via Python over SSH on macOS (oldmbp/macmini) AND Windows (winbox/tonii/zenbook)
# Emits pure ASCII JSON (ensure_ascii=True) so Windows GBK/CP936 console encoding can NEVER corrupt UTF-8!
REMOTE_COLLECTOR_PY = r"""
import json, os, re, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import session_registry as _sess_reg
except Exception:
    _sess_reg = None

HANDOFF_CTX_RE = re.compile(r"<HANDOFF_CONTEXT>[\s\S]*?</HANDOFF_CONTEXT>\s*")

HOST = sys.argv[1]
AUTO_DAYS = int(sys.argv[2])
MAX_TURNS = 80
MAX_CHARS = 5500
HOME = Path.home()
CUT_TS = time.time() - AUTO_DAYS * 86400
CUT_ISO = (datetime.now(timezone.utc) - timedelta(days=AUTO_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")

PINNED = {
    "oldmbp": {
        "57644b91": ("oldmbp-c2", "旧 MBP · C2 长期主力对话（Claude）"),
        "c8965948": ("oldmbp-opus-local", "旧 MBP 本地桌面 · Opus 对话（Claude）"),
        "7dbbd2a8": ("oldmbp-fable-local", "旧 MBP 本地桌面 · Fable 对话（Claude）"),
    },
    "winbox": {
        "1dbae270": ("winbox-main", "WinBox · market-desk 主控对话（Claude）"),
    },
    "tonii": {
        "85f0645d": ("tonii-main", "5090 桌面（tonii）· 主控对话（Antigravity）"),
    },
}
SKIP_PREFIXES = {}

SYS_REM_RE = re.compile(r"<system-reminder>[\s\S]*?</system-reminder>\s*")
NOISE_RE = re.compile(r"^(?:<task-notification>|<command-name>|<local-command|Base directory for this skill:|This session is being continued from a previous conversation)", re.S)
BOT_RE = re.compile(r"(?:You are running as a local coding agent for a Multica workspace|Reply with exactly:\s*OK|只回一个字|只回两个字：收到|Explain only the selected course passage|\[SHARED-CHATS-DIGEST\])", re.I)
SUBAGENT_RE = re.compile(r"^(?:You are a (?:research|browser|coding|qa)|Navigate to |Open https?://.*and report)", re.I)

def norm_ts(val):
    if not val: return ""
    if isinstance(val, (int, float)):
        return datetime.fromtimestamp(val / (1000 if val > 1e12 else 1), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    s = str(val).strip()
    if len(s) >= 19 and s[4] == "-" and s[10] in ("T", " "):
        return s[:19].replace(" ", "T") + "Z"
    return s[:20]

def tail_lines(path, max_bytes=4_500_000):
    sz = path.stat().st_size
    st = max(0, sz - max_bytes)
    with path.open("rb") as f:
        if st > 0:
            f.seek(st); f.readline()
        return f.read().decode("utf-8", "ignore").splitlines()

def short_lbl(text, fb):
    c = " ".join(re.sub(r"[#`*>\[\]|]+", " ", text or "").split())
    return (c[:26] + ("..." if len(c) > 26 else "")) if c else fb

def ok_human(msgs, pinned):
    if not msgs: return False
    if pinned: return True
    users = [m for m in msgs if m["role"] == "user"]
    if not users: return False
    fu = users[0]["text"]
    if BOT_RE.search(fu): return False
    if len(users) == 1 and SUBAGENT_RE.match(fu): return False
    return True

def parse_claude(path):
    msgs = []; title = ""
    for line in tail_lines(path, 5_500_000):
        if not line.strip(): continue
        try: o = json.loads(line)
        except Exception: continue
        rt = o.get("type")
        if rt == "custom-title" and o.get("customTitle"):
            title = str(o["customTitle"]).strip(); continue
        if rt not in ("user", "assistant") or o.get("isMeta") or o.get("isCompactSummary"): continue
        ts = norm_ts(o.get("timestamp"))
        c = (o.get("message") or {}).get("content", "")
        text = ""
        if isinstance(c, str):
            text = SYS_REM_RE.sub("", c).strip()
        elif isinstance(c, list):
            parts = []; only_tr = True
            for b in c:
                if not isinstance(b, dict): continue
                bt = b.get("type")
                if bt == "text" and b.get("text"):
                    cl = SYS_REM_RE.sub("", str(b["text"])).strip()
                    if cl: parts.append(cl); only_tr = False
                elif bt != "tool_result": only_tr = False
            if rt == "user" and only_tr: continue
            text = "\n".join(parts).strip()
        if not text: continue
        if rt == "user" and (NOISE_RE.match(text) or "[Request interrupted by user" in text): continue
        text = text[:MAX_CHARS]
        if rt == "assistant" and msgs and msgs[-1]["role"] == "assistant":
            if text not in msgs[-1]["text"]:
                msgs[-1]["text"] = (msgs[-1]["text"] + "\n\n" + text)[-MAX_CHARS:]
                if ts: msgs[-1]["ts"] = ts
            continue
        msgs.append({"role": rt, "ts": ts, "text": text})
    return msgs[-MAX_TURNS:], title

def parse_ag(cdir):
    full = cdir / ".system_generated" / "logs" / "transcript_full.jsonl"
    comp = cdir / ".system_generated" / "logs" / "transcript.jsonl"
    p = full if full.exists() else comp
    if not p.exists(): return [], ""
    msgs = []
    for line in tail_lines(p, 3_500_000):
        if not line.strip(): continue
        try: o = json.loads(line)
        except Exception: continue
        st = (o.get("type") or "").upper()
        ts = norm_ts(o.get("created_at") or o.get("timestamp"))
        if st == "USER_INPUT":
            t = (o.get("content") or o.get("user_response") or o.get("text") or "").strip()
            m = re.search(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>", t)
            if m: t = m.group(1).strip()
            t = re.sub(r"<ADDITIONAL_METADATA>[\s\S]*?</ADDITIONAL_METADATA>", "", t).strip()
            if t: msgs.append({"role": "user", "ts": ts, "text": t[:MAX_CHARS]})
        elif st in ("PLANNER_RESPONSE", "ASSISTANT_RESPONSE", "RESPONSE"):
            t = (o.get("content") or o.get("response") or o.get("modified_response") or o.get("text") or "").strip()
            if t and not (msgs and msgs[-1]["role"] == "assistant" and msgs[-1]["text"] == t):
                msgs.append({"role": "assistant", "ts": ts, "text": t[:MAX_CHARS]})
    return msgs[-MAX_TURNS:], norm_ts(p.stat().st_mtime)

def parse_codex(path):
    msgs = []
    for line in tail_lines(path, 2_000_000):
        if not line.strip(): continue
        try: o = json.loads(line)
        except Exception: continue
        ts = norm_ts(o.get("timestamp"))
        pt = o.get("type"); pl = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        if pt == "event_msg" and pl.get("type") in ("user_message", "agent_message"):
            r = "user" if pl["type"] == "user_message" else "assistant"
            t = str(pl.get("message") or "").strip()[:MAX_CHARS]
            if t and not (msgs and msgs[-1]["role"] == r and msgs[-1]["text"] == t):
                msgs.append({"role": r, "ts": ts, "text": t})
    return msgs[-MAX_TURNS:]

out = []
pin_map = PINNED.get(HOST, {})
skip_set = SKIP_PREFIXES.get(HOST, set())

# 1. Claude
croot = HOME / ".claude" / "projects"
if croot.is_dir():
    cands = [
        p for p in croot.glob("*/*.jsonl")
        if not any(x in str(p).lower() for x in ("subagents", "ai-channel-check", "multica", "workdir", "bridge-work", "modeltest"))
    ]
    cands.sort(key=lambda x: x.stat().st_mtime, reverse=True)
    for p in cands[:40]:
        p8 = p.stem[:8]
        if p8 in skip_set: continue
        pinned = pin_map.get(p8)
        if not pinned and p.stat().st_mtime < CUT_TS: continue
        msgs, ctitle = parse_claude(p)
        if not ok_human(msgs, bool(pinned)): continue
        upd = msgs[-1]["ts"] or norm_ts(p.stat().st_mtime)
        if not pinned and upd < CUT_ISO: continue
        if pinned:
            slug, title = pinned
        else:
            fu = next((m["text"] for m in msgs if m["role"] == "user"), "")
            slug = f"{HOST}-claude-{p8}"
            title = f"{HOST} · {short_lbl(ctitle or fu, p8)}（Claude）"
        out.append({"slug": slug, "title": title, "family": "claude", "host": HOST, "conv_id": p.stem, "pinned": bool(pinned), "updated_at": upd, "messages": msgs})

# 2. Antigravity
broot = HOME / ".gemini" / "antigravity" / "brain"
if broot.is_dir():
    for d in sorted(broot.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
        if not d.is_dir() or d.name == "tempmediaStorage": continue
        p8 = d.name[:8]
        pinned = pin_map.get(p8)
        tr = d / ".system_generated" / "logs" / "transcript.jsonl"
        trf = d / ".system_generated" / "logs" / "transcript_full.jsonl"
        if not tr.exists() and not trf.exists(): continue
        mt = max(tr.stat().st_mtime if tr.exists() else 0, trf.stat().st_mtime if trf.exists() else 0)
        if not pinned and mt < CUT_TS: continue
        msgs, m_iso = parse_ag(d)
        if not ok_human(msgs, bool(pinned)): continue
        upd = msgs[-1]["ts"] or m_iso
        if not pinned and upd < CUT_ISO: continue
        if pinned:
            slug, title = pinned
        else:
            fu = next((m["text"] for m in msgs if m["role"] == "user"), "")
            slug = f"{HOST}-agy-{p8}"
            title = f"{HOST} · {short_lbl(fu, p8)}（Antigravity）"
        out.append({"slug": slug, "title": title, "family": "antigravity", "host": HOST, "conv_id": d.name, "pinned": bool(pinned), "updated_at": upd, "messages": msgs})

# 3. Codex
xroot = HOME / ".codex" / "sessions"
if xroot.is_dir():
    for p in sorted(xroot.rglob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)[:15]:
        if p.stat().st_mtime < CUT_TS: continue
        msgs = parse_codex(p)
        if not ok_human(msgs, False): continue
        upd = msgs[-1]["ts"] or norm_ts(p.stat().st_mtime)
        if upd < CUT_ISO: continue
        fu = next((m["text"] for m in msgs if m["role"] == "user"), "")
        s8 = p.stem[-8:]
        out.append({"slug": f"{HOST}-codex-{s8}", "title": f"{HOST} · {short_lbl(fu, s8)}（Codex）", "family": "codex", "host": HOST, "conv_id": p.stem, "pinned": False, "updated_at": upd, "messages": msgs})

print(json.dumps(out, ensure_ascii=True))
"""


def collect_remote_host(chats: dict[str, dict], host: str, is_windows: bool, host_status: dict[str, dict]) -> None:
    py_bin = "python" if is_windows else "python3"
    try:
        r = subprocess.run(
            ["ssh", "-o", "ConnectTimeout=4", "-o", "BatchMode=yes", host, py_bin, "-", host, str(AUTO_DAYS)],
            input=REMOTE_COLLECTOR_PY,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=22,
        )
        if r.returncode != 0 or not r.stdout.strip():
            host_status[host] = {"ok": False, "chats": 0, "reason": "unreachable_or_empty"}
            return
        # Find JSON array line cleanly in case login banner printed anything
        raw = r.stdout.strip()
        idx = raw.find("[")
        if idx < 0:
            host_status[host] = {"ok": False, "chats": 0, "reason": "bad_output"}
            return
        items = json.loads(raw[idx:])
        cnt = 0
        for d in items:
            if not isinstance(d, dict) or not d.get("messages"):
                continue
            # Scrub on Studio hub too (defense in depth!)
            for m in d["messages"]:
                m["text"] = scrub_secrets(str(m.get("text") or ""))[:MAX_CHARS]
            d["title"] = scrub_secrets(str(d.get("title") or d.get("slug") or ""))
            slug = d["slug"]
            # Avoid overwriting a newer entry with the same slug
            if slug in chats and (chats[slug].get("updated_at") or "") > (d.get("updated_at") or ""):
                continue
            chats[slug] = d
            cnt += 1
        host_status[host] = {"ok": True, "chats": cnt, "mode": "ssh-auto"}
    except Exception as e:
        host_status[host] = {"ok": False, "chats": 0, "reason": str(e)[:60]}


READ_CHAT_PY = '''#!/usr/bin/env python3
"""Quick CLI to inspect sibling conversations & two-tier memory pool in ~/shared-chats."""
import argparse, json, sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
CHATS = BASE / "chats"
SUMMARIES = BASE / "summaries"
MEMORY = BASE / "memory"

def load_all():
    res = {}
    for p in sorted(CHATS.glob("*.json")):
        try:
            res[p.stem] = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return res

def show_file(path: Path, missing_msg: str):
    print(path.read_text(encoding="utf-8") if path.exists() else missing_msg)

def main():
    ap = argparse.ArgumentParser(description="Read shared main-control chat history & two-tier AI memory pool")
    ap.add_argument("slug", nargs="?", help="Chat slug (omit to list all)")
    ap.add_argument("--tail", type=int, default=12, help="Show last N turns")
    ap.add_argument("--timeline", action="store_true", help="Show cross-chat timeline")
    ap.add_argument("--digest", action="store_true", help="Show global mainline AI digest (DIGEST.md)")
    ap.add_argument("--capsule", action="store_true", help="Show lightweight ~1.5k-token context capsule (CAPSULE.md)")
    ap.add_argument("--decisions", action="store_true", help="Show boss decisions & preferences (DECISIONS.md + PREFERENCES.md)")
    ap.add_argument("--chores", action="store_true", help="Show rolling 7d chores & pending reminders (CHORES.md)")
    ap.add_argument("--project", help="Show Living Truth card for a mainline project (e.g. orbitapp, butler-fleet, market-desk)")
    ap.add_argument("--health", action="store_true", help="Show sync/digest health watchdog JSON")
    ap.add_argument("--summary", action="store_true", help="Show AI summary for given slug")
    ap.add_argument("--search", help="Keyword search across all chats")
    args = ap.parse_args()

    if args.digest:
        show_file(BASE / "DIGEST.md", "DIGEST.md 尚未生成。")
        return
    if args.capsule:
        show_file(MEMORY / "CAPSULE.md", "memory/CAPSULE.md 尚未生成。")
        return
    if args.decisions:
        show_file(MEMORY / "DECISIONS.md", "memory/DECISIONS.md 尚未生成。")
        p_pref = MEMORY / "PREFERENCES.md"
        if p_pref.exists():
            print("\\n" + p_pref.read_text(encoding="utf-8"))
        return
    if args.chores:
        show_file(MEMORY / "CHORES.md", "memory/CHORES.md 尚未生成。")
        return
    if args.project:
        p_proj = MEMORY / "projects" / f"{args.project}.md"
        avail = sorted(x.stem for x in (MEMORY / "projects").glob("*.md")) if (MEMORY / "projects").is_dir() else []
        show_file(p_proj, f"Unknown project {args.project}. Available: {', '.join(avail)}")
        return
    if args.health:
        show_file(BASE / "HEALTH.json", "HEALTH.json 尚未生成。")
        return
    if args.timeline:
        show_file(BASE / "RECENT_TIMELINE.md", "RECENT_TIMELINE.md 尚未生成。")
        return

    data = load_all()
    if args.search:
        kw = args.search.lower()
        for slug, d in data.items():
            for m in d.get("messages") or []:
                if kw in (m.get("text") or "").lower():
                    who = {"user": "老板", "peer": "主控直连"}.get(m.get("role"), "助手")
                    print(f"[{slug} | {m.get('ts','')} | {who}] {m['text'][:400].replace(chr(10), ' ')}")
        return

    if not args.slug:
        show_file(BASE / "INDEX.md", "INDEX.md 尚未生成。")
        return

    if args.summary:
        show_file(SUMMARIES / f"{args.slug}.md", f"No summary yet for {args.slug}")
        return

    d = data.get(args.slug)
    if not d:
        print(f"Unknown slug: {args.slug}. Available: {', '.join(sorted(data))}", file=sys.stderr)
        sys.exit(1)
    print(f"# {d.get('title')} ({d.get('host')}, updated {d.get('updated_at')})\\n")
    for m in (d.get("messages") or [])[-args.tail:]:
        who = {"user": "老板", "peer": "主控直连"}.get(m.get("role"), "助手")
        print(f"### [{m.get('ts','')}] {who}\\n{m.get('text','')}\\n")

if __name__ == "__main__":
    main()
'''


def trim_and_dedupe(chats: dict[str, dict]) -> list[dict]:
    # Dedupe identical conv_id across hosts (keep pinned or newest)
    by_cid: dict[str, dict] = {}
    others: list[dict] = []
    for d in chats.values():
        cid = str(d.get("conv_id") or "").strip()
        if not cid or cid == d.get("slug"):
            others.append(d)
            continue
        prev = by_cid.get(cid)
        if not prev:
            by_cid[cid] = d
            continue
        # The original Claude main sessions now have one authoritative host:
        # their complete journals were cut over to Studio, not merged back.
        if cid in {"00000000-0000-4000-8000-000000000059", "00000000-0000-4000-8000-000000000060"}:
            if d.get("host") == "studio":
                by_cid[cid] = d
            continue
        # Prefer pinned, otherwise newer updated_at
        prev_key = (1 if prev.get("pinned") else 0, prev.get("updated_at") or "")
        cur_key = (1 if d.get("pinned") else 0, d.get("updated_at") or "")
        if cur_key > prev_key:
            by_cid[cid] = d

    merged = list(by_cid.values()) + others
    merged.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
    # Keep all pinned + most recent auto-discovered up to MAX_TOTAL_CHATS
    pinned_list = [d for d in merged if d.get("pinned")]
    auto_list = [d for d in merged if not d.get("pinned")]
    budget = max(0, MAX_TOTAL_CHATS - len(pinned_list))
    final = pinned_list + auto_list[:budget]
    final.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
    # The client may record a real peer input as a protocol user turn.
    # Never feed tagged peer words into the owner's decision stream.
    for chat in final:
        for message in chat.get("messages") or []:
            if message.get("role") == "user" and re.match(
                r"^\s*(?:<!--\s*peer-talk:[a-z0-9-]+->[a-z0-9-]+\s*-->|【跨主控直连\s*·)",
                str(message.get("text") or ""), re.I,
            ):
                message["role"] = "peer"
    return final


def render_outputs(ordered: list[dict], host_status: dict[str, dict]) -> None:
    stamp = now_iso()
    tmp_dir = Path(tempfile.mkdtemp(prefix="shared-chats-build-"))
    try:
        chats_dir = tmp_dir / "chats"
        chats_dir.mkdir(parents=True, exist_ok=True)
        (tmp_dir / "read_chat.py").write_text(READ_CHAT_PY, encoding="utf-8")
        os.chmod(tmp_dir / "read_chat.py", 0o755)

        # Preserve latest generated DIGEST.md / DIGEST.json / summaries/ / memory/ from digest engine
        if DIGEST_OUT_DIR.is_dir():
            for name in ("DIGEST.md", "DIGEST.json"):
                src = DIGEST_OUT_DIR / name
                if src.is_file():
                    shutil.copy2(src, tmp_dir / name)
            for subdir in ("summaries", "memory"):
                s_src = DIGEST_OUT_DIR / subdir
                if s_src.is_dir():
                    shutil.copytree(s_src, tmp_dir / subdir, dirs_exist_ok=True)
        prev_health = OUT_DIR / "HEALTH.json"
        if prev_health.is_file():
            shutil.copy2(prev_health, tmp_dir / "HEALTH.json")

        hosts_ok = [h for h, st in host_status.items() if st.get("ok")]
        hosts_off = [h for h, st in host_status.items() if not st.get("ok")]

        # INDEX.md
        idx_lines = [
            "# 全主控互阅聊天总线（Shared Brain Bus v2）",
            "",
            f"> 最后同步（UTC）：`{stamp}` · 共收录 **{len(ordered)}** 个活跃对话（常驻主控 + 近 {AUTO_DAYS} 天自动发现）· 覆盖机器：`{', '.join(sorted(hosts_ok))}`"
            + (f"（离线/休眠跳过：`{', '.join(sorted(hosts_off))}`）" if hosts_off else "") + "。",
            "> **建议优先先读 `~/shared-chats/DIGEST.md`**（后台低成本模型每 5 分钟按需生成的全局智能摘要），再按需细读具体对话 `chats/<slug>.md`。",
            "",
            "## 主控与活跃对话目录",
            "",
            "| Slug | 对话 | 家族 | 所在机器 | 最近活跃 (UTC) | 条数 | 最近摘要 | 文件 |",
            "| :--- | :--- | :--- | :--- | :--- | ---: | :--- | :--- |",
        ]
        timeline_events: list[tuple[str, str, str, str]] = []

        for d in ordered:
            slug = d["slug"]
            msgs = d.get("messages") or []
            last_msg = msgs[-1]["text"].replace("\n", " ").replace("|", "/")[:85] if msgs else ""
            pin_tag = "★ " if d.get("pinned") else ""
            idx_lines.append(
                f"| `{slug}` | {pin_tag}{d.get('title', slug)} | `{d.get('family','')}` | `{d.get('host','')}` "
                f"| `{d.get('updated_at','')}` | {len(msgs)} | {last_msg} | `chats/{slug}.md` |"
            )

            (chats_dir / f"{slug}.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            md_lines = [
                f"# {d.get('title', slug)}",
                "",
                f"- Slug: `{slug}`",
                f"- Family: `{d.get('family', '')}` · Host: `{d.get('host', '')}` · Session: `{d.get('conv_id', '')}`",
                f"- Updated (UTC): `{d.get('updated_at', '')}` · Turns shown: {len(msgs)}",
                "",
                "---",
                "",
            ]
            for m in msgs:
                who = {"user": "老板", "peer": "主控直连"}.get(m.get("role"), "助手")
                ts = m.get("ts") or ""
                md_lines.append(f"### [{ts}] {who}")
                md_lines.append("")
                md_lines.append(m.get("text") or "")
                md_lines.append("")
                if ts:
                    timeline_events.append((ts, slug, who, (m.get("text") or "").replace("\n", " ")[:260]))
            (chats_dir / f"{slug}.md").write_text("\n".join(md_lines), encoding="utf-8")

        idx_lines.extend([
            "",
            "## 快速用法",
            "- **优先读全局智能摘要**：`~/shared-chats/DIGEST.md`（或 `python3 ~/shared-chats/read_chat.py --digest`）",
            "- 看跨机跨对话最新时间线：`~/shared-chats/RECENT_TIMELINE.md`",
            "- 看某个对话完整近 80 轮记录：`~/shared-chats/chats/<slug>.md`",
            "- 看某个对话的 AI 压缩摘要：`~/shared-chats/summaries/<slug>.md`",
            "- 关键词检索全部对话：`python3 ~/shared-chats/read_chat.py --search <关键词>`",
            "",
            "## 自动覆盖边界说明",
            "- 已自动扫描：Mac Studio / 新 MBP / 旧 MBP / WinBox / 5090 (tonii) / Mac mini / ZenBook 上的 Antigravity、Claude Code（含桌面端 Code 标签页）、Codex 本地会话，以及 Butler 频道与拍板记录。",
            "- 物理边界：纯浏览器网页端对话（如未落盘本地的 claude.ai / chatgpt.com 网页窗口）无法从本机磁盘自动读取；建议重要主线优先在桌面客户端或 Butler 中沟通。",
        ])
        (tmp_dir / "INDEX.md").write_text("\n".join(idx_lines) + "\n", encoding="utf-8")

        # COVERAGE.json for Butler UI & digest engine
        coverage = {
            "asOf": stamp,
            "autoDays": AUTO_DAYS,
            "totalChats": len(ordered),
            "pinnedCount": sum(1 for d in ordered if d.get("pinned")),
            "autoCount": sum(1 for d in ordered if not d.get("pinned")),
            "hosts": host_status,
            "slugs": [
                {
                    "slug": d["slug"],
                    "title": d.get("title", d["slug"]),
                    "family": d.get("family", ""),
                    "host": d.get("host", ""),
                    "pinned": bool(d.get("pinned")),
                    "updatedAt": d.get("updated_at", ""),
                    "turns": len(d.get("messages") or []),
                }
                for d in ordered
            ],
        }
        (tmp_dir / "COVERAGE.json").write_text(json.dumps(coverage, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        # RECENT_TIMELINE.md (keep latest 80 events across all active chats, deduplicating mirrored cross-host turns)
        timeline_events.sort(key=lambda x: x[0])
        dedup_tl: list[tuple[str, str, str, str]] = []
        for ts, slug, who, snippet in timeline_events:
            norm_snip = re.sub(r"\s+", " ", snippet).strip()
            if not norm_snip:
                continue
            is_dup = False
            for prev_idx in range(max(0, len(dedup_tl) - 25), len(dedup_tl)):
                pts, pslug, pwho, psnip = dedup_tl[prev_idx]
                pnorm = re.sub(r"\s+", " ", psnip).strip()
                if pwho == who and len(norm_snip) >= 12 and norm_snip[:64] == pnorm[:64]:
                    # Prefer studio-* canonical channel over mirrored inbox copy if both emitted identical turn
                    if slug.startswith("studio-") and not pslug.startswith("studio-"):
                        dedup_tl[prev_idx] = (ts, slug, who, snippet)
                    is_dup = True
                    break
            if not is_dup:
                dedup_tl.append((ts, slug, who, snippet))

        tl_lines = [
            "# 全主控最新跨对话时间线（最近 80 条）",
            "",
            f"> 最后同步（UTC）：`{stamp}` · 共覆盖 {len(ordered)} 个活跃会话",
            "",
        ]
        for ts, slug, who, snippet in dedup_tl[-80:]:
            tl_lines.append(f"- **`{ts}`** `[{slug}]` **{who}**：{snippet}")
        (tmp_dir / "RECENT_TIMELINE.md").write_text("\n".join(tl_lines) + "\n", encoding="utf-8")

        OUT_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.run(["rsync", "-a", "--delete", f"{tmp_dir}/", f"{OUT_DIR}/"], check=True)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def write_sync_health(host_status: dict[str, dict] | None, fanout_status: dict[str, dict]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    digest_health = {}
    dh_p = STATE_DIR / "digest-health.json"
    if dh_p.is_file():
        try:
            digest_health = json.loads(dh_p.read_text(encoding="utf-8"))
        except Exception:
            pass
    prev = {}
    hp = STATE_DIR / "sync-health.json"
    if hp.is_file():
        try:
            prev = json.loads(hp.read_text(encoding="utf-8"))
        except Exception:
            pass
    health = {
        "asOf": now_iso(),
        "collect": host_status if host_status is not None else (prev.get("collect") or {}),
        "fanout": fanout_status,
        "digest": digest_health,
    }
    raw = json.dumps(health, ensure_ascii=False, indent=2) + "\n"
    hp.write_text(raw, encoding="utf-8")
    if OUT_DIR.is_dir():
        (OUT_DIR / "HEALTH.json").write_text(raw, encoding="utf-8")


def fanout_mirrors(host_status: dict[str, dict] | None = None) -> dict[str, dict]:
    fanout_status: dict[str, dict] = {}
    for host in ("newmbp", "oldmbp", "macmini"):
        try:
            r = subprocess.run(
                ["rsync", "-az", "--delete", "--timeout=8", "-e", "ssh -o ConnectTimeout=4 -o BatchMode=yes",
                 f"{OUT_DIR}/", f"{host}:~/shared-chats/"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=15,
            )
            fanout_status[host] = {"ok": r.returncode == 0, "rc": r.returncode, "err": (r.stderr or "").strip()[:160]}
        except Exception as e:
            fanout_status[host] = {"ok": False, "rc": -1, "err": str(e)[:160]}

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in OUT_DIR.rglob("*"):
            if p.is_file():
                zf.write(p, p.relative_to(OUT_DIR).as_posix())
    zip_bytes = buf.getvalue()
    win_unpack = (
        "import io,os,shutil,sys,zipfile; "
        "d=os.path.expanduser('~/shared-chats'); "
        "os.makedirs(d,exist_ok=True); "
        "[shutil.rmtree(os.path.join(d,sub),ignore_errors=True) for sub in ('chats','summaries','memory')]; "
        "zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())).extractall(d)"
    )
    for host in ("winbox", "tonii", "zenbook"):
        try:
            r = subprocess.run(
                ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", host, f'python -c "{win_unpack}"'],
                input=zip_bytes,
                capture_output=True,
                timeout=20,
                check=False,
            )
            err_s = (r.stderr or b"").decode("utf-8", "replace").strip()[:160]
            fanout_status[host] = {"ok": r.returncode == 0, "rc": r.returncode, "err": err_s}
        except Exception as e:
            fanout_status[host] = {"ok": False, "rc": -1, "err": str(e)[:160]}

    write_sync_health(host_status, fanout_status)
    return fanout_status


def main() -> int:
    if "--fanout-only" in sys.argv:
        # Used by shared-chats-digest right after refreshing DIGEST.md & memory/
        if DIGEST_OUT_DIR.is_dir():
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            for name in ("DIGEST.md", "DIGEST.json"):
                src = DIGEST_OUT_DIR / name
                if src.is_file():
                    shutil.copy2(src, OUT_DIR / name)
            for subdir in ("summaries", "memory"):
                s_src = DIGEST_OUT_DIR / subdir
                if s_src.is_dir():
                    dst = OUT_DIR / subdir
                    shutil.rmtree(dst, ignore_errors=True)
                    shutil.copytree(s_src, dst)
        fanout_mirrors(None)
        return 0

    chats: dict[str, dict] = {}
    host_status: dict[str, dict] = {}

    collect_inbox(chats, host_status)
    opus_ids = (_sess_reg.get_session_chain("oldmbp-opus", max_prev=2) if _sess_reg else []) or ["00000000-0000-4000-8000-000000000059"]
    fable_ids = (_sess_reg.get_session_chain("fable", max_prev=2) if _sess_reg else []) or ["00000000-0000-4000-8000-000000000060"]
    collect_claude_pair(chats, "studio-opus", "Opus 5.5 主控（Claude）", opus_ids)
    collect_claude_pair(chats, "studio-fable", "Fable 5.2 主对话（Claude）", fable_ids)
    collect_multica_channels_and_decisions(chats)
    collect_studio_local_auto(chats, host_status)

    # Auto-discover across all peer machines (best-effort; offline laptops skip fast)
    collect_remote_host(chats, "oldmbp", is_windows=False, host_status=host_status)
    collect_remote_host(chats, "winbox", is_windows=True, host_status=host_status)
    collect_remote_host(chats, "tonii", is_windows=True, host_status=host_status)
    collect_remote_host(chats, "macmini", is_windows=False, host_status=host_status)
    collect_remote_host(chats, "zenbook", is_windows=True, host_status=host_status)

    ordered = trim_and_dedupe(chats)
    if ordered:
        render_outputs(ordered, host_status)
        fanout_mirrors(host_status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
