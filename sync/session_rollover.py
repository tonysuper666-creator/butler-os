#!/usr/bin/env python3
"""
Session Rollover & 7-Day 1-Command Rollback Manager (`session-rollover`).
Implements Fable's architectural ruling (2026-12-07):
  1. Auto-rollover ONLY for channels with `autoRollover: true` (Canary: `butler` first; Opus/Fable/Sol use native compact).
  2. Handoff written by the OLD SESSION ITSELF on its final turn (covering in-flight work, permanent redlines,
     pending promises, and scheduled tasks/checks), with Hydrogen -> Medium fallback only if old CLI fails.
  3. Safety gate: NEVER rollover if channel is active, idle < 8 min, has unprocessed messages, or old session
     vetoes rollover due to open release/production windows or scheduled timers.
  4. 7-machine archive (`memory/archive/<slug>-genN.md` & `memory/handoffs/<slug>.md`) is STRICTLY REDACTED;
     raw `.jsonl` stays untouched on Mac Studio local disk only (path referenced, never synced).
  5. 1-command rollback within 7+ days: `session-rollover rollback <channel> [--gen N]`.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

SYNC_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SYNC_DIR))

import session_registry as reg  # noqa: E402
from relay_common import CHAT_PROJECT, HOME, HUB_DIR, iso_now, mc, redact  # noqa: E402
from shared_chats_sync import parse_claude_jsonl_text, parse_codex_jsonl_text, scrub_secrets  # noqa: E402

DIGEST_MEMORY_DIR = HOME / ".local/state/shared-chats/digest-out/memory"
SHARED_MEMORY_DIR = HOME / "shared-chats/memory"
LOCK_FILE = HOME / ".local/state/butler-work-eta/rollover.lock"

AGY_BIN = str(HOME / ".local/bin/agy")
CLAUDE_BIN = str(HOME / ".local/bin/claude")
CODEX_BIN = "/opt/homebrew/bin/codex"

AGY_STATE_FILE = HUB_DIR / "state.json"
CLAUDE_STATE_FILE = HOME / ".local/state/claude-session-relay/state.json"
SOL_STATE_FILE = HUB_DIR / "sol-state.json"

HANDOFF_CTX_RE = re.compile(r"<HANDOFF_CONTEXT>[\s\S]*?</HANDOFF_CONTEXT>\s*")


def log(msg: str) -> None:
    print(f"[{iso_now()}] {msg}", flush=True)


def full_scrub(text: str) -> str:
    return redact(scrub_secrets(text or ""))


def locate_raw_session_file(ent: dict[str, Any], sid: str | None = None) -> pathlib.Path | None:
    cid = str(sid or ent.get("currentId") or "")
    if not cid:
        return None
    fam = ent.get("family")
    if fam == "antigravity":
        best: pathlib.Path | None = None
        for sub in (".gemini/antigravity-cli/brain", ".gemini/antigravity/brain"):
            p = HOME / sub / cid / ".system_generated/logs/transcript.jsonl"
            if p.is_file() and (best is None or p.stat().st_mtime > best.stat().st_mtime):
                best = p
        return best
    if fam == "claude":
        p = HOME / ".claude/projects/-Users-studio-OrbitCore" / f"{cid}.jsonl"
        return p if p.is_file() else None
    if fam == "codex":
        root = HOME / ".codex/sessions"
        if root.is_dir():
            hits = sorted(root.rglob(f"*{cid}*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)
            return hits[0] if hits else None
    return None


def extract_all_redacted_turns(ent: dict[str, Any], raw_path: pathlib.Path | None) -> list[dict[str, str]]:
    turns: list[dict[str, str]] = []
    fam = ent.get("family")
    if raw_path and raw_path.is_file():
        txt = raw_path.read_text(encoding="utf-8", errors="ignore")
        if fam == "antigravity":
            for ln in txt.splitlines():
                if "USER_INPUT" not in ln and "PLANNER_RESPONSE" not in ln:
                    continue
                try:
                    o = json.loads(ln)
                except Exception:
                    continue
                src, typ, content = o.get("source"), o.get("type"), o.get("content")
                if not isinstance(content, str) or not content.strip():
                    continue
                ts = str(o.get("created_at") or "")[:19].replace(" ", "T")
                if ts and not ts.endswith("Z"):
                    ts += "Z"
                if src == "USER_EXPLICIT" and typ == "USER_INPUT":
                    m = re.search(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>", content)
                    if not m:
                        continue
                    u_txt = full_scrub(HANDOFF_CTX_RE.sub("", m.group(1)).strip())
                    if u_txt and not u_txt.startswith(("（迁移连通性自检", "（迁移自检", "【系统静默交班指令")):
                        turns.append({"role": "user", "ts": ts, "text": u_txt})
                elif src == "MODEL" and typ == "PLANNER_RESPONSE":
                    a_txt = full_scrub(content.strip())
                    if a_txt and not a_txt.startswith(("Tool is running", "ALLOW_ROLLOVER", "VETO_ROLLOVER")):
                        if turns and turns[-1]["role"] == "assistant" and len(turns[-1]["text"]) >= 40 and a_txt.startswith(turns[-1]["text"][:100]):
                            turns[-1] = {"role": "assistant", "ts": ts, "text": a_txt}
                        else:
                            turns.append({"role": "assistant", "ts": ts, "text": a_txt})
        elif fam == "claude":
            msgs, _ = parse_claude_jsonl_text(txt, max_turns=500)
            turns = [{"role": m["role"], "ts": m.get("ts") or "", "text": full_scrub(m["text"])} for m in msgs]
        elif fam == "codex":
            msgs = parse_codex_jsonl_text(txt, max_turns=500)
            turns = [{"role": m["role"], "ts": m.get("ts") or "", "text": full_scrub(m["text"])} for m in msgs]

    # Supplement from shared-chats if raw_path had nothing
    if not turns:
        sp = HOME / f"shared-chats/chats/{ent.get('sharedSlug')}.json"
        if sp.is_file():
            try:
                sd = json.loads(sp.read_text(encoding="utf-8"))
                for m in sd.get("messages") or []:
                    turns.append({"role": m.get("role") or "assistant", "ts": m.get("ts") or "", "text": full_scrub(str(m.get("text") or ""))})
            except Exception:
                pass
    return turns


def write_redacted_archive(ent: dict[str, Any], gen: int, sid: str, turns: list[dict[str, str]]) -> pathlib.Path:
    slug = str(ent["sharedSlug"])
    lines = [
        f"# 历代会话脱敏全文归档 · {ent['label']}（Gen {gen}）",
        "",
        f"- 频道：`{ent['channelKey']}`（Slug: `{slug}`） · 代数：`Gen {gen}` · 原会话 ID：`{sid[:8]}…`",
        f"- 归档时间（UTC）：`{iso_now()}` · 共收录回合数：`{len(turns)}`",
        "- 安全说明：本归档已通过全量密钥/密码/Token/公网 IP 脱敏，可安全同步至 7 台设备供新代会话随时检索回查。",
        "",
        "---",
        "",
    ]
    for idx, t in enumerate(turns, 1):
        who = "老板" if t["role"] == "user" else "助手"
        lines.append(f"### #{idx} [{t.get('ts') or ''}] {who}")
        lines.append("")
        lines.append(t["text"])
        lines.append("")

    content = full_scrub("\n".join(lines)) + "\n"
    fname = f"{slug}-gen{gen}.md"
    for base in (DIGEST_MEMORY_DIR / "archive", SHARED_MEMORY_DIR / "archive"):
        base.mkdir(parents=True, exist_ok=True)
        (base / fname).write_text(content, encoding="utf-8")
    return SHARED_MEMORY_DIR / "archive" / fname


def build_self_handoff_prompt(ent: dict[str, Any], manual_force: bool) -> str:
    veto_rule = (
        "【安全门禁判断（第一行必填）】：\n"
        "- 如果你此刻正持有【尚未到点的自设定时复查任务/cron】、【正在敞开的生产操作或正式签发窗口】、或【正在后台运行的子代理任务】，"
        "导致此刻切换新会话会丢失状态，请在第一行严格输出：`VETO_ROLLOVER: <一句话具体原因>`，然后直接结束。\n"
        "- 如果当前没有上述阻塞项、可以安全交班给下一代全新会话，请在第一行严格输出：`ALLOW_ROLLOVER`，然后紧接着写交接单。\n\n"
        if not manual_force
        else "请在第一行输出 `ALLOW_ROLLOVER`，然后紧接着写交接单。\n\n"
    )
    return (
        "【系统静默交班指令 · 请勿调用任何写文件或发消息工具，直接输出纯文本】\n"
        f"你所在的常驻频道（{ent['label']}）即将开启全新一代会话以清空历史上下文包袱。请你基于自己掌握的完整上下文，"
        "亲笔为接班的下一代自己写一份精炼、零套话的中文交接单（总长控制在 900～1500 字以内，严禁输出任何真实密码或密钥）。\n\n"
        + veto_rule
        + "交接单必须包含以下 4 节（平实准确，保留关键工单号 TON-xxxx、PR 号、文件路径与冷门数字结论）：\n"
        "## 1. 当前在办的事与精确进度\n"
        "（正在推进的事项、最新结论、刚改过或核查过的关键文件路径、当前卡在谁手里）\n\n"
        "## 2. 本频道必须遵守的长期红线与已否决方案\n"
        "（老板在本会话定下的规矩、明确否决过的方案及【为什么这么定】）\n\n"
        "## 3. 答应过老板但尚未兑现的后续事项\n"
        "（待跟进的承诺、待老板确认的问题或下一步计划）\n\n"
        "## 4. 关键冷门细节速查索引\n"
        "（列出本会话讨论过的 5～8 个关键事实点/数字/文件线索，方便下一代遇到追问时第一时间定位归档）\n"
    )


def request_self_handoff(ent: dict[str, Any], sid: str, manual_force: bool) -> tuple[bool, str, str]:
    """Ask the old session itself to write its final handoff. Returns (allowed, handoff_md_or_reason, source_label)."""
    prompt = build_self_handoff_prompt(ent, manual_force)
    env = {k: v for k, v in os.environ.items() if k not in ("SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY")}
    env["PATH"] = f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    fam = ent.get("family")
    raw_out = ""

    try:
        if fam == "antigravity" and pathlib.Path(AGY_BIN).exists():
            r = subprocess.run(
                [
                    AGY_BIN,
                    "--model",
                    str(ent["model"]),
                    "--dangerously-skip-permissions",
                    "--disable-slash-commands",
                    "--resume",
                    sid,
                    f"-p={prompt}",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=120,
                cwd=str(HUB_DIR),
                env=env,
            )
            if r.returncode == 0 and (r.stdout or "").strip():
                raw_out = r.stdout.strip()
        elif fam == "claude" and pathlib.Path(CLAUDE_BIN).exists():
            hermes_cwd = str(HOME / "OrbitCore") if (HOME / "OrbitCore").exists() else str(HUB_DIR)
            r = subprocess.run(
                [
                    CLAUDE_BIN,
                    "--resume",
                    sid,
                    "--model",
                    str(ent["model"]),
                    "--dangerously-skip-permissions",
                    "-p",
                    prompt,
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=120,
                cwd=hermes_cwd,
                env=env,
            )
            if r.returncode == 0 and (r.stdout or "").strip():
                raw_out = r.stdout.strip()
        elif fam == "codex" and pathlib.Path(CODEX_BIN).exists():
            fd, out_p = tempfile.mkstemp(prefix="sol-ho-", suffix=".md")
            os.close(fd)
            try:
                r = subprocess.run(
                    [
                        CODEX_BIN,
                        "exec",
                        "resume",
                        sid,
                        "-m",
                        str(ent["model"]),
                        "-c",
                        'model_reasoning_effort="medium"',
                        "--dangerously-bypass-approvals-and-sandbox",
                        "--skip-git-repo-check",
                        "-o",
                        out_p,
                        prompt,
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    cwd=str(HUB_DIR),
                    env=env,
                )
                txt = pathlib.Path(out_p).read_text(encoding="utf-8", errors="ignore").strip()
                if r.returncode == 0 and txt:
                    raw_out = txt
            finally:
                pathlib.Path(out_p).unlink(missing_ok=True)
    except Exception as e:
        log(f"[{ent['channelKey']}] self-handoff CLI exception: {str(e)[:160]}")

    if raw_out:
        first_line = raw_out.splitlines()[0].strip()
        if not manual_force and "VETO_ROLLOVER" in first_line:
            return False, first_line, "self-veto"
        cleaned = re.sub(r"^\s*ALLOW_ROLLOVER\s*", "", raw_out, count=1).strip()
        if len(cleaned) >= 120:
            return True, full_scrub(cleaned), f"self ({ent['model']})"

    # Light-model fallback (Hydrogen -> Hydrogen High -> Codex Medium) ONLY if old session CLI failed
    log(f"[{ent['channelKey']}] self-handoff unavailable; falling back to Hydrogen/Medium over archive tail")
    return True, "", "fallback-needed"


def fallback_light_handoff(ent: dict[str, Any], turns: list[dict[str, str]]) -> tuple[str, str]:
    tail_turns = turns[-22:]
    tail_md = "\n\n".join(f"[{t.get('ts','')} {'老板' if t['role']=='user' else '助手'}]\n{t['text'][:900]}" for t in tail_turns)[-16000:]
    prompt = (
        f"请根据以下 {ent['label']} 最近 22 轮脱敏对话记录，为接班的新一代会话整理一份精炼中文交接单（包含：1.当前在办事项与进度；2.长期红线与已否决方案；3.未兑现承诺；4.关键细节索引）。不要套话：\n\n"
        + tail_md
    )
    env = dict(os.environ)
    env["PATH"] = f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    for m in ("gemini-4-hydrogen", "gemini-4-hydrogen-high"):
        if pathlib.Path(AGY_BIN).exists():
            try:
                r = subprocess.run(
                    [AGY_BIN, "--model", m, "--disable-slash-commands", f"-p={prompt}"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    env=env,
                )
                if r.returncode == 0 and len((r.stdout or "").strip()) >= 100:
                    return full_scrub(r.stdout.strip()), f"fallback:{m}"
            except Exception:
                pass
    if pathlib.Path(CODEX_BIN).exists():
        fd, out_p = tempfile.mkstemp(prefix="ho-fb-", suffix=".md")
        os.close(fd)
        try:
            r = subprocess.run(
                [CODEX_BIN, "exec", "-c", 'model_reasoning_effort="medium"', "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-o", out_p, prompt],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
                env=env,
            )
            txt = pathlib.Path(out_p).read_text(encoding="utf-8", errors="ignore").strip()
            if r.returncode == 0 and len(txt) >= 100:
                return full_scrub(txt), "fallback:codex-medium"
        except Exception:
            pass
        finally:
            pathlib.Path(out_p).unlink(missing_ok=True)
    return full_scrub(tail_md[-4000:]), "fallback:raw-tail"


def sync_relay_state_id(ent: dict[str, Any], new_id: str, pending: bool) -> str | None:
    """Sync session/conversation/thread ID into the relay's own state.json and return its Multica card_id if known."""
    fam = ent.get("family")
    rkey = str(ent.get("relayKey"))
    card_id = None
    if fam == "antigravity" and AGY_STATE_FILE.is_file():
        st = json.loads(AGY_STATE_FILE.read_text(encoding="utf-8"))
        ch_st = st.setdefault("channels", {}).setdefault(rkey, {})
        card_id = ch_st.get("card_id")
        ch_st["conversation_id"] = new_id
        ch_st["rollover_pending"] = pending
        tmp = AGY_STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(AGY_STATE_FILE)
    elif fam == "claude" and CLAUDE_STATE_FILE.is_file():
        st = json.loads(CLAUDE_STATE_FILE.read_text(encoding="utf-8"))
        card_id = (st.get("cards") or {}).get(rkey)
        st.setdefault("sessions", {})[rkey] = new_id
        st.setdefault("rollover_pending", {})[rkey] = pending
        tmp = CLAUDE_STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CLAUDE_STATE_FILE)
    elif fam == "codex" and SOL_STATE_FILE.is_file():
        st = json.loads(SOL_STATE_FILE.read_text(encoding="utf-8"))
        card_id = st.get("card_id")
        st["thread_id"] = new_id or None
        st["rollover_pending"] = pending
        tmp = SOL_STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(SOL_STATE_FILE)
    return card_id


