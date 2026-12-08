#!/usr/bin/env python3
from __future__ import annotations
"""Mac Studio 24/7 Sol 6.2 XHigh 常驻守护进程（codex-sol-relay · Butler v4 真流式版）。
直连官方 Codex CLI（gpt-6.2-sol + model_reasoning_effort="xhigh"），
支持 StreamReporter 实时逐字/段落流式吐字、命令/文件改动步骤轨迹、推理摘要、0.6s 极速唤醒与原生停止按钮。
"""
import json
import os
import pathlib
import queue
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path.home() / "brain-hub"))
from relay_common import (
    CHAT_PROJECT,
    CONTEXT_FILE,
    DIGEST_FILE,
    HOME,
    HUB_DIR,
    StreamReporter,
    check_turn_signal,
    download_attachments,
    fetch_signals,
    iso_now,
    log,
    mc,
    push_status,
    redact,
    refresh_all_chats_digest,
    terminate_proc,
)
import session_registry
import session_rollover

CODEX_BIN = "/opt/homebrew/bin/codex"
STATE_FILE = HUB_DIR / "sol-state.json"
TARGET_KEY = "sol-62"
MODEL_ID = "gpt-6.2-sol"
MODEL_LABEL = "Mac Studio · GPT-6.2 Sol XHigh"
REPLY_MARK = "<!-- codex-reply:sol-62 -->"
SCRIPT_PATH = pathlib.Path(__file__).resolve()
WATCH_PATHS = (SCRIPT_PATH, SCRIPT_PATH.parent / "relay_common.py")
BOOT_MTIME = max((p.stat().st_mtime for p in WATCH_PATHS if p.exists()), default=0.0)
ACTIVE_RUNS = 0
ACTIVE_LOCK = threading.Lock()


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"card_id": None, "thread_id": None, "processed_ids": []}


def save_state(st: dict):
    st["processed_ids"] = (st.get("processed_ids") or [])[-250:]
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def ensure_card(st: dict) -> str:
    if st.get("card_id"):
        try:
            it = mc("issue", "get", st["card_id"])
            if it and it.get("id"):
                return it["id"]
        except Exception:
            pass
    res = mc("issue", "list", "--project", CHAT_PROJECT, "--metadata", f"butler_target={TARGET_KEY}", "--limit", "20")
    issues = res.get("issues", res) if isinstance(res, dict) else (res or [])
    for it in issues:
        if it.get("status") != "cancelled":
            st["card_id"] = it["id"]
            if not st.get("processed_ids"):
                existing = mc("issue", "comment", "list", it["id"]) or []
                st["processed_ids"] = [c.get("id") for c in existing if isinstance(c, dict) and c.get("id")]
            save_state(st)
            return it["id"]
    created = mc(
        "issue", "create",
        "--title", "会话通道 · Sol 6.2（Mac Studio）",
        "--description-stdin",
        "--status", "backlog",
        "--project", CHAT_PROJECT,
        stdin_text="Butler v4 24/7 Sol 6.2 Extra High 常驻通道，直连 Mac Studio Codex CLI，共享全员对话记录与 7 机管控权限。",
    )
    cid = created["id"]
    mc("issue", "metadata", "set", cid, "--key", "butler_target", "--value", TARGET_KEY, "--type", "string")
    mc("issue", "metadata", "set", cid, "--key", "kind", "--value", "chat", "--type", "string")
    st["card_id"] = cid
    welcome = (
        f"{REPLY_MARK}\n"
        "**Sol 6.2 Extra High（`gpt-6.2-sol` · `xhigh`）** 已在 Mac Studio 24/7 就位，三家齐聚。\n\n"
        "- **共享全员记忆**：已接入 `~/shared-chats/INDEX.md`（全机 8 主控每分钟自动同步）与 `ALL_CHATS_DIGEST.md`。\n"
        "- **全量权限**：拥有本机 7 机免密 SSH、Multica CLI 与全部代码仓库读写权限。\n"
        "- **原生体验**：支持实时流式回复、工具执行轨迹、随时「停止」、一键审批卡片与截图直传。"
    )
    c = mc("issue", "comment", "add", cid, "--content-stdin", stdin_text=welcome)
    if isinstance(c, dict) and c.get("id"):
        st.setdefault("processed_ids", []).append(c["id"])
    save_state(st)
    push_status(TARGET_KEY, False, "", MODEL_LABEL)
    log("Created sol-62 card:", cid)
    return cid


