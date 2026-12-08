#!/usr/bin/env python3
"""
Canonical Multi-Generation Session Registry for Mac Studio 5 Primary Channels.
Compatible with Python 3.9+ (used by both /usr/bin/python3 butler-sync and Python 3.15 relays).

Per Fable architectural ruling (2026-12-07):
  - Auto-rollover enabled ONLY on `butler` (`studio-brain`) first; `carbon` gated until canary passes.
  - `oldmbp-opus`, `fable`, and `sol-62` keep `autoRollover: false` (relying on native auto-compact).
  - Preserves `prevGenerations` chain so UI chat history, shared-chats bus, Arena context, and Token Ledger
    stitch across generations seamlessly and support 1-command rollback within 7+ days.
"""
from __future__ import annotations

import datetime
import fcntl
import json
import pathlib
from typing import Any

HOME = pathlib.Path.home()
HUB_DIR = HOME / "brain-hub"
REGISTRY_FILE = HUB_DIR / "active-sessions.json"
REGISTRY_LOCK = HUB_DIR / "active-sessions.lock"

KEY_ALIASES = {
    "butler": "butler",
    "studio-brain": "butler",
    "carbon": "carbon",
    "studio-carbon": "carbon",
    "oldmbp-opus": "oldmbp-opus",
    "studio-opus": "oldmbp-opus",
    "opus": "oldmbp-opus",
    "fable": "fable",
    "studio-fable": "fable",
    "sol-62": "sol-62",
    "studio-sol": "sol-62",
    "sol": "sol-62",
}


def iso_utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json_safe(p: pathlib.Path) -> dict[str, Any]:
    try:
        if p.is_file():
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    return {}


def _default_channels() -> dict[str, dict[str, Any]]:
    agy_st = _read_json_safe(HUB_DIR / "state.json").get("channels") or {}
    sol_st = _read_json_safe(HUB_DIR / "sol-state.json")
    butler_cid = str((agy_st.get("studio-brain") or {}).get("conversation_id") or "00000000-0000-4000-8000-000000000062")
    carbon_cid = str((agy_st.get("carbon") or {}).get("conversation_id") or "00000000-0000-4000-8000-000000000063")
    sol_tid = str(sol_st.get("thread_id") or "00000000-0000-4000-8000-000000000065")

    return {
        "butler": {
            "channelKey": "butler",
            "relayKey": "studio-brain",
            "sharedSlug": "studio-brain",
            "family": "antigravity",
            "label": "Butler 主脑 (Neon)",
            "defaultProject": "butler-fleet",
            "model": "gemini-4-neon-xhigh",
            "modelLabel": "Mac Studio · Gemini 4 Neon XHigh",
            "autoRollover": True,
            "rolloverPending": False,
            "generation": 1,
            "currentId": butler_cid,
            "prevGenerations": [],
        },
        "carbon": {
            "channelKey": "carbon",
            "relayKey": "carbon",
            "sharedSlug": "studio-carbon",
            "family": "antigravity",
            "label": "Carbon 主控",
            "defaultProject": "butler-fleet",
            "model": "gemini-4-carbon-high",
            "modelLabel": "Mac Studio · Gemini 4 Carbon High",
            "autoRollover": True,
            "rolloverPending": False,
            "generation": 1,
            "currentId": carbon_cid,
            "prevGenerations": [],
        },
        "oldmbp-opus": {
            "channelKey": "oldmbp-opus",
            "relayKey": "oldmbp-opus",
            "sharedSlug": "studio-opus",
            "family": "claude",
            "label": "Opus 5.5 主控",
            "defaultProject": "orbitapp",
            "model": "claude-opus-5-5",
            "modelLabel": "Mac Studio · Claude Opus 5.5",
            "autoRollover": False,
            "rolloverPending": False,
            "generation": 1,
            "currentId": "00000000-0000-4000-8000-000000000059",
            "prevGenerations": [],
        },
        "fable": {
            "channelKey": "fable",
            "relayKey": "fable",
            "sharedSlug": "studio-fable",
            "family": "claude",
            "label": "Fable 5.2 主控",
            "defaultProject": "butler-fleet",
            "model": "claude-fable-5-2",
            "modelLabel": "Mac Studio · Claude Fable 5.2",
            "autoRollover": False,
            "rolloverPending": False,
            "generation": 1,
            "currentId": "00000000-0000-4000-8000-000000000060",
            "prevGenerations": [],
        },
        "sol-62": {
            "channelKey": "sol-62",
            "relayKey": "sol-62",
            "sharedSlug": "studio-sol",
            "family": "codex",
            "label": "Sol 6.2 主控",
            "defaultProject": "orbitapp",
            "model": "gpt-6.2-sol",
            "modelLabel": "Mac Studio · GPT-6.2 Sol XHigh",
            "autoRollover": False,
            "rolloverPending": False,
            "generation": 1,
            "currentId": sol_tid,
            "prevGenerations": [],
        },
    }