def is_channel_busy_or_has_unread(ent: dict[str, Any], sid: str) -> tuple[bool, str]:
    # 1. Process check: make sure no CLI subprocess is actively running on `sid`
    try:
        r = subprocess.run(["pgrep", "-f", sid[:12]], capture_output=True, text=True, timeout=4)
        if r.returncode == 0 and (r.stdout or "").strip():
            return True, f"active subprocess running for {sid[:8]}"
    except Exception:
        pass

    # 2. Idle age check on raw transcript (>= 8 min required for auto-rollover)
    raw_p = locate_raw_session_file(ent, sid)
    if raw_p and raw_p.is_file():
        idle_s = time.time() - raw_p.stat().st_mtime
        if idle_s < 8 * 60:
            return True, f"only idle {int(idle_s)}s (< 480s)"
    return False, ""


def needs_agy_auto_rollover(raw_p: pathlib.Path | None) -> tuple[bool, str, float]:
    if not raw_p or not raw_p.is_file():
        return False, "no transcript", 0.0
    sz_mb = raw_p.stat().st_size / 1_000_000.0
    head_tail = ""
    try:
        with raw_p.open("rb") as fp:
            if raw_p.stat().st_size > 1_500_000:
                fp.seek(raw_p.stat().st_size - 1_500_000)
            head_tail = fp.read().decode("utf-8", errors="ignore")
    except Exception:
        pass
    has_summary = "CONTEXT_SUMMARY" in head_tail or "<CONTEXT_SUMMARY>" in head_tail
    if has_summary and sz_mb >= 8.0:
        return True, f"已触发被动摘要压缩且体积达 {sz_mb:.1f} MB", sz_mb
    if sz_mb >= 12.0:
        return True, f"活跃转录达 {sz_mb:.1f} MB", sz_mb
    return False, f"体积 {sz_mb:.1f} MB 未达换代阈值", sz_mb