def build_prompt(is_first_turn: bool, user_msg: str, attachments: list[dict]) -> tuple[str, list[str]]:
    refresh_all_chats_digest()
    img_paths = [a["path"] for a in attachments if a["is_image"]]
    non_imgs = [a for a in attachments if not a["is_image"]]
    att_note = ""
    if non_imgs:
        att_note = "\n\n[附带本地文件路径]\n" + "\n".join(f"- {a['path']}（原名：{a['name']}）" for a in non_imgs)

    if is_first_turn:
        preamble = session_registry.build_rollover_turn1_preamble(TARGET_KEY)
        if preamble:
            prompt = f"{preamble}{user_msg}{att_note}"
        else:
            ctx = CONTEXT_FILE.read_text(encoding="utf-8", errors="ignore") if CONTEXT_FILE.exists() else ""
            digest = DIGEST_FILE.read_text(encoding="utf-8", errors="ignore") if DIGEST_FILE.exists() else ""
            prompt = (
                "你是负责人在 Mac Studio 上 24/7 常驻的 **Sol 6.2 Extra High（GPT-6.2 Sol XHigh）** 核心技术搭档。\n"
                "你与 Butler（Gemini 4 Neon XHigh）、Carbon（Gemini 4 Carbon High）、Opus 主控（Claude Opus 5.5）、Fable（Claude Fable 5.2）"
                "共同服务负责人，并拥有完整的 7 机 SSH、Multica CLI 及全部代码库权限，以及 `~/shared-chats/` 全主控互阅权限。\n\n"
                f"{ctx}\n\n"
                "---\n"
                "以下是全员其余成员截至此刻的最新对话摘要（完整 8 路对话见 `~/shared-chats/INDEX.md` 与 `RECENT_TIMELINE.md`）：\n\n"
                f"{digest[:18000]}\n\n"
                "---\n"
                f"负责人在 Butler 面板「Sol 6.2」频道对你发来消息：\n{user_msg}{att_note}"
            )
    else:
        prompt = (
            f"[系统同步提示：全机 8 主控最新记录位于 ~/shared-chats/RECENT_TIMELINE.md，摘要于 {iso_now()} 刷新至 {DIGEST_FILE}。]\n\n"
            f"{user_msg}{att_note}"
        )
    return prompt, img_paths


