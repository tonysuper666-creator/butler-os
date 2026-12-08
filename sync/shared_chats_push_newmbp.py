#!/usr/bin/env python3
"""
Push ALL active human conversations on newmbp (Antigravity + Claude Code/Desktop + Codex)
to Mac Studio's Shared Brain Bus inbox (~/.cache/shared-chats-inbox/newmbp/).
v2: Keeps pinned canonical slugs (newmbp-butler, newmbp-carbon) AND auto-discovers
every other active human conversation from the last 10 days (filtering out subagents & probes).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOME = Path.home()
BRAIN_DIR = HOME / ".gemini" / "antigravity" / "brain"
CLAUDE_PROJECTS = HOME / ".claude" / "projects"
CODEX_SESSIONS = HOME / ".codex" / "sessions"

AUTO_DAYS = 10
MAX_TURNS = 80
MAX_CHARS = 6000

PINNED_AGY = {
    "00f35f9d": ("newmbp-butler", "新 MBP · Butler 主控（我 · Antigravity）"),
    "cec26941": ("newmbp-carbon", "新 MBP · Carbon 替身（Antigravity）"),
}

SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"), "[REDACTED-PRIVATE-KEY]"),
    (re.compile(r"\b(?:sk-(?:ant-|proj-)?|ghp_|gho_|ghu_|github_pat_|AIza|xox[baprs]-)[A-Za-z0-9_\-]{16,}\b"), "[REDACTED-TOKEN]"),
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{32,}\b"), "[REDACTED-BOT-TOKEN]"),
    (re.compile(r"(?i)\b(authorization\s*:\s*bearer\s+|cookie\s*:\s*|password\s*[=:]\s*|api[_-]?key\s*[=:]\s*|secret\s*[=:]\s*)([^\s\"';,]{8,})"), r"\1[REDACTED]"),
]
IPV4_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
SYS_REMINDER_RE = re.compile(r"<system-reminder>[\s\S]*?</system-reminder>\s*")
NOISE_PREFIX_RE = re.compile(
    r"^(?:<task-notification>|<command-name>|<local-command|Base directory for this skill:|This session is being continued from a previous conversation)",
    re.S,
)
BOT_PROMPT_RE = re.compile(
    r"(?:You are running as a local coding agent for a Multica workspace|Reply with exactly:\s*OK|只回一个字|只回两个字：收到|Explain only the selected course passage)",
    re.I,
)
SUBAGENT_PROMPT_RE = re.compile(
    r"^(?:You are a (?:research|browser|coding|qa)|Navigate to |Check |Inspect |Open https?://.*and report)",
    re.I,
)


def scrub_secrets(text: str) -> str:
    if not text:
        return ""
    s = text
    for pat, rep in SECRET_PATTERNS:
        s = pat.sub(rep, s)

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


def tail_lines(path: Path, max_bytes: int = 5_000_000) -> list[str]:
    size = path.stat().st_size
    start = max(0, size - max_bytes)
    with path.open("rb") as f:
        if start > 0:
            f.seek(start)
            f.readline()
        return f.read().decode("utf-8", "ignore").splitlines()


def parse_ag_transcript(conv_dir: Path) -> tuple[list[dict], str]:
    full = conv_dir / ".system_generated" / "logs" / "transcript_full.jsonl"
    compact = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
    path = full if full.exists() else compact
    if not path.exists():
        return [], ""

    mtime_iso = norm_ts(path.stat().st_mtime)
    msgs: list[dict] = []
    for line in tail_lines(path, 4_500_000):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        stype = (obj.get("type") or "").upper()
        ts = norm_ts(obj.get("created_at") or obj.get("timestamp") or obj.get("completed_at"))

        if stype == "USER_INPUT":
            text = (obj.get("content") or obj.get("user_response") or obj.get("text") or "").strip()
            if not text:
                items = obj.get("items") or []
                if isinstance(items, list):
                    text = "\n".join(it.get("text", "") for it in items if isinstance(it, dict) and it.get("text")).strip()
            m_req = re.search(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>", text)
            if m_req:
                text = m_req.group(1).strip()
            text = re.sub(r"<ADDITIONAL_METADATA>[\s\S]*?</ADDITIONAL_METADATA>", "", text).strip()
            if not text:
                continue
            msgs.append({"role": "user", "ts": ts, "text": scrub_secrets(text)[:MAX_CHARS]})
        elif stype in ("PLANNER_RESPONSE", "ASSISTANT_RESPONSE", "RESPONSE"):
            text = (obj.get("content") or obj.get("response") or obj.get("modified_response") or obj.get("text") or "").strip()
            if not text:
                continue
            text = scrub_secrets(text)[:MAX_CHARS]
            if msgs and msgs[-1]["role"] == "assistant":
                if text not in msgs[-1]["text"]:
                    msgs[-1]["text"] = (msgs[-1]["text"] + "\n\n" + text)[-MAX_CHARS:]
                    if ts:
                        msgs[-1]["ts"] = ts
                continue
            msgs.append({"role": "assistant", "ts": ts, "text": text})
    return msgs[-MAX_TURNS:], mtime_iso


def parse_claude_file(path: Path) -> tuple[list[dict], str, str]:
    msgs: list[dict] = []
    custom_title = ""
    for line in tail_lines(path, 5_000_000):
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
        if rec_type not in ("user", "assistant"):
            continue
        if obj.get("isMeta") or obj.get("isCompactSummary"):
            continue
        ts = norm_ts(obj.get("timestamp"))
        content = (obj.get("message") or {}).get("content", "")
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
            if NOISE_PREFIX_RE.match(text) or "[Request interrupted by user" in text:
                continue
        text = scrub_secrets(text)[:MAX_CHARS]
        if rec_type == "assistant" and msgs and msgs[-1]["role"] == "assistant":
            if text not in msgs[-1]["text"]:
                msgs[-1]["text"] = (msgs[-1]["text"] + "\n\n" + text)[-MAX_CHARS:]
                if ts:
                    msgs[-1]["ts"] = ts
            continue
        msgs.append({"role": rec_type, "ts": ts, "text": text})
    return msgs[-MAX_TURNS:], custom_title, norm_ts(path.stat().st_mtime)


def parse_codex_file(path: Path) -> tuple[list[dict], str]:
    msgs: list[dict] = []
    for line in tail_lines(path, 2_500_000):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        ts = norm_ts(obj.get("timestamp"))
        ptype = obj.get("type")
        payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
        if ptype == "event_msg" and payload.get("type") in ("user_message", "agent_message"):
            role = "user" if payload["type"] == "user_message" else "assistant"
            text = scrub_secrets(str(payload.get("message") or "").strip())[:MAX_CHARS]
            if text and not (msgs and msgs[-1]["role"] == role and msgs[-1]["text"] == text):
                msgs.append({"role": role, "ts": ts, "text": text})
        elif ptype == "response_item" and payload.get("type") == "message":
            role = payload.get("role")
            if role not in ("user", "assistant"):
                continue
            parts = [str(it.get("text")) for it in (payload.get("content") or []) if isinstance(it, dict) and it.get("text")]
            text = "\n".join(parts).strip()
            if not text:
                continue
            if role == "user" and ("# AGENTS.md instructions" in text or "<environment_context>" in text or NOISE_PREFIX_RE.match(text)):
                continue
            text = scrub_secrets(text)[:MAX_CHARS]
            if not (msgs and msgs[-1]["role"] == role and msgs[-1]["text"] == text):
                msgs.append({"role": role, "ts": ts, "text": text})
    return msgs[-MAX_TURNS:], norm_ts(path.stat().st_mtime)


def is_human_conversation(msgs: list[dict], pinned: bool = False) -> bool:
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
    if len(users) == 1 and SUBAGENT_PROMPT_RE.match(first_u):
        return False
    return True


def is_recent(ts_iso: str, cutoff_iso: str) -> bool:
    return bool(ts_iso) and ts_iso >= cutoff_iso


def short_label(text: str, fallback: str) -> str:
    clean = " ".join(re.sub(r"[#`*>\[\]]+", " ", text or "").split())
    return (clean[:26] + ("…" if len(clean) > 26 else "")) if clean else fallback


def main() -> int:
    now = datetime.now(timezone.utc)
    cutoff_ts = time.time() - AUTO_DAYS * 86400
    cutoff_iso = (now - timedelta(days=AUTO_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")

    payloads: dict[str, dict] = {}

    # 1. Antigravity conversations on newmbp (pinned + auto-discovered)
    if BRAIN_DIR.is_dir():
        for cdir in sorted(BRAIN_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if not cdir.is_dir() or cdir.name == "tempmediaStorage":
                continue
            prefix8 = cdir.name[:8]
            pinned = PINNED_AGY.get(prefix8)
            tr = cdir / ".system_generated" / "logs" / "transcript.jsonl"
            trf = cdir / ".system_generated" / "logs" / "transcript_full.jsonl"
            if not tr.exists() and not trf.exists():
                continue
            mtime = max(tr.stat().st_mtime if tr.exists() else 0, trf.stat().st_mtime if trf.exists() else 0)
            if not pinned and mtime < cutoff_ts:
                continue
            # Skip subagent conversations spawned inside another conversation (no user request tag / tiny)
            msgs, mtime_iso = parse_ag_transcript(cdir)
            if not is_human_conversation(msgs, pinned=bool(pinned)):
                continue
            # Extra subagent check: real user Antigravity turns contain <USER_REQUEST> in raw transcript
            if not pinned:
                raw_head = (tr if tr.exists() else trf).read_bytes()[:200_000].decode("utf-8", "ignore")
                if "<USER_REQUEST>" not in raw_head:
                    continue
            upd = msgs[-1].get("ts") or mtime_iso
            if not pinned and not is_recent(upd, cutoff_iso):
                continue
            if pinned:
                slug, title = pinned
            else:
                first_u = next((m["text"] for m in msgs if m["role"] == "user"), "")
                slug = f"newmbp-agy-{prefix8}"
                title = f"新 MBP · {short_label(first_u, prefix8)}（Antigravity）"
            payloads[slug] = {
                "slug": slug,
                "title": title,
                "family": "antigravity",
                "host": "newmbp",
                "conv_id": cdir.name,
                "pinned": bool(pinned),
                "updated_at": upd,
                "source_mtime": mtime_iso,
                "messages": msgs,
            }

    # 2. Claude Code / Claude Desktop Code-tab conversations on newmbp
    if CLAUDE_PROJECTS.is_dir():
        for p in sorted(CLAUDE_PROJECTS.glob("*/*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)[:30]:
            sp = str(p)
            if any(x in sp for x in ("subagents", "ai-channel-check", "multica", "workdir")):
                continue
            if p.stat().st_mtime < cutoff_ts:
                continue
            msgs, ctitle, mtime_iso = parse_claude_file(p)
            if not is_human_conversation(msgs):
                continue
            upd = msgs[-1].get("ts") or mtime_iso
            if not is_recent(upd, cutoff_iso):
                continue
            first_u = next((m["text"] for m in msgs if m["role"] == "user"), "")
            slug = f"newmbp-claude-{p.stem[:8]}"
            title = f"新 MBP · {short_label(ctitle or first_u, p.stem[:8])}（Claude）"
            payloads[slug] = {
                "slug": slug,
                "title": title,
                "family": "claude",
                "host": "newmbp",
                "conv_id": p.stem,
                "pinned": False,
                "updated_at": upd,
                "source_mtime": mtime_iso,
                "messages": msgs,
            }

    # 3. Codex conversations on newmbp
    if CODEX_SESSIONS.is_dir():
        for p in sorted(CODEX_SESSIONS.rglob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
            if p.stat().st_mtime < cutoff_ts:
                continue
            msgs, mtime_iso = parse_codex_file(p)
            if not is_human_conversation(msgs):
                continue
            upd = msgs[-1].get("ts") or mtime_iso
            if not is_recent(upd, cutoff_iso):
                continue
            first_u = next((m["text"] for m in msgs if m["role"] == "user"), "")
            sid = p.stem[-8:]
            slug = f"newmbp-codex-{sid}"
            title = f"新 MBP · {short_label(first_u, sid)}（Codex）"
            payloads[slug] = {
                "slug": slug,
                "title": title,
                "family": "codex",
                "host": "newmbp",
                "conv_id": p.stem,
                "pinned": False,
                "updated_at": upd,
                "source_mtime": mtime_iso,
                "messages": msgs,
            }

    if not payloads:
        return 0

    with tempfile.TemporaryDirectory() as td:
        for slug, data in payloads.items():
            (Path(td) / f"{slug}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        subprocess.run(
            ["ssh", "-o", "ConnectTimeout=5", "studio", "mkdir -p ~/.cache/shared-chats-inbox/newmbp"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        r = subprocess.run(
            ["rsync", "-az", "--delete", "--timeout=10", f"{td}/", "studio:~/.cache/shared-chats-inbox/newmbp/"],
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            print(f"rsync failed: {r.stderr.strip()}", file=sys.stderr)
            return r.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