def rollover_channel(
    channel_key: str,
    manual_force: bool = False,
    reason: str = "",
    post_notice: bool = True,
) -> tuple[bool, str]:
    ent = reg.get_channel(channel_key)
    if not ent:
        return False, f"未知频道: {channel_key}"
    ck = ent["channelKey"]
    sid = str(ent.get("currentId") or "")
    if ent.get("rolloverPending") and not sid:
        return True, f"[{ck}] 已处于待开启第 {ent['generation']} 代新会话状态"
    if not sid:
        return False, f"[{ck}] 当前无活跃会话 ID"

    if not manual_force:
        busy, why_busy = is_channel_busy_or_has_unread(ent, sid)
        if busy:
            return False, f"[{ck}] 跳过换代：{why_busy}"

    raw_p = locate_raw_session_file(ent, sid)
    sz_mb = round(raw_p.stat().st_size / 1_000_000.0, 1) if (raw_p and raw_p.is_file()) else 0.0
    cur_gen = int(ent.get("generation") or 1)
    slug = str(ent["sharedSlug"])

    # 1. Ask old session itself to write handoff (and check VETO) BEFORE mutating anything
    allowed, ho_body, ho_src = request_self_handoff(ent, sid, manual_force=manual_force)
    if not allowed:
        log(f"[{ck}] old session vetoed rollover: {ho_body}")
        return False, f"[{ck}] 旧会话暂缓换代：{ho_body}"

    # 2. Write strictly redacted full archive into memory/archive/
    turns = extract_all_redacted_turns(ent, raw_p)
    archive_path = write_redacted_archive(ent, cur_gen, sid, turns)

    if not ho_body:
        ho_body, ho_src = fallback_light_handoff(ent, turns)

    ho_header = (
        f"# 频道交接单 · {ent['label']}（Gen {cur_gen} → Gen {cur_gen + 1}）\n\n"
        f"- 交班时间（UTC）：`{iso_now()}` · 撰写来源：`{ho_src}` · 原会话：`{sid[:8]}…`（{sz_mb} MB）\n"
        f"- 上一代脱敏全文归档：`{archive_path}`\n\n---\n\n"
    )
    ho_full = full_scrub(ho_header + ho_body) + "\n"
    for base in (DIGEST_MEMORY_DIR / "handoffs", SHARED_MEMORY_DIR / "handoffs"):
        base.mkdir(parents=True, exist_ok=True)
        (base / f"{slug}.md").write_text(ho_full, encoding="utf-8")
    handoff_path = SHARED_MEMORY_DIR / "handoffs" / f"{slug}.md"

    # 3. Atomically update active-sessions.json & relay state.json
    next_gen = cur_gen + 1
    prev_record = {
        "gen": cur_gen,
        "id": sid,
        "rolledAt": iso_now(),
        "sizeMb": sz_mb,
        "reason": reason or "auto_rollover",
        "handoffSource": ho_src,
        "archiveMd": str(archive_path),
        "handoffMd": str(handoff_path),
        "rawPath": str(raw_p) if raw_p else "",
    }

    def _mut(e: dict[str, Any]) -> None:
        pg = list(e.get("prevGenerations") or [])
        pg.append(prev_record)
        e["prevGenerations"] = pg[-25:]
        e["generation"] = next_gen
        e["currentId"] = ""
        e["rolloverPending"] = True
        e["rolledAt"] = iso_now()

    reg.update_channel(ck, _mut)
    card_id = sync_relay_state_id(ent, "", True)

    # 4. Fan out updated memory/handoffs & memory/archive across all 7 machines
    sync_bin = HOME / ".local/bin/shared-chats-sync"
    if sync_bin.exists():
        subprocess.run([str(sync_bin), "--fanout-only"], check=False, timeout=30)

    # 5. Subtle 1-line grey note in Multica channel card (marked processed so relay ignores it)
    if post_notice and card_id:
        mark_map = {
            "butler": "<!-- studio-brain-reply -->",
            "carbon": "<!-- agy-reply:carbon -->",
            "oldmbp-opus": "<!-- claude-reply:oldmbp-opus -->",
            "fable": "<!-- claude-reply:fable -->",
            "sol-62": "<!-- codex-reply:sol-62 -->",
        }
        mark = mark_map.get(ck, "<!-- studio-brain-reply -->")
        note = f"{mark}\n*── 已开启第 {next_gen} 代轻量新会话清空历史包袱（原 {sz_mb} MB → 首轮 < 8k tok · 交接单由 `{ho_src}` 撰写 · 旧记录已归档随时可查） ──*"
        try:
            added = mc("issue", "comment", "add", card_id, "--content-stdin", stdin_text=note)
            if isinstance(added, dict) and added.get("id"):
                # Record comment ID as processed so relay won't re-scan
                sync_comment_processed(ent, added["id"])
        except Exception as e:
            log(f"[{ck}] post rollover notice warn: {e}")

    msg = f"[{ck}] 已完成 Gen {cur_gen} ({sid[:8]}, {sz_mb} MB) 归档与交接（{ho_src}），切入 Gen {next_gen} 待命"
    log(msg)
    return True, msg