def canon_key(k: str) -> str:
    return KEY_ALIASES.get(str(k or "").strip().lower(), str(k or "").strip())


def load_registry() -> dict[str, Any]:
    defaults = _default_channels()
    raw = _read_json_safe(REGISTRY_FILE)
    channels = raw.get("channels") if isinstance(raw.get("channels"), dict) else {}
    merged: dict[str, dict[str, Any]] = {}
    for ck, d_ent in defaults.items():
        cur = channels.get(ck) if isinstance(channels.get(ck), dict) else {}
        ent = dict(d_ent)
        ent.update(cur)
        if not isinstance(ent.get("prevGenerations"), list):
            ent["prevGenerations"] = []
        merged[ck] = ent
    return {
        "version": 1,
        "updatedAt": raw.get("updatedAt") or iso_utc(),
        "channels": merged,
    }


def save_registry(reg: dict[str, Any]) -> None:
    HUB_DIR.mkdir(parents=True, exist_ok=True)
    reg["updatedAt"] = iso_utc()
    tmp = REGISTRY_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(REGISTRY_FILE)


def update_channel(key: str, mutator) -> dict[str, Any]:
    HUB_DIR.mkdir(parents=True, exist_ok=True)
    ck = canon_key(key)
    with REGISTRY_LOCK.open("w") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            reg = load_registry()
            ent = reg["channels"][ck]
            mutator(ent)
            save_registry(reg)
            return dict(ent)
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def get_channel(key: str) -> dict[str, Any]:
    reg = load_registry()
    ck = canon_key(key)
    return dict(reg["channels"].get(ck) or {})


def get_session_chain(key: str, max_prev: int = 2) -> list[str]:
    """Return ordered list of session IDs [older..., current] for seamless UI/bus history stitching."""
    ent = get_channel(key)
    if not ent:
        return []
    prevs = [str(g.get("id") or "") for g in (ent.get("prevGenerations") or []) if g.get("id")]
    tail_prevs = prevs[-max_prev:] if max_prev > 0 else []
    cur = str(ent.get("currentId") or "")
    out = [x for x in tail_prevs if x]
    if cur and cur not in out:
        out.append(cur)
    return out


def get_active_or_latest_id(key: str) -> str:
    """Return currentId if non-empty, else the most recent previous generation's ID."""
    ent = get_channel(key)
    cur = str(ent.get("currentId") or "")
    if cur:
        return cur
    prevs = ent.get("prevGenerations") or []
    return str(prevs[-1].get("id") or "") if prevs else ""


def get_all_known_ids() -> set[str]:
    reg = load_registry()
    out: set[str] = set()
    for ent in reg["channels"].values():
        if ent.get("currentId"):
            out.add(str(ent["currentId"]))
        for g in ent.get("prevGenerations") or []:
            if g.get("id"):
                out.add(str(g["id"]))
    return out


def get_prefix_attribution_map() -> dict[str, tuple[str, str, str]]:
    """Map 8-char session prefix -> (label, defaultProject, sharedSlug) across all generations."""
    reg = load_registry()
    mp: dict[str, tuple[str, str, str]] = {
        "57644b91": ("Opus 5.5 主控", "orbitapp", "studio-opus"),
    }
    for ent in reg["channels"].values():
        meta = (str(ent["label"]), str(ent["defaultProject"]), str(ent["sharedSlug"]))
        for g in ent.get("prevGenerations") or []:
            gid = str(g.get("id") or "")
            if len(gid) >= 8:
                mp[gid[:8].lower()] = meta
                # Also map last 8 chars for Codex rollout-* filenames if needed
                mp[gid[-8:].lower()] = meta
        cid = str(ent.get("currentId") or "")
        if len(cid) >= 8:
            mp[cid[:8].lower()] = meta
            mp[cid[-8:].lower()] = meta
    return mp