def run_codex_stream(st: dict, user_msg: str, attachments: list[dict], reporter: StreamReporter) -> tuple[str, bool, bool]:
    reg_ent = session_registry.get_channel(TARGET_KEY)
    is_rollover = bool(reg_ent.get("rolloverPending")) or bool(st.get("rollover_pending"))
    thread_id = None if is_rollover else (reg_ent.get("currentId") or st.get("thread_id"))
    prompt, img_paths = build_prompt(not thread_id, user_msg, attachments)

    env = dict(os.environ)
    env["PATH"] = f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

    if thread_id:
        cmd = [
            CODEX_BIN, "exec", "resume", thread_id,
            "-m", MODEL_ID,
            "-c", 'model_reasoning_effort="xhigh"',
            "-c", "model_auto_compact_token_limit=200000",
            "--dangerously-bypass-approvals-and-sandbox",
            "--skip-git-repo-check",
            "--json",
        ]
    else:
        cmd = [
            CODEX_BIN, "exec",
            "-m", MODEL_ID,
            "-c", 'model_reasoning_effort="xhigh"',
            "-c", "model_auto_compact_token_limit=200000",
            "--dangerously-bypass-approvals-and-sandbox",
            "--skip-git-repo-check",
            "--add-dir", str(HOME),
            "-C", str(HUB_DIR),
            "--json",
        ]
    for ip in img_paths:
        cmd.extend(["--image", ip])
    cmd.append(prompt)

    reporter.set_status("正在深度推理（XHigh）…", force=True)
    proc = subprocess.Popen(
        cmd,
        cwd=str(HUB_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        env=env,
        start_new_session=True,
    )

    out_q: queue.Queue[str | None] = queue.Queue()
    stderr_chunks: list[str] = []

    def _read_out():
        assert proc.stdout is not None
        for line in proc.stdout:
            out_q.put(line)
        out_q.put(None)

    def _read_err():
        assert proc.stderr is not None
        for line in proc.stderr:
            stderr_chunks.append(line)

    t_out = threading.Thread(target=_read_out, daemon=True)
    t_err = threading.Thread(target=_read_err, daemon=True)
    t_out.start()
    t_err.start()

    last_agent_msg = ""
    last_event = time.time()
    aborted = False
    steered = False
    eof = False
    result_seen_at: float | None = None
    max_turn_sec = int(os.environ.get("RELAY_MAX_TURN_SEC", "21600"))
    idle_timeout_sec = int(os.environ.get("RELAY_IDLE_TIMEOUT_SEC", "1800"))
    deadline = time.time() + max_turn_sec
    last_abort_chk = 0.0

    while not eof:
        now = time.time()
        if result_seen_at is not None and (now - result_seen_at >= 5.0):
            log("turn.completed already received; codex hung on shutdown for 5s -> finishing cleanly")
            terminate_proc(proc)
            break
        if now > deadline:
            terminate_proc(proc)
            if result_seen_at is not None and last_agent_msg:
                break
            raise RuntimeError(f"单轮执行超过 {max_turn_sec // 3600} 小时上限，已自动安全停止。")
        if now - last_event > idle_timeout_sec:
            terminate_proc(proc)
            if result_seen_at is not None and last_agent_msg:
                break
            raise RuntimeError(f"超过 {idle_timeout_sec // 60} 分钟无新进展输出，已自动安全停止。")
        if reporter.steered or reporter.aborted or (now - last_abort_chk >= 1.2):
            sig = "steer" if reporter.steered else ("abort" if reporter.aborted else check_turn_signal(TARGET_KEY, reporter.turn_start_ms))
            last_abort_chk = now
            if sig == "steer":
                steered = True
                terminate_proc(proc)
                break
            if sig == "abort":
                aborted = True
                terminate_proc(proc)
                break

        try:
            line = out_q.get(timeout=0.5)
        except queue.Empty:
            if reporter.flush(force=False):
                if reporter.steered:
                    steered = True
                else:
                    aborted = True
                terminate_proc(proc)
                break
            if proc.poll() is not None and out_q.empty():
                break
            continue

        if line is None:
            eof = True
            break
        last_event = time.time()
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            ev = json.loads(s)
        except Exception:
            continue

        et = ev.get("type")
        if et == "thread.started" and ev.get("thread_id"):
            new_tid = str(ev["thread_id"])
            st["thread_id"] = new_tid
            st["rollover_pending"] = False
            save_state(st)
            session_registry.record_new_session_id(TARGET_KEY, new_tid)
        elif et == "turn.completed":
            result_seen_at = time.time()
            if isinstance(ev.get("usage"), dict):
                u = ev["usage"]
                reporter.set_usage({
                    "input": u.get("input_tokens"),
                    "output": u.get("output_tokens"),
                    "cacheRead": u.get("cached_input_tokens"),
                })
        elif et in ("item.started", "item.updated", "item.completed"):
            item = ev.get("item") or {}
            itype = str(item.get("type") or "")
            iid = str(item.get("id") or f"cx-{itype}-{len(reporter.steps)}")
            is_done = et == "item.completed"
            if itype == "reasoning":
                rtxt = str(item.get("text") or "").strip()
                if rtxt:
                    reporter.append_thinking(rtxt + "\n")
                reporter.set_status("正在深度推理（XHigh）…")
            elif itype == "command_execution":
                cmd_s = str(item.get("command") or "").strip().splitlines()[0][:90] if item.get("command") else ""
                if is_done:
                    ec = item.get("exit_code")
                    reporter.finish_step(iid, "err" if (ec is not None and int(ec) != 0) else "done", cmd_s)
                else:
                    reporter.start_step(iid, "cmd", "执行命令", cmd_s)
            elif itype == "file_change":
                changes = item.get("changes") or []
                names = ", ".join(pathlib.Path(str(c.get("path") or "")).name for c in changes[:4] if isinstance(c, dict) and c.get("path"))
                if is_done:
                    reporter.finish_step(iid, "done", names)
                else:
                    reporter.start_step(iid, "edit", "修改文件", names)
            elif itype == "web_search":
                q = str(item.get("query") or "")[:90]
                if is_done:
                    reporter.finish_step(iid, "done", q)
                else:
                    reporter.start_step(iid, "web", "联网检索", q)
            elif itype == "agent_message":
                txt = str(item.get("text") or "").strip()
                if txt:
                    last_agent_msg = txt
                    reporter.set_text(txt)

            if reporter.steered or reporter.aborted:
                if reporter.steered:
                    steered = True
                else:
                    aborted = True
                terminate_proc(proc)
                break

    t_out.join(timeout=3)
    t_err.join(timeout=3)
    try:
        rc = proc.wait(timeout=5) if proc.poll() is None else proc.returncode
    except subprocess.TimeoutExpired:
        terminate_proc(proc)
        rc = proc.poll() if proc.poll() is not None else 0

    if steered:
        return "", False, True
    if aborted:
        return "⏹️ 已按你的指令停止本次执行。", True, False
    if last_agent_msg:
        return last_agent_msg, False, False
    if rc != 0:
        err_txt = "".join(stderr_chunks).strip() or f"exit {rc}"
        raise RuntimeError(f"codex 执行失败：{err_txt[:600]}")
    return "（执行完成，但未返回文本）", False, False


def _collect_pending_codex(st: dict, card_id: str) -> list[dict]:
    comments = mc("issue", "comment", "list", card_id)
    if not isinstance(comments, list):
        return []
    seen = set(st.get("processed_ids") or [])
    pending = []
    for c in comments:
        cid = c.get("id")
        if not cid or cid in seen:
            continue
        body = str(c.get("content") or "")
        if body.startswith(REPLY_MARK):
            st.setdefault("processed_ids", []).append(cid)
            continue
        if c.get("author_type") == "member":
            pending.append(c)
        else:
            st.setdefault("processed_ids", []).append(cid)
    return pending


def poll_once(st: dict, card_id: str) -> bool:
    global ACTIVE_RUNS
    pending = _collect_pending_codex(st, card_id)
    if not pending:
        return False

    combined = "\n\n".join(str(c.get("content") or "").strip() for c in pending)
    attachments = download_attachments(pending)
    for c in pending:
        st.setdefault("processed_ids", []).append(c["id"])
    save_state(st)

    started_iso = iso_now()
    turn_start_ms = int(time.time() * 1000)
    log(f"[sol-62] received {len(pending)} msg(s) ({len(combined)} chars, {len(attachments)} att)")
    reporter = StreamReporter(TARGET_KEY, MODEL_LABEL, started_iso, turn_start_ms)
    reporter.set_status("正在同步全员记忆并深度思考…", force=True)

    with ACTIVE_LOCK:
        ACTIVE_RUNS += 1
    try:
        import re as _re
        m_fresh = _re.match(r"^/fresh(?:\s+([\s\S]*))?$", combined.strip(), _re.I)
        if m_fresh:
            reporter.set_status("正在由原会话撰写交接单并归档历史…", force=True)
            ok, r_msg = session_rollover.rollover_channel(TARGET_KEY, manual_force=True, reason="owner_/fresh", post_notice=False)
            st["thread_id"] = None
            st["rollover_pending"] = True
            save_state(st)
            rem = (m_fresh.group(1) or "").strip()
            if not rem:
                reply_txt = (
                    f"✅ {r_msg}\n\n"
                    f"- 下一条消息起将以 `{MODEL_ID}` 新会话轻装接力；\n"
                    f"- 7 天内如需切回上一代原会话，随时可执行：`session-rollover rollback sol-62`。"
                ) if ok else f"⚠️ 换代未执行：{r_msg}"
                safe = redact(reply_txt) + reporter.trace_footer()
                added = mc("issue", "comment", "add", card_id, "--content-stdin", stdin_text=f"{REPLY_MARK}\n{safe}")
                if isinstance(added, dict) and added.get("id"):
                    st.setdefault("processed_ids", []).append(added["id"])
                    save_state(st)
                return True
            combined = rem

        while True:
            reply, was_aborted, was_steered = run_codex_stream(st, combined, attachments, reporter)
            if was_steered:
                handoff_ctx = reporter.build_steer_handoff_context()
                steer_pending = _collect_pending_codex(st, card_id)
                if not steer_pending:
                    time.sleep(0.35)
                    steer_pending = _collect_pending_codex(st, card_id)
                if steer_pending:
                    steer_text = "\n\n".join(str(c.get("content") or "").strip() for c in steer_pending)
                    attachments = download_attachments(steer_pending)
                    for c in steer_pending:
                        st.setdefault("processed_ids", []).append(c["id"])
                    save_state(st)
                    ctx_block = f"\n{handoff_ctx}\n" if handoff_ctx else ""
                    combined = (
                        f"[⚡ 负责人实时引导插话（Steer）：你在上一轮执行中途收到负责人的实时纠偏/引导新指令。{ctx_block}"
                        f"请保留前序已完成的有效进展，立即按以下最新引导调整方向并执行：]\n\n{steer_text}"
                    )
                    log(f"[sol-62] steered mid-turn -> immediately resuming with {len(steer_pending)} msg(s)")
                    reporter.reset_for_steer(steer_text)
                    continue
                reply = "⚡ 已响应你的实时引导。"
            safe = redact(reply) + reporter.trace_footer()
            added = mc("issue", "comment", "add", card_id, "--content-stdin", stdin_text=f"{REPLY_MARK}\n{safe}")
            if isinstance(added, dict) and added.get("id"):
                st.setdefault("processed_ids", []).append(added["id"])
                save_state(st)
            log(f"[sol-62] replied len={len(safe)} aborted={was_aborted} steps={len(reporter.steps)}")
            break
    except Exception as e:
        err_txt = redact(f"Sol 6.2 处理时遇到错误：{e}") + reporter.trace_footer()
        added = mc("issue", "comment", "add", card_id, "--content-stdin", stdin_text=f"{REPLY_MARK}\n{err_txt}")
        if isinstance(added, dict) and added.get("id"):
            st.setdefault("processed_ids", []).append(added["id"])
            save_state(st)
        log("[sol-62] error:", e)
    finally:
        reporter.close()
        push_status(TARGET_KEY, False, "", MODEL_LABEL)
        with ACTIVE_LOCK:
            ACTIVE_RUNS = max(0, ACTIVE_RUNS - 1)
    return True


def hot_reload_watcher():
    while True:
        time.sleep(5)
        try:
            if max((p.stat().st_mtime for p in WATCH_PATHS if p.exists()), default=0.0) > BOOT_MTIME + 0.5:
                with ACTIVE_LOCK:
                    busy = ACTIVE_RUNS > 0
                if not busy:
                    log("Detected updated codex-sol-relay while idle; restarting cleanly.")
                    os._exit(0)
        except Exception:
            pass


def main():
    once = "--once" in sys.argv
    refresh_all_chats_digest()
    st = load_state()
    card_id = ensure_card(st)
    log(f"codex-sol-relay v4 started | card={card_id} | thread={st.get('thread_id') or 'new'}")
    if not once:
        threading.Thread(target=hot_reload_watcher, daemon=True).start()
    last_hb = 0.0
    last_poll = 0.0
    last_wake_seen = 0
    while True:
        try:
            now = time.time()
            _, wakes = fetch_signals()
            wake_ts = int(wakes.get(TARGET_KEY) or 0)
            if once or wake_ts > last_wake_seen or (now - last_poll >= 4.0):
                if wake_ts > last_wake_seen:
                    last_wake_seen = wake_ts
                last_poll = now
                did = poll_once(st, card_id)
                if not did and (now - last_hb > 55):
                    push_status(TARGET_KEY, False, "", MODEL_LABEL)
                    last_hb = now
        except Exception as e:
            log("[sol-62] poll err:", e)
        if once:
            break
        time.sleep(0.6)


if __name__ == "__main__":
    main()
