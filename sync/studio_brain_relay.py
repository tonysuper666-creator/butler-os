#!/usr/bin/env python3
from __future__ import annotations
"""Mac Studio 24/7 Antigravity 双通道中继守护进程（studio-brain-relay · Butler v4 真流式版）。
并发接管 Butler 上的两个 Google Gemini 4 原会话：
  - studio-brain -> 00000000-0000-4000-8000-000000000062 (Butler（我） · Gemini 4 Neon XHigh)
  - carbon       -> 00000000-0000-4000-8000-000000000063 (Carbon · Gemini 4 Carbon High)
v4 升级：
  - StreamReporter 实时逐字吐字（text_delta）+ 可折叠工具步骤时间线 + 思考摘要 + 用量统计
  - 0.6s 轻量 RAM 唤醒轮询（告别 4s 空等），自动响应停止按钮
  - 回复持久化附带精简 butler-trace 轨迹，可随时展开查看每步执行与耗时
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

AGY_BIN = str(HOME / ".local/bin/agy")
STATE_FILE = HUB_DIR / "state.json"
STATE_LOCK = threading.Lock()
ACTIVE_RUNS = 0
ACTIVE_LOCK = threading.Lock()
SCRIPT_PATH = pathlib.Path(__file__).resolve()
WATCH_PATHS = [
    SCRIPT_PATH,
    SCRIPT_PATH.parent / "arena_ops_worker.py",
    SCRIPT_PATH.parent / "relay_common.py",
]
BOOT_MTIME = max((p.stat().st_mtime for p in WATCH_PATHS if p.exists()), default=0.0)

CHANNELS = [
    {
        "key": "studio-brain",
        "title": "会话通道 · Butler（我 · Mac Studio）",
        "model": "gemini-4-neon-xhigh",
        "model_label": "Mac Studio · Gemini 4 Neon XHigh",
        "default_conv": "00000000-0000-4000-8000-000000000062",
        "mark": "<!-- studio-brain-reply -->",
        "welcome": (
            "已迁入 **Mac Studio（24/7 常驻主脑）** 并继承完整上下文与 7 机 SSH 管控权限。\n\n"
            "支持实时逐字流式回复、工具调用步骤轨迹、随时「停止」、对话内审批卡片与截图直传。"
        ),
    },
    {
        "key": "carbon",
        "title": "会话通道 · Carbon（Mac Studio）",
        "model": "gemini-4-carbon-high",
        "model_label": "Mac Studio · Gemini 4 Carbon High",
        "default_conv": "00000000-0000-4000-8000-000000000063",
        "mark": "<!-- agy-reply:carbon -->",
        "welcome": (
            "Carbon 原会话（`cec26941`）已迁入 **Mac Studio 24/7 常驻**，保留全部写稿/审计历史。\n\n"
            "支持实时逐字流式回复、步骤轨迹、传截图与一键停止。"
        ),
    },
]

STEP_META = {
    "run_command": ("cmd", "执行终端命令"),
    "command_status": ("cmd", "检查后台命令输出"),
    "send_command_input": ("cmd", "向终端发送输入"),
    "view_file": ("read", "阅读文件"),
    "read_file": ("read", "阅读文件"),
    "list_dir": ("read", "列出目录"),
    "replace_file_content": ("edit", "修改代码"),
    "multi_replace_file_content": ("edit", "批量修改代码"),
    "write_to_file": ("edit", "写入文件"),
    "edit_file": ("edit", "编辑文件"),
    "sed_file": ("edit", "编辑文件"),
    "grep_search": ("search", "检索代码"),
    "find_by_name": ("search", "查找文件"),
    "search_web": ("web", "联网检索"),
    "read_url_content": ("web", "读取网页"),
    "open_browser_url": ("web", "打开浏览器查验"),
    "invoke_subagent": ("agent", "调度子代理"),
    "run_workflow": ("agent", "运行编排工作流"),
    "update_steps": ("system", "更新执行清单"),
    "manage_task": ("cmd", "管理后台任务"),
    "write_file": ("edit", "写入文件"),
    "tool": ("tool", "执行工具调用"),
    "generic": ("tool", "执行工具调用"),
}


def load_state() -> dict:
    with STATE_LOCK:
        try:
            raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
        if "channels" not in raw:
            old_sb = {}
            for k in ("card_id", "conversation_id", "processed_ids"):
                if raw.get(k):
                    old_sb[k] = raw[k]
            raw = {"channels": {"studio-brain": old_sb} if old_sb else {}}
        for ch in CHANNELS:
            ent = raw["channels"].setdefault(ch["key"], {})
            reg_ent = session_registry.get_channel(ch["key"])
            if reg_ent.get("rolloverPending"):
                ent["conversation_id"] = ""
                ent["rollover_pending"] = True
            else:
                ent.setdefault("conversation_id", reg_ent.get("currentId") or ch["default_conv"])
            ent.setdefault("processed_ids", [])
        return raw


def save_state(st: dict):
    with STATE_LOCK:
        for ch_st in (st.get("channels") or {}).values():
            ch_st["processed_ids"] = (ch_st.get("processed_ids") or [])[-250:]
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_FILE)


def ensure_card(st: dict, ch: dict) -> str:
    key = ch["key"]
    ch_st = st["channels"][key]
    if ch_st.get("card_id"):
        try:
            it = mc("issue", "get", ch_st["card_id"])
            if it and it.get("id"):
                return it["id"]
        except Exception:
            pass
    res = mc("issue", "list", "--project", CHAT_PROJECT, "--metadata", f"butler_target={key}", "--limit", "20")
    issues = res.get("issues", res) if isinstance(res, dict) else (res or [])
    for it in issues:
        if it.get("status") != "cancelled":
            ch_st["card_id"] = it["id"]
            if not ch_st.get("processed_ids"):
                existing = mc("issue", "comment", "list", it["id"]) or []
                ch_st["processed_ids"] = [c.get("id") for c in existing if isinstance(c, dict) and c.get("id")]
            save_state(st)
            return it["id"]
    created = mc(
        "issue", "create",
        "--title", ch["title"],
        "--description-stdin",
        "--status", "backlog",
        "--project", CHAT_PROJECT,
        stdin_text=f"Butler v4 24/7 常驻通道（{ch['model_label']}），由 Mac Studio studio-brain-relay 自动接管回复。",
    )
    cid = created["id"]
    mc("issue", "metadata", "set", cid, "--key", "butler_target", "--value", key, "--type", "string")
    mc("issue", "metadata", "set", cid, "--key", "kind", "--value", "chat", "--type", "string")
    ch_st["card_id"] = cid
    c = mc("issue", "comment", "add", cid, "--content-stdin", stdin_text=f"{ch['mark']}\n{ch['welcome']}")
    if isinstance(c, dict) and c.get("id"):
        ch_st.setdefault("processed_ids", []).append(c["id"])
    save_state(st)
    push_status(key, False, "", ch["model_label"])
    log(f"Created card [{key}]:", cid)
    return cid


def _extract_agy_detail(su: dict) -> str:
    for k in ("summary", "title", "command", "path", "file_path", "query", "url", "tool_summary", "description"):
        v = su.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip().splitlines()[0][:140]
    args = su.get("args") or su.get("input")
    if isinstance(args, dict):
        for k in ("toolSummary", "CommandLine", "Path", "Query", "query", "command", "path", "Role"):
            v = args.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip().splitlines()[0][:140]
    return ""


def run_agy_stream(st: dict, ch: dict, prompt: str, attachments: list[dict], reporter: StreamReporter) -> tuple[str, bool, bool]:
    key = ch["key"]
    ch_st = st["channels"][key]
    reg_ent = session_registry.get_channel(key)
    is_rollover = bool(reg_ent.get("rolloverPending")) or bool(ch_st.get("rollover_pending"))
    conv_id = "" if is_rollover else str(reg_ent.get("currentId") or ch_st.get("conversation_id") or ch["default_conv"])

    full_prompt = prompt
    if attachments:
        att_lines = []
        for a in attachments:
            tag = "图片（请用 read_file 查看内容）" if a["is_image"] else "文件"
            att_lines.append(f"- {tag}：{a['path']}（原名：{a['name']}）")
        full_prompt = f"{full_prompt}\n\n[负责人附带的本地附件路径]\n" + "\n".join(att_lines)

    if not conv_id:
        preamble = session_registry.build_rollover_turn1_preamble(key)
        if preamble:
            full_prompt = f"{preamble}{full_prompt}"
        elif CONTEXT_FILE.exists():
            ctx = CONTEXT_FILE.read_text(encoding="utf-8", errors="ignore")
            full_prompt = f"{ctx}\n\n---\n负责人发来消息：\n{full_prompt}"

    env = dict(os.environ)
    env["PATH"] = f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    cmd = [
        AGY_BIN,
        "--model", ch["model"],
        "--dangerously-skip-permissions",
        "--output-format", "stream-json",
        "--print-timeout", "0s",
    ]
    if conv_id:
        cmd.extend(["--resume", conv_id])
    cmd.extend(["-p", full_prompt])

    reporter.set_status("正在思考分析…", force=True)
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

    final_resp = ""
    cur_text_step: str | None = None
    cur_step_buf: list[str] = []
    archived_notes: list[str] = []
    last_event = time.time()
    aborted = False
    steered = False
    eof = False
    result_seen_at: float | None = None
    max_turn_sec = int(os.environ.get("RELAY_MAX_TURN_SEC", "21600"))
    idle_timeout_sec = int(os.environ.get("RELAY_IDLE_TIMEOUT_SEC", "1800"))
    deadline = time.time() + max_turn_sec
    last_abort_chk = 0.0

    brain_root = pathlib.Path.home() / ".gemini" / "antigravity-cli" / "brain"

    def _latest_subagent_activity() -> float:
        latest = 0.0
        try:
            for p in brain_root.glob("*/.system_generated/logs/transcript.jsonl"):
                mt = p.stat().st_mtime
                if mt > latest:
                    latest = mt
        except Exception:
            pass
        return latest

    while not eof:
        now = time.time()
        if result_seen_at is not None and (now - result_seen_at >= 5.0):
            log(f"[{key}] result already received; agy hung on shutdown for 5s -> finishing cleanly")
            terminate_proc(proc)
            break
        if now > deadline:
            terminate_proc(proc)
            has_captured = bool(final_resp or "".join(cur_step_buf).strip() or archived_notes)
            if has_captured:
                log(f"[{key}] hit max turn cap after reply captured -> returning captured reply")
                break
            raise RuntimeError(f"单轮执行超过 {max_turn_sec // 3600} 小时上限，已自动安全停止。")
        if now - last_event > idle_timeout_sec:
            sub_mt = _latest_subagent_activity()
            if sub_mt > last_event and (now - sub_mt) <= idle_timeout_sec:
                last_event = sub_mt
            else:
                terminate_proc(proc)
                has_captured = bool(final_resp or "".join(cur_step_buf).strip() or archived_notes)
                if has_captured:
                    log(f"[{key}] hit idle timeout after reply captured -> returning captured reply")
                    break
                raise RuntimeError(f"超过 {idle_timeout_sec // 60} 分钟无新进展输出，已自动安全停止。")
        if reporter.steered or reporter.aborted or (now - last_abort_chk >= 1.2):
            sig = "steer" if reporter.steered else ("abort" if reporter.aborted else check_turn_signal(key, reporter.turn_start_ms))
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
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            ev = json.loads(s)
        except Exception:
            continue
        last_event = time.time()

        et = ev.get("event")
        if et == "init" and ev.get("conversation_id"):
            new_cid = str(ev["conversation_id"])
            ch_st["conversation_id"] = new_cid
            ch_st["rollover_pending"] = False
            save_state(st)
            session_registry.record_new_session_id(key, new_cid)
        elif et == "step_update":
            su = ev.get("step_update") or {}
            stype = str(su.get("step_type") or "")
            sstate = str(su.get("state") or "").upper()
            sidx = su.get("step_index")
            sid = f"agy-{sidx}" if sidx is not None else f"agy-{stype}"
            dur_s = su.get("duration_seconds")
            dur_ms = int(float(dur_s) * 1000) if isinstance(dur_s, (int, float)) else None

            if isinstance(su.get("usage"), dict):
                u = su["usage"]
                reporter.set_usage({
                    "input": u.get("input_tokens"),
                    "output": u.get("output_tokens"),
                    "cacheRead": u.get("cache_read_tokens"),
                    "thinking": u.get("thinking_tokens"),
                    "total": u.get("total_tokens"),
                })

            if su.get("thinking_delta"):
                reporter.append_thinking(str(su["thinking_delta"]))
            if su.get("text_delta"):
                td = str(su["text_delta"])
                if cur_text_step is not None and sid != cur_text_step and cur_step_buf:
                    prev_note = "".join(cur_step_buf).strip()
                    if prev_note:
                        archived_notes.append(prev_note)
                        note_id = f"note-{len(archived_notes)}"
                        reporter.start_step(note_id, "system", "阶段进展", prev_note[:160])
                        reporter.finish_step(note_id, "done", prev_note[:160], 0)
                    cur_step_buf = []
                    reporter.draft_text = ""
                cur_text_step = sid
                cur_step_buf.append(td)
                reporter.append_text(td)

            tcalls = su.get("tool_calls") if isinstance(su.get("tool_calls"), list) else []
            first_tc = tcalls[0] if tcalls and isinstance(tcalls[0], dict) else (su.get("tool_call") if isinstance(su.get("tool_call"), dict) else {})
            eff_type = str(su.get("tool_name") or su.get("name") or (first_tc or {}).get("name") or stype)

            if eff_type in STEP_META:
                kind, title = STEP_META[eff_type]
                detail = _extract_agy_detail(su) or _extract_agy_detail(first_tc or {})
                if sstate in ("DONE", "COMPLETED", "ERROR", "FAILED"):
                    reporter.finish_step(sid, "err" if sstate in ("ERROR", "FAILED") else "done", detail or None, dur_ms)
                else:
                    reporter.start_step(sid, kind, title, detail)
            elif stype == "planner_response":
                if sstate == "ACTIVE":
                    reporter.set_status("正在规划推理…")
            elif stype == "agent_response":
                if sstate == "ACTIVE":
                    reporter.set_status("正在撰写回复…")
            elif stype and stype not in ("user_input", "system_message"):
                detail = _extract_agy_detail(su)
                label = f"调用 {eff_type}" if eff_type and eff_type not in ("tool", "generic") else "执行工具调用"
                if sstate in ("DONE", "COMPLETED", "ERROR", "FAILED"):
                    reporter.finish_step(sid, "err" if sstate in ("ERROR", "FAILED") else "done", detail or None, dur_ms)
                else:
                    reporter.start_step(sid, "tool", label, detail)

            if reporter.steered or reporter.aborted:
                if reporter.steered:
                    steered = True
                else:
                    aborted = True
                terminate_proc(proc)
                break
        elif et == "result":
            res = ev.get("result") or {}
            if res.get("conversation_id"):
                new_cid = str(res["conversation_id"])
                ch_st["conversation_id"] = new_cid
                ch_st["rollover_pending"] = False
                save_state(st)
                session_registry.record_new_session_id(key, new_cid)
            if isinstance(res.get("usage"), dict):
                u = res["usage"]
                reporter.set_usage({
                    "input": u.get("input_tokens"),
                    "output": u.get("output_tokens"),
                    "cacheRead": u.get("cache_read_tokens"),
                    "thinking": u.get("thinking_tokens"),
                    "total": u.get("total_tokens"),
                })
            if res.get("response"):
                final_resp = str(res["response"]).strip()
            result_seen_at = time.time()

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
    if final_resp:
        return final_resp, False, False
    if cur_step_buf:
        joined = "".join(cur_step_buf).strip()
        if joined:
            return joined, False, False
    if archived_notes:
        return archived_notes[-1], False, False
    if rc != 0:
        err_txt = "".join(stderr_chunks).strip() or f"exit {rc}"
        raise RuntimeError(f"agy 执行失败：{err_txt[:600]}")
    return "（执行完成，但未返回文本）", False, False


def _collect_pending_agy(st: dict, card_id: str, key: str) -> list[dict]:
    ch_st = st["channels"][key]
    comments = mc("issue", "comment", "list", card_id)
    if not isinstance(comments, list):
        return []
    seen = set(ch_st.get("processed_ids") or [])
    pending = []
    for c in comments:
        cid = c.get("id")
        if not cid or cid in seen:
            continue
        body = str(c.get("content") or "")
        if body.startswith("<!-- studio-brain-reply -->") or body.startswith("<!-- agy-reply:"):
            ch_st.setdefault("processed_ids", []).append(cid)
            continue
        if c.get("author_type") == "member":
            pending.append(c)
        else:
            ch_st.setdefault("processed_ids", []).append(cid)
    return pending


def process_channel_once(st: dict, ch: dict, card_id: str) -> bool:
    global ACTIVE_RUNS
    key = ch["key"]
    ch_st = st["channels"][key]
    pending = _collect_pending_agy(st, card_id, key)
    if not pending:
        return False

    combined = "\n\n".join(str(c.get("content") or "").strip() for c in pending)
    attachments = download_attachments(pending)
    for c in pending:
        ch_st.setdefault("processed_ids", []).append(c["id"])
    save_state(st)

    started_iso = iso_now()
    turn_start_ms = int(time.time() * 1000)
    log(f"[{key}] received {len(pending)} msg(s) ({len(combined)} chars, {len(attachments)} att)")
    reporter = StreamReporter(key, ch["model_label"], started_iso, turn_start_ms)
    reporter.set_status("已接单，正在分析指令…", force=True)

    with ACTIVE_LOCK:
        ACTIVE_RUNS += 1
    try:
        import re as _re
        m_fresh = _re.match(r"^/fresh(?:\s+([\s\S]*))?$", combined.strip(), _re.I)
        if m_fresh:
            reporter.set_status("正在由原会话撰写交接单并归档历史…", force=True)
            ok, r_msg = session_rollover.rollover_channel(key, manual_force=True, reason="owner_/fresh", post_notice=False)
            ch_st["conversation_id"] = ""
            ch_st["rollover_pending"] = True
            save_state(st)
            rem = (m_fresh.group(1) or "").strip()
            if not rem:
                reply_txt = (
                    f"✅ {r_msg}\n\n"
                    f"- 下一条消息起将以轻装全新会话（首轮 < 8k tok）无缝接力；\n"
                    f"- 7 天内如需切回上一代原会话，随时可执行：`session-rollover rollback {key}`。"
                ) if ok else f"⚠️ 换代未执行：{r_msg}"
                safe = redact(reply_txt) + reporter.trace_footer()
                added = mc("issue", "comment", "add", card_id, "--content-stdin", stdin_text=f"{ch['mark']}\n{safe}")
                if isinstance(added, dict) and added.get("id"):
                    ch_st.setdefault("processed_ids", []).append(added["id"])
                    save_state(st)
                return True
            combined = rem

        while True:
            reply, was_aborted, was_steered = run_agy_stream(st, ch, combined, attachments, reporter)
            if was_steered:
                handoff_ctx = reporter.build_steer_handoff_context()
                steer_pending = _collect_pending_agy(st, card_id, key)
                if not steer_pending:
                    time.sleep(0.35)
                    steer_pending = _collect_pending_agy(st, card_id, key)
                if steer_pending:
                    steer_text = "\n\n".join(str(c.get("content") or "").strip() for c in steer_pending)
                    attachments = download_attachments(steer_pending)
                    for c in steer_pending:
                        ch_st.setdefault("processed_ids", []).append(c["id"])
                    save_state(st)
                    ctx_block = f"\n{handoff_ctx}\n" if handoff_ctx else ""
                    combined = (
                        f"[⚡ 负责人实时引导插话（Steer）：你在上一轮执行中途收到负责人的实时纠偏/引导新指令。{ctx_block}"
                        f"请保留前序已完成的有效进展，立即按以下最新引导调整方向并执行：]\n\n{steer_text}"
                    )
                    log(f"[{key}] steered mid-turn -> immediately resuming with {len(steer_pending)} new msg(s)")
                    reporter.reset_for_steer(steer_text)
                    continue
                reply = "⚡ 已响应你的实时引导。"
            safe = redact(reply) + reporter.trace_footer()
            added = mc("issue", "comment", "add", card_id, "--content-stdin", stdin_text=f"{ch['mark']}\n{safe}")
            if isinstance(added, dict) and added.get("id"):
                ch_st.setdefault("processed_ids", []).append(added["id"])
                save_state(st)
            log(f"[{key}] replied len={len(safe)} aborted={was_aborted} steps={len(reporter.steps)}")
            break
    except Exception as e:
        err_txt = redact(f"{ch['key']} 处理时遇到错误：{e}") + reporter.trace_footer()
        added = mc("issue", "comment", "add", card_id, "--content-stdin", stdin_text=f"{ch['mark']}\n{err_txt}")
        if isinstance(added, dict) and added.get("id"):
            ch_st.setdefault("processed_ids", []).append(added["id"])
            save_state(st)
        log(f"[{key}] error:", e)
    finally:
        reporter.close()
        push_status(key, False, "", ch["model_label"])
        with ACTIVE_LOCK:
            ACTIVE_RUNS = max(0, ACTIVE_RUNS - 1)
        try:
            refresh_all_chats_digest()
        except Exception:
            pass
    return True


def channel_worker(st: dict, ch: dict, card_id: str):
    key = ch["key"]
    last_hb = 0.0
    last_poll = 0.0
    last_wake_seen = 0
    while True:
        try:
            now = time.time()
            _, wakes = fetch_signals()
            wake_ts = int(wakes.get(key) or 0)
            should_poll = (wake_ts > last_wake_seen) or (now - last_poll >= 4.0)
            if should_poll:
                if wake_ts > last_wake_seen:
                    last_wake_seen = wake_ts
                last_poll = now
                did = process_channel_once(st, ch, card_id)
                if not did and (now - last_hb > 55):
                    push_status(key, False, "", ch["model_label"])
                    last_hb = now
        except Exception as e:
            log(f"[{key}] poll err:", e)
        time.sleep(0.6)


def hot_reload_watcher():
    while True:
        time.sleep(5)
        try:
            latest_mtime = max((p.stat().st_mtime for p in WATCH_PATHS if p.exists()), default=0.0)
            if latest_mtime > BOOT_MTIME + 0.5:
                with ACTIVE_LOCK:
                    busy = ACTIVE_RUNS > 0
                if not busy:
                    log("Detected updated relay/arena script while idle; exiting for launchd clean restart.")
                    os._exit(0)
        except Exception:
            pass


def main():
    st = load_state()
    threads = []
    for ch in CHANNELS:
        cid = ensure_card(st, ch)
        log(f"studio-brain-relay v4 ready [{ch['key']}] card={cid} conv={st['channels'][ch['key']].get('conversation_id')}")
        t = threading.Thread(target=channel_worker, args=(st, ch, cid), daemon=True)
        t.start()
        threads.append(t)
    w = threading.Thread(target=hot_reload_watcher, daemon=True)
    w.start()
    # arena_ops_worker now runs as an independent LaunchAgent (com.butler.butler-arena-ops)
    # so long studio-brain / carbon turns can never block arena hot-reload.
    for t in threads:
        t.join()


if __name__ == "__main__":
    main()