def record_new_session_id(key: str, new_id: str) -> dict[str, Any]:
    """Called by a relay when a fresh generation produces its new session/conversation/thread ID."""
    def _mut(ent: dict[str, Any]) -> None:
        ent["currentId"] = str(new_id)
        ent["rolloverPending"] = False
        ent["startedAt"] = iso_utc()

    return update_channel(key, _mut)


def build_rollover_turn1_preamble(key: str) -> str:
    """Build <HANDOFF_CONTEXT> (~3.5k-4.5k tokens, strictly <10k tokens) for Turn 1 of a rolled-over generation."""
    ent = get_channel(key)
    if not ent:
        return ""
    slug = str(ent.get("sharedSlug") or ent.get("relayKey") or key)
    label = str(ent.get("label") or key)
    gen = int(ent.get("generation") or 2)
    prevs = ent.get("prevGenerations") or []
    last_prev = prevs[-1] if prevs else {}
    prev_gen = int(last_prev.get("gen") or max(1, gen - 1))
    archive_md = str(last_prev.get("archiveMd") or (HOME / f"shared-chats/memory/archive/{slug}-gen{prev_gen}.md"))
    raw_path = str(last_prev.get("rawPath") or "")

    cap_path = HOME / "shared-chats/memory/CAPSULE.md"
    handoff_path = pathlib.Path(str(last_prev.get("handoffMd") or (HOME / f"shared-chats/memory/handoffs/{slug}.md")))

    cap_txt = cap_path.read_text(encoding="utf-8", errors="ignore").strip()[:11000] if cap_path.is_file() else ""
    ho_txt = handoff_path.read_text(encoding="utf-8", errors="ignore").strip()[:9000] if handoff_path.is_file() else ""

    raw_line = f"\n2. 上一代本机原始会话日志（仅限 Mac Studio 本机只读核查精确行号/工具输出）：`{raw_path}`" if raw_path else ""
    return (
        "<HANDOFF_CONTEXT>\n"
        f"你是负责人在 Mac Studio 24/7 常驻的 **{label}**（当前为第 {gen} 代全新轻量会话，刚从第 {prev_gen} 代无感接班以清空历史上下文包袱）。\n"
        "以下是你的两层交接上下文（第一层：全局交接摘要，含分项目长期规则；第二层：上一代会话在交班前写下的交接说明）：\n\n"
        "=== 第一层：全局交接摘要（CAPSULE v2） ===\n"
        f"{cap_txt}\n\n"
        f"=== 第二层：本频道上一代亲笔交接单（{slug} · Gen {prev_gen}） ===\n"
        f"{ho_txt or '（交接单见归档文件）'}\n\n"
        "=== 强制历史回溯铁律（必须 100% 遵守） ===\n"
        f"1. 上一代完整脱敏对话归档：`{archive_md}`{raw_line}\n"
        f"3. 跨代近 80 轮滚动记录：`~/shared-chats/chats/{slug}.md` · 各项目活文档：`~/shared-chats/memory/projects/*.md` · 全量拍板账本：`~/shared-chats/memory/DECISIONS.md`\n"
        f"【硬规则】：只要负责人问及上一代或更早对话中的任何具体细节、冷门数字、代码行号、被否决方案或原因，而上方交接单未完整列出时，"
        f"你必须立即调用文件读取/检索工具直接查阅 `{archive_md}`（必要时查原始日志）核实后作答！严禁凭猜测回答，严禁反问负责人让你复述，回复中也不要提及 `<HANDOFF_CONTEXT>` 标签。\n"
        "</HANDOFF_CONTEXT>\n\n"
    )


def ensure_initialized() -> dict[str, Any]:
    HUB_DIR.mkdir(parents=True, exist_ok=True)
    with REGISTRY_LOCK.open("w") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            reg = load_registry()
            if not REGISTRY_FILE.is_file():
                save_registry(reg)
            return reg
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


if __name__ == "__main__":
    r = ensure_initialized()
    print(json.dumps(r, ensure_ascii=False, indent=2))