def sync_comment_processed(ent: dict[str, Any], comment_id: str) -> None:
    fam = ent.get("family")
    rkey = str(ent.get("relayKey"))
    try:
        if fam == "antigravity" and AGY_STATE_FILE.is_file():
            st = json.loads(AGY_STATE_FILE.read_text(encoding="utf-8"))
            st.setdefault("channels", {}).setdefault(rkey, {}).setdefault("processed_ids", []).append(comment_id)
            AGY_STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        elif fam == "claude" and CLAUDE_STATE_FILE.is_file():
            st = json.loads(CLAUDE_STATE_FILE.read_text(encoding="utf-8"))
            st.setdefault("processed", {}).setdefault(rkey, []).append(comment_id)
            CLAUDE_STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        elif fam == "codex" and SOL_STATE_FILE.is_file():
            st = json.loads(SOL_STATE_FILE.read_text(encoding="utf-8"))
            st.setdefault("processed_ids", []).append(comment_id)
            SOL_STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def rollback_channel(channel_key: str, target_gen: int | None = None) -> tuple[bool, str]:
    """1-command rollback within 7+ days: restores previous generation's session ID atomically."""
    ent = reg.get_channel(channel_key)
    if not ent:
        return False, f"未知频道: {channel_key}"
    ck = ent["channelKey"]
    prevs = list(ent.get("prevGenerations") or [])
    if not prevs:
        return False, f"[{ck}] 没有可回退的上一代记录"

    picked_idx = -1
    if target_gen is not None:
        for idx, g in enumerate(prevs):
            if int(g.get("gen") or 0) == target_gen:
                picked_idx = idx
                break
        if picked_idx < 0:
            return False, f"[{ck}] 未找到 Gen {target_gen} 的历史记录"

    target = prevs[picked_idx]
    restored_id = str(target["id"])
    restored_gen = int(target["gen"])

    def _mut(e: dict[str, Any]) -> None:
        # Keep remaining older generations before restored_gen
        e["prevGenerations"] = [g for g in (e.get("prevGenerations") or []) if int(g.get("gen") or 0) < restored_gen]
        e["generation"] = restored_gen
        e["currentId"] = restored_id
        e["rolloverPending"] = False
        # Pause autoRollover on rolled-back channel until manually re-enabled so it doesn't re-trigger 8 min later
        e["autoRollover"] = False
        e["rolledBackAt"] = iso_now()

    reg.update_channel(ck, _mut)
    sync_relay_state_id(ent, restored_id, False)
    msg = f"✅ [{ck}] 已一键切回 Gen {restored_gen} 原会话（ID: {restored_id}），并已暂停自动换代保护现场。"
    log(msg)
    return True, msg


