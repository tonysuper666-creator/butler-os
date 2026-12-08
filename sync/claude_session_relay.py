#!/usr/bin/env python3
from __future__ import annotations
"""Butler -> original Claude Desktop Remote session. Desktop is the sole writer.
The supported --cloud route submits input; the local native journal supplies replies.
No headless resume, session rollover, permission override or desktop key injection.
"""
import contextlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time

HOME = pathlib.Path.home()
sys.path.insert(0, str(HOME / "brain-hub"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from relay_common import download_attachments, fetch_signals, log, mc, iso_now
import butler_sync
from butler_sync import native_claude_worker, parse_native_claude_tail, post_ingest

STATE_DIR = HOME / ".local/state/claude-session-relay"
STATE_DIR.mkdir(parents=True, exist_ok=True)
STATE_FILE = STATE_DIR / "state.json"
STATE_LOCK = threading.Lock()
CLAUDE_BIN = str(HOME / ".local/bin/claude")
ORBITCORE_CWD = str(HOME / "OrbitCore")
STUDIO_PROJ_DIR = HOME / ".claude/projects/-Users-studio-OrbitCore"
DESKTOP_RECORDS = HOME / "Library/Application Support/Claude/claude-code-sessions"
CHANNELS = [
    {
        "key": "oldmbp-opus",
        "title": "会话通道 · Opus 主控（Mac Studio）",
        "model": "claude-opus-5-5",
        "model_label": "Mac Studio · Claude Opus 5.5",
        "session_id": "00000000-0000-4000-8000-000000000059",
        "cwd": ORBITCORE_CWD,
    },
    {
        "key": "fable",
        "title": "会话通道 · Fable（Mac Studio）",
        "model": "claude-fable-5-2",
        "model_label": "Mac Studio · Claude Fable 5.2",
        "session_id": "00000000-0000-4000-8000-000000000060",
        "cwd": ORBITCORE_CWD,
    },
]


def load_state():
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def save_state(st):
    with STATE_LOCK:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(STATE_FILE)


def remember_submitted(*texts):
    """Record digests of the owner's words before submitting them (see butler_sync)."""
    with STATE_LOCK:
        items = butler_sync.load_relay_submitted()
        for text in texts:
            h = butler_sync.relay_digest(text)
            if str(text).strip() and h not in items:
                items.append(h)
        target = butler_sync.RELAY_SUBMITTED_FILE
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(items[-500:]), encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(target)


def rebuild_owner_index(st):
    """Restore the owner correlation ledger without ever re-submitting a turn."""
    for ch in CHANNELS:
        key = ch["key"]
        try:
            comments = mc("issue", "comment", "list", st["cards"][key]) or []
            fence = tuple(st["native_cursor"][key])
            remember_submitted(*[str(c.get("content") or "") for c in comments
                                 if isinstance(c, dict) and c.get("author_type") == "member"
                                 and cursor(c) <= fence
                                 and not str(c.get("content") or "").lstrip().startswith("<!--")])
        except Exception:
            log(f"[{key}] owner history not indexed")


def native_worker(ch):
    return native_claude_worker(HOME, ch["session_id"], ch["cwd"])


def remote_id(ch):
    if not native_worker(ch):
        raise RuntimeError("原生 Remote 会话尚未连接")
    found = []
    for p in DESKTOP_RECORDS.glob("*/*/*.json"):
        try:
            d = json.loads(p.read_text())
            if (isinstance(d, dict) and d.get("cliSessionId") == ch["session_id"] and not d.get("isArchived")
                    and d.get("cwd") == ch["cwd"]):
                ccr = (d.get("remoteControlSpawn") or {}).get("ccrSessionId", "")
                if re.fullmatch(r"cse_[A-Za-z0-9_-]+", ccr):
                    found.append(ccr)
        except (OSError, ValueError, TypeError):
            continue
    if len(found) != 1:
        raise RuntimeError("原 Remote 会话身份未能唯一核实")
    return found[0]


def send_native(ch, prompt):
    ccr = remote_id(ch)
    remember_submitted(prompt)
    result = subprocess.run([CLAUDE_BIN, "-p", "--cloud", ccr],
                            input=prompt, text=True, cwd=ch["cwd"],
                            capture_output=True, timeout=60)
    if result.returncode != 0:
        raise RuntimeError("原生 Remote 提交未确认")
    # Exit zero only acknowledges submission; never synthesize a Claude reply.


def cursor(c):
    return (str(c.get("created_at") or ""), str(c.get("id") or ""))


def poll_channel(st, ch, cid):
    key = ch["key"]
    comments = mc("issue", "comment", "list", cid) or []
    if not isinstance(comments, list):
        return
    previous = tuple(st["native_cursor"][key])
    for c in sorted(comments, key=cursor):
        pos = cursor(c)
        if not all(pos) or pos <= previous:
            continue
        # Persist before submission so an uncertain network outcome cannot
        # replay a real user's instruction into the original session.
        st["native_cursor"][key] = list(pos)
        save_state(st)
        if c.get("author_type") != "member":
            continue
        combined = str(c.get("content") or "").strip()
        if combined.startswith("<!--") or not combined and not c.get("attachments"):
            continue
        try:
            if re.match(r"^/fresh(?:\s|$)", combined, re.I):
                raise RuntimeError("原生 Claude 使用自动压缩，不执行 Butler 换代")
            attachments = download_attachments([c])
            if attachments:
                combined += "\n\n[负责人附带的本地附件路径]\n" + "\n".join(
                    f"- {a['path']}（原名：{a['name']}）" for a in attachments
                )
            send_native(ch, combined)
            log(f"[{key}] native Remote submission acknowledged")
        except Exception:
            # Never log raw CLI output (may contain credentials or prompts).
            log(f"[{key}] native Remote submission not confirmed")
            try:
                reason = ""
                try:
                    auth = subprocess.run([CLAUDE_BIN, "auth", "status"], capture_output=True, text=True, timeout=8)
                    if json.loads(auth.stdout).get("loggedIn") is False:
                        reason = "Studio 的 Claude 命令行尚未登录；"
                except Exception:
                    pass
                mc("issue", "comment", "add", cid, "--content-stdin",
                   stdin_text=f"<!-- claude-delivery:{key} -->\n"
                   + reason + "Butler 未确认本条消息已送达原生 Claude；不会自动重发。"
                   "请先核对原会话，避免重复执行。")
            except Exception:
                log(f"[{key}] delivery notice failed")


def publish_native(ch):
    p = STUDIO_PROJ_DIR / (ch["session_id"] + ".jsonl")
    if not p.is_file():
        return
    tr = parse_native_claude_tail(p, ch["title"], peer_as_me=butler_sync.relay_owner_words)
    if not tr:
        return
    worker = native_worker(ch)
    busy = bool(worker and worker.get("status") == "busy")
    tr.update(status="online" if worker else "offline",
              model=ch["model_label"], thinking=busy,
              progress="原生 Claude 正在执行 · 回复从原会话同步" if busy else "",
              startedAt=None)
    with contextlib.redirect_stdout(io.StringIO()):
        post_ingest({"transcripts": {ch["key"]: tr}})


def main():
    st = load_state()
    # Initialize only while old panel is read-only. This fences historical
    # comments so migration never replays a preceding command.
    for ch in CHANNELS:
        key = ch["key"]
        cid = st["cards"][key]
        if key not in st.setdefault("native_cursor", {}):
            comments = mc("issue", "comment", "list", cid) or []
            if not isinstance(comments, list):
                raise RuntimeError("无法读取原通道，拒绝启动")
            st["native_cursor"][key] = list(max((cursor(c) for c in comments), default=("", "")))
    save_state(st)
    # A deleted index must not turn old owner messages into system notices.
    rebuild_owner_index(st)
    watched = (pathlib.Path(__file__).resolve(), pathlib.Path(butler_sync.__file__).resolve(),
               pathlib.Path(__file__).resolve().with_name("relay_common.py"))
    boot_versions = tuple(p.stat().st_mtime_ns for p in watched)
    last = {}
    last_poll = 0.0
    last_rebuild = time.monotonic()
    last_wakes = {}
    log("Claude native Remote relay ready; Desktop is sole writer")
    while True:
        try:
            now = time.monotonic()
            if now - last_rebuild >= 60 and not butler_sync.load_relay_submitted():
                rebuild_owner_index(st)
                last_rebuild = now
                last.clear()  # republish historical roles after repairing the index
            _, wakes = fetch_signals()
            if now - last_poll >= 4 or any(wakes.get(c["key"], 0) != last_wakes.get(c["key"], 0) for c in CHANNELS):
                last_poll = now
                last_wakes = wakes
                for ch in CHANNELS:
                    try:
                        poll_channel(st, ch, st["cards"][ch["key"]])
                    except Exception:
                        log(f"[{ch['key']}] native polling failed")
            for ch in CHANNELS:
                try:
                    p = STUDIO_PROJ_DIR / (ch["session_id"] + ".jsonl")
                    w = native_worker(ch)
                    sig = ((p.stat().st_size, p.stat().st_mtime_ns) if p.is_file() else None,
                           w.get("status") if w else None)
                    if last.get(ch["key"], (None, 0))[0] != sig or now - last.get(ch["key"], (None, 0))[1] >= 55:
                        publish_native(ch)
                        last[ch["key"]] = (sig, now)
                except Exception:
                    log(f"[{ch['key']}] native sync failed")
        except Exception:
            log("native relay poll failed")
        # The relay processes submissions synchronously; this checkpoint is
        # after them, and restarting it never interrupts Desktop itself.
        if tuple(p.stat().st_mtime_ns for p in watched) != boot_versions:
            log("Native relay code updated; reload after completed polling cycle")
            return
        time.sleep(1)


if __name__ == "__main__":
    main()