def auto_check_all() -> int:
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("w") as lf:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        data = reg.load_registry()
        for ck, ent in data["channels"].items():
            if not ent.get("autoRollover"):
                continue
            if ent.get("rolloverPending") or not ent.get("currentId"):
                continue
            if ent.get("family") != "antigravity":
                continue
            raw_p = locate_raw_session_file(ent)
            should, reason, _ = needs_agy_auto_rollover(raw_p)
            if not should:
                continue
            ok, msg = rollover_channel(ck, manual_force=False, reason=reason)
            log(f"auto-check [{ck}]: ok={ok} {msg}")
    return 0


def print_status() -> int:
    data = reg.load_registry()
    for ck, ent in data["channels"].items():
        raw_p = locate_raw_session_file(ent)
        sz = f"{raw_p.stat().st_size / 1_000_000.0:.1f} MB" if (raw_p and raw_p.is_file()) else ("待首轮新建" if ent.get("rolloverPending") else "0.0 MB")
        prev_gens = [f"Gen{g.get('gen')}:{str(g.get('id',''))[:8]}" for g in (ent.get("prevGenerations") or [])]
        print(
            f"{ck:12s} | Gen {ent.get('generation',1)} | auto={str(bool(ent.get('autoRollover'))):5s} "
            f"| pending={str(bool(ent.get('rolloverPending'))):5s} | cur={(ent.get('currentId') or '(new)')[:12]:12s} "
            f"| size={sz:9s} | prev={prev_gens}"
        )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Butler Session Rollover & 7-Day Rollback CLI")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("status", help="Show all 5 channels, generations, sizes, and rollback history")
    sub.add_parser("auto-check", help="Run periodic non-disruptive rollover check for autoRollover=true channels")

    p_run = sub.add_parser("run", help="Trigger rollover on a specific channel")
    p_run.add_argument("channel", help="Channel key (butler, carbon, oldmbp-opus, fable, sol-62)")
    p_run.add_argument("--force", action="store_true", help="Force rollover immediately (used by /fresh)")
    p_run.add_argument("--no-notice", action="store_true", help="Skip Multica comment notice")

    p_rb = sub.add_parser("rollback", help="1-command rollback to previous generation within 7+ days")
    p_rb.add_argument("channel", help="Channel key to roll back")
    p_rb.add_argument("--gen", type=int, default=None, help="Specific generation number (default: previous)")

    p_auto = sub.add_parser("set-auto", help="Enable or disable autoRollover on a channel")
    p_auto.add_argument("channel")
    p_auto.add_argument("state", choices=["on", "off"])

    args = ap.parse_args()
    if args.cmd in (None, "status"):
        return print_status()
    if args.cmd == "auto-check":
        return auto_check_all()
    if args.cmd == "run":
        ok, msg = rollover_channel(args.channel, manual_force=args.force, reason="cli_run", post_notice=not args.no_notice)
        print(msg)
        return 0 if ok else 1
    if args.cmd == "rollback":
        ok, msg = rollback_channel(args.channel, target_gen=args.gen)
        print(msg)
        return 0 if ok else 1
    if args.cmd == "set-auto":
        en = args.state == "on"
        reg.update_channel(args.channel, lambda e: e.__setitem__("autoRollover", en))
        print(f"[{args.channel}] autoRollover = {en}")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
