#!/usr/bin/env python3
"""
Butler Permanent Multi-Dimensional Token & ROI Ledger (token_ledger.py)
-----------------------------------------------------------------------
Maintains an append/upsert permanent SQLite time-series database at:
  ~/.local/state/butler-sync/token_ledger.sqlite3

Dimensions captured per hourly bucket:
  - hour_bucket ('YYYY-MM-DDTHH', UTC) & day ('YYYY-MM-DD') -> All-time daily / weekly / monthly / hourly queries
  - session_id  (deduplicates migrated conversations across newmbp/oldmbp/studio so zero double-counting occurs)
  - vendor      ('google', 'anthropic', 'openai', 'xai', 'codebuddy', 'other')
  - model       (canonical model slug, e.g. 'gemini-4-neon-xhigh', 'claude-opus-5-5', 'gpt-6.2-sol')
  - actor       (controller / agent attribution for ROI analysis, e.g. 'Butler (Neon)', 'Opus 5.5', 'Sol 6.2')
  - project     ('orbitapp', 'butler-fleet', 'market-desk' [行情监控], 'learning-coach', 'writing-lab', 'investing', 'other')
  - machine     ('studio', 'newmbp', 'oldmbp', 'winbox', 'tonii', 'macmini', 'zenbook')

Metrics captured:
  - calls, input_tok (uncached + cache_write), cache_tok (cache_read), output_tok (text + reasoning), reasoning_tok, total_tok
"""
from __future__ import annotations

import base64
import concurrent.futures
import datetime
import glob
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import time

HOME = pathlib.Path.home()
STATE_DIR = HOME / ".local/state/butler-sync"
DB_PATH = STATE_DIR / "token_ledger.sqlite3"
SHARED_CHATS_DIR = HOME / "shared-chats"
SHARED_STATE_DIR = HOME / ".local/state/shared-chats"

VENDOR_META = {
    "google": {"name": "Google (Gemini)", "color": "#3D7DB8"},
    "anthropic": {"name": "Anthropic (Claude)", "color": "#C87B4A"},
    "openai": {"name": "OpenAI (Codex/GPT)", "color": "#2E9164"},
    "xai": {"name": "xAI (Grok)", "color": "#8B6BB8"},
    "codebuddy": {"name": "CodeBuddy / 国产", "color": "#D49B35"},
    "other": {"name": "其他模型", "color": "#7B7A75"},
}

# Approximate official API list rates (USD per 1M tokens: [input, cache_read, output])
# Used strictly as an objective benchmark ("Equivalent API Value $") for subscription ROI analysis.
MODEL_RATES_PER_1M: dict[str, tuple[float, float, float]] = {
    "claude-opus-5-5": (15.0, 1.50, 75.0),
    "claude-fable-5-2": (15.0, 1.50, 75.0),
    "claude-sonnet-5-5": (3.0, 0.30, 15.0),
    "claude-haiku-4-5": (0.8, 0.08, 4.0),
    "gemini-4-neon-xhigh": (2.5, 0.25, 15.0),
    "gemini-4-carbon-high": (2.0, 0.20, 12.0),
    "gemini-4-hydrogen-high": (0.5, 0.05, 3.0),
    "gemini-4-hydrogen-medium": (0.3, 0.03, 1.5),
    "gpt-6.2-sol": (5.0, 0.50, 20.0),
    "gpt-6.2-astra": (3.0, 0.30, 12.0),
    "gpt-6.1-terra": (2.0, 0.20, 8.0),
    "grok-4.7-build-fast": (3.0, 0.30, 15.0),
    "grok-4.7": (3.0, 0.30, 15.0),
}
DEFAULT_VENDOR_RATES: dict[str, tuple[float, float, float]] = {
    "anthropic": (3.0, 0.30, 15.0),
    "google": (1.5, 0.15, 10.0),
    "openai": (2.5, 0.25, 10.0),
    "xai": (3.0, 0.30, 15.0),
    "codebuddy": (1.0, 0.10, 4.0),
    "other": (1.5, 0.15, 6.0),
}

KNOWN_ACTORS_BY_PREFIX = {
    "00f35f9d": ("Butler 主脑 (Neon)", "butler-fleet", "studio-brain"),
    "cec26941": ("Carbon 主控", "butler-fleet", "studio-carbon"),
    "c8965948": ("Opus 5.5 主控", "orbitapp", "studio-opus"),
    "7dbbd2a8": ("Fable 5.2 主控", "butler-fleet", "studio-fable"),
    "01a247ee": ("Sol 6.2 主控", "orbitapp", "studio-sol"),
    "57644b91": ("旧 MBP · C2 主控", "orbitapp", "oldmbp-c2"),
    "1dbae270": ("WinBox · 行情监控主控", "market-desk", "winbox-main"),
    "85f0645d": ("5090 · 主控 (tonii)", "orbitapp", "tonii-main"),
    "d59d9459": ("ZenBook · 投研会话", "investing", "zenbook-agy-d59d9459"),
}
try:
    import sys as _tl_sys
    _tl_sys.path.insert(0, str(Path(__file__).resolve().parent))
    import session_registry as _tl_reg
    for _pk, _pv in _tl_reg.get_prefix_attribution_map().items():
        KNOWN_ACTORS_BY_PREFIX.setdefault(_pk, _pv)
except Exception:
    pass

HOST_LABELS = {
    "studio": "Mac Studio",
    "newmbp": "新 MBP",
    "oldmbp": "旧 MBP",
    "winbox": "WinBox",
    "tonii": "5090 台式机",
    "macmini": "美区 Mac mini",
    "zenbook": "骁龙本",
}


def canonical_vendor_model(raw_model: str, fallback_vendor: str = "other") -> tuple[str, str, str]:
    m = str(raw_model or "").strip().lower()
    if not m or m in ("unknown", "default", "<synthetic>"):
        v = fallback_vendor
        defaults = {
            "google": ("gemini-4", "Gemini 4"),
            "anthropic": ("claude-sonnet-5-5", "Claude Sonnet"),
            "openai": ("gpt-6-codex", "GPT / Codex"),
            "xai": ("grok-4.7", "Grok 4.7"),
            "codebuddy": ("codebuddy-model", "CodeBuddy"),
        }
        slug, label = defaults.get(v, ("other-model", "其他模型"))
        return v, slug, label

    # Google / Antigravity
    if any(k in m for k in ("gemini", "neon", "carbon", "hydrogen", "argon", "antigravity", "model_placeholder")):
        if "neon" in m:
            return "google", "gemini-4-neon-xhigh", "Gemini 4 Neon XHigh"
        if "carbon" in m:
            return "google", "gemini-4-carbon-high", "Gemini 4 Carbon High"
        if "argon" in m:
            return "google", "gemini-4-argon-high", "Gemini 4 Argon High"
        if "hydrogen" in m and "medium" in m:
            return "google", "gemini-4-hydrogen-medium", "Gemini 4 Hydrogen Med"
        if "hydrogen" in m:
            return "google", "gemini-4-hydrogen-high", "Gemini 4 Hydrogen High"
        if "model_placeholder" in m:
            return "google", "gemini-agy-early", "Gemini (Antigravity 早期)"
        if "flash" in m:
            return "google", "gemini-flash", "Gemini Flash"
        if "pro" in m or "2.5" in m or "3" in m:
            return "google", "gemini-pro", "Gemini Pro"
        return "google", re.sub(r"[^a-z0-9._-]+", "-", m)[:36], "Gemini 4"

    # Anthropic / Claude
    if any(k in m for k in ("claude", "opus", "sonnet", "haiku", "fable")):
        if "fable" in m or "opus-4-5" in m:
            return "anthropic", "claude-fable-5-2", "Claude Fable 5.2"
        if "opus" in m:
            return "anthropic", "claude-opus-5-5", "Claude Opus 5.5"
        if "haiku" in m:
            return "anthropic", "claude-haiku-4-5", "Claude Haiku 4.5"
        if "sonnet" in m:
            return "anthropic", "claude-sonnet-5-5", "Claude Sonnet 5.5"
        return "anthropic", re.sub(r"[^a-z0-9._-]+", "-", m)[:36], f"Claude ({m[:24]})"

    # xAI / Grok
    if "grok" in m:
        if "fast" in m or "build" in m:
            return "xai", "grok-4.7-build-fast", "Grok 4.7 Fast"
        return "xai", "grok-4.7", "Grok 4.7"

    # OpenAI / Codex
    if any(k in m for k in ("gpt", "codex", "sol", "astra", "terra", "luna", "o1", "o3", "o4")):
        if "sol" in m:
            return "openai", "gpt-6.2-sol", "GPT-6.2 Sol XHigh"
        if "astra" in m:
            return "openai", "gpt-6.2-astra", "GPT-6.2 Astra"
        if "terra" in m:
            return "openai", "gpt-6.1-terra", "GPT-6.1 Terra"
        if "luna" in m:
            return "openai", "gpt-6-luna", "GPT-6 Luna"
        if "oss" in m:
            return "openai", "gpt-oss-120b", "GPT-OSS 120B"
        return "openai", re.sub(r"[^a-z0-9._-]+", "-", m)[:36], m.upper().replace("GPT-", "GPT-")[:28]

    # CodeBuddy / Domestic
    if any(k in m for k in ("deepseek", "glm", "qwen", "kimi", "doubao", "hy", "hunyuan", "codebuddy", "minimax")):
        if "deepseek" in m:
            return "codebuddy", "deepseek-v4", "DeepSeek V4.1"
        if "glm" in m:
            return "codebuddy", "glm-5", "GLM"
        if "qwen" in m:
            return "codebuddy", "qwen-coder", "Qwen Coder"
        return "codebuddy", re.sub(r"[^a-z0-9._-]+", "-", m)[:36], f"CodeBuddy ({m[:20]})"

    return fallback_vendor, re.sub(r"[^a-z0-9._-]+", "-", m)[:36], m[:28]


def _append_clean_hint(hint: str, ln: str, limit: int = 900) -> str:
    if len(hint) >= limit or '"queue-operation"' in ln or '"operation":"enqueue"' in ln or '"operation":"dequeue"' in ln:
        return hint
    # Strip base64 / long hex blobs so image payloads never crowd out real topic text
    cleaned = re.sub(r"[A-Za-z0-9+/=_-]{72,}", " ", ln)
    if len(cleaned.strip()) < 8:
        return hint
    return (hint + " " + cleaned[:640])[:limit]


def load_custom_project_keywords() -> list[tuple[str, list[str]]]:
    """Load dynamic project registry synced from Butler Panel (user-added projects only; core projects use date-aware rules)."""
    out: list[tuple[str, list[str]]] = []
    BuiltinIds = {"learning-coach", "market-desk", "writing-lab", "investing", "butler-fleet", "orbitapp", "other"}
    reg_path = SHARED_STATE_DIR / "projects.json"
    if reg_path.exists():
        try:
            items = json.loads(reg_path.read_text(encoding="utf-8"))
            if isinstance(items, list):
                for it in items:
                    pid = str(it.get("id") or "").strip().lower()
                    if not pid or pid in BuiltinIds:
                        continue
                    kws = [str(x).lower() for x in (it.get("keywords") or []) if str(x).strip()]
                    name = str(it.get("name") or "").strip().lower()
                    if name:
                        kws.append(name)
                    if kws:
                        out.append((pid, kws))
        except Exception:
            pass
    return out


# Ground-truth repository creation gates (verified via GitHub repo creation timestamps):
#   - orbitapp (OrbitApp): created 2026-11-29 -> strictly day >= "2026-11-28"
#   - butler-panel (Butler 底座): created 2026-10-13 -> strictly day >= "2026-10-12"
orbitapp_MIN_DAY = "2026-11-28"
BUTLER_FLEET_MIN_DAY = "2026-10-12"


def classify_session_actor_project(
    session_id: str,
    file_path: str,
    host: str,
    vendor: str,
    hint_text: str = "",
    sol_thread_id: str = "",
    day: str = "",
) -> tuple[str, str]:
    sid = str(session_id or "").strip()
    s8 = sid[:8].lower()
    low = f"{file_path} {hint_text[:800]}".lower()
    can_orbitapp = (not day) or (day >= orbitapp_MIN_DAY)
    can_butler = (not day) or (day >= BUTLER_FLEET_MIN_DAY)

    if "shared-chats-digest" in low or "[shared-chats-digest]" in low or "shared-chats-bench" in low:
        return "记忆池摘要引擎", ("butler-fleet" if can_butler else "other")
    if "ai-channel-check" in low or "modeltest" in low:
        return "通道巡检探针", ("butler-fleet" if can_butler else "other")

    if sol_thread_id and (sid.endswith(sol_thread_id) or sol_thread_id in sid):
        return "Sol 6.2 主控", ("orbitapp" if can_orbitapp else "other")

    if s8 in KNOWN_ACTORS_BY_PREFIX:
        actor, default_proj, _ = KNOWN_ACTORS_BY_PREFIX[s8]
        proj = default_proj
        if s8 == "cec26941":
            if (day and day < "2026-12-05") and not any(k in low for k in ("butler-panel", "butler-v2")):
                proj = "writing-lab"
            elif any(k in low for k in ("writing-lab", "hist10473", "b231927")):
                proj = "writing-lab"
            else:
                proj = "butler-fleet"
        elif s8 in ("57644b91", "c8965948"):
            proj = "orbitapp" if can_orbitapp else "learning-coach"
        elif s8 == "7dbbd2a8":
            if any(k in low for k in ("shared-chats", "ledger", "butler", "digest")):
                proj = "butler-fleet"
            else:
                proj = "orbitapp" if can_orbitapp else "other"
        elif proj == "orbitapp" and not can_orbitapp:
            proj = "other"
        return actor, proj

    proj = "other"

    # 1. Dynamic user-created projects from Butler Panel
    for pid, kws in load_custom_project_keywords():
        if any(k in low for k in kws):
            proj = pid
            break

    # 2. Explicit early archive exclusions so e.g. MediaApp / Raze3 never leak into active projects
    if proj == "other" and any(k in low for k in ("MediaApp", "raze3", "small-rust-orbitcore", "cc-hermers")):
        proj = "other"
    elif proj == "other":
        # StudyApp (studycoach 2026-07+, coach 2026-10-29+, Multica TON-1xxx)
        if (
            any(
                k in low
                for k in (
                    "learning-coach",
                    "learning_coach",
                    "studycoach",
                    "study-coach",
                    "deeptutor",
                    "coach-spend",
                    "/coach/",
                    "\\coach\\",
                    "-coach-",
                    "documents-coach",
                    "StudyApp",
                    "学习教练",
                    "v51_backend",
                    "v51_web",
                    "v51_ios",
                )
            )
            or re.search(r"\bton-1\d{3}\b", low)
        ):
            proj = "learning-coach"
        # 行情监控 (NQ / MNQ / TTFM / Databento / TradingView / Prop Firm backtests)
        elif any(
            k in low
            for k in (
                "market-desk",
                "nq_desk",
                "ttfm",
                "tradingview",
                "databento",
                "ibkr",
                "数据分析",
                "nq量化",
                "mnq",
                "手续费加佣金",
                "午夜时段",
                "topstep",
                "prop firm",
            )
        ):
            proj = "market-desk"
        # 写作实验室 (Edinburgh coursework / essays / docx review / Obsidian KB)
        elif any(
            k in low
            for k in (
                "writing-lab",
                "writing_lab",
                "hist10473",
                "b231927",
                "ecnm10119",
                "turnitin",
                "dissertation",
                "修改指南",
                "健康经济学",
                "documents\\知识库",
                "documents/知识库",
                "week4_tutorial",
            )
        ):
            proj = "writing-lab"
        # 投研分析
        elif any(k in low for k in ("301528", "多浦乐", "投研", "投资库")):
            proj = "investing"
        # Butler 底座 (created 2026-10-13+)
        elif can_butler and any(
            k in low for k in ("butler-panel", "butler-v2", "brain-hub", "shared-chats", "shared_chats", "butler.example-org")
        ):
            proj = "butler-fleet"
        # OrbitApp (orbitapp created 2026-11-29 -> strictly gated by orbitapp_MIN_DAY!)
        elif can_orbitapp and (
            any(
                k in low
                for k in (
                    "orbitapp",
                    "softnet",
                    "ovh",
                    "atlas",
                    "routeros",
                    "sing-box",
                    "openwrt",
                    "desktop-orbitcore",
                    "desktop/orbitcore",
                    "users-studio-orbitcore",
                    "studio/orbitcore",
                )
            )
            or re.search(r"\bton-2\d{3}\b", low)
        ):
            proj = "orbitapp"

    if (
        "multica_workspaces" in low
        or "/multica/" in low
        or "\\multica\\" in low
        or "multica-ws" in low
        or "for a multica workspace" in low
    ):
        v_short = {"anthropic": "Claude", "openai": "Codex", "google": "Gemini", "xai": "Grok", "codebuddy": "CodeBuddy"}.get(vendor, "Agent")
        if proj == "other":
            if can_orbitapp and host in ("oldmbp", "studio", "tonii", "macmini"):
                proj = "orbitapp"
            elif day and "2026-10-28" <= day < orbitapp_MIN_DAY:
                proj = "learning-coach"
        return f"Multica 派单工兵 ({v_short})", proj
    if "subagent" in low or "/subagents/" in low or "agent-" in sid.lower():
        return "子代理 (Subagent)", proj

    h_lbl = HOST_LABELS.get(host, host)
    return f"{h_lbl} · 独立会话", proj


def parse_ts_to_utc_hour_day(val, fallback_ts: float) -> tuple[str, str]:
    ts = fallback_ts
    if isinstance(val, (int, float)) and val > 0:
        ts = float(val) / (1000.0 if val > 1e12 else 1.0)
    elif isinstance(val, str) and val.strip():
        s = val.strip()
        try:
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            ts = datetime.datetime.fromisoformat(s).timestamp()
        except Exception:
            ts = fallback_ts
    dt = datetime.datetime.fromtimestamp(max(0.0, ts), tz=datetime.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H"), dt.strftime("%Y-%m-%d")


def init_db() -> sqlite3.Connection:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=20)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS file_cursors (
            host       TEXT NOT NULL,
            path       TEXT NOT NULL,
            size       INTEGER NOT NULL,
            mtime      INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (host, path)
        );

        CREATE TABLE IF NOT EXISTS usage_hourly (
            hour_bucket   TEXT NOT NULL,
            day           TEXT NOT NULL,
            session_id    TEXT NOT NULL,
            model         TEXT NOT NULL,
            model_label   TEXT NOT NULL,
            vendor        TEXT NOT NULL,
            machine       TEXT NOT NULL,
            actor         TEXT NOT NULL,
            project       TEXT NOT NULL,
            calls         INTEGER NOT NULL DEFAULT 0,
            input_tok     INTEGER NOT NULL DEFAULT 0,
            cache_tok     INTEGER NOT NULL DEFAULT 0,
            output_tok    INTEGER NOT NULL DEFAULT 0,
            reasoning_tok INTEGER NOT NULL DEFAULT 0,
            total_tok     INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (hour_bucket, session_id, model)
        );

        CREATE INDEX IF NOT EXISTS idx_usage_day ON usage_hourly(day);
        CREATE INDEX IF NOT EXISTS idx_usage_vendor ON usage_hourly(vendor);
        CREATE INDEX IF NOT EXISTS idx_usage_project ON usage_hourly(project);
        """
    )
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if "reported_model" not in {row[1] for row in conn.execute("PRAGMA table_info(usage_hourly)")}:
            conn.execute("ALTER TABLE usage_hourly ADD COLUMN reported_model TEXT")
    return conn


def upsert_hourly_buckets(conn: sqlite3.Connection, buckets: dict[tuple[str, str, str], dict]) -> int:
    if not buckets:
        return 0
    rows = [
        (
            hb,
            rec["day"],
            sid,
            mod,
            rec["model_label"],
            rec["vendor"],
            rec["machine"],
            rec["actor"],
            rec["project"],
            rec["calls"],
            rec["input_tok"],
            rec["cache_tok"],
            rec["output_tok"],
            rec["reasoning_tok"],
            rec["total_tok"],
            rec.get("reported_model"),
        )
        for (hb, sid, mod), rec in buckets.items()
        if rec["total_tok"] > 0
    ]
    if not rows:
        return 0
    conn.executemany(
        """
        INSERT INTO usage_hourly (
            hour_bucket, day, session_id, model, model_label, vendor, machine, actor, project,
            calls, input_tok, cache_tok, output_tok, reasoning_tok, total_tok, reported_model
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(hour_bucket, session_id, model) DO UPDATE SET
            day           = excluded.day,
            model_label   = excluded.model_label,
            vendor        = excluded.vendor,
            machine       = CASE WHEN excluded.total_tok > usage_hourly.total_tok THEN excluded.machine ELSE usage_hourly.machine END,
            actor         = excluded.actor,
            project       = CASE WHEN usage_hourly.project = 'other' AND excluded.project != 'other' THEN excluded.project ELSE usage_hourly.project END,
            calls         = MAX(usage_hourly.calls, excluded.calls),
            input_tok     = MAX(usage_hourly.input_tok, excluded.input_tok),
            cache_tok     = MAX(usage_hourly.cache_tok, excluded.cache_tok),
            output_tok    = MAX(usage_hourly.output_tok, excluded.output_tok),
            reasoning_tok = MAX(usage_hourly.reasoning_tok, excluded.reasoning_tok),
            total_tok     = MAX(usage_hourly.total_tok, excluded.total_tok),
            reported_model = CASE WHEN usage_hourly.reported_model = excluded.reported_model THEN excluded.reported_model
                                  WHEN usage_hourly.reported_model IS NULL AND excluded.total_tok >= usage_hourly.total_tok
                                  THEN excluded.reported_model ELSE '' END
        """,
        rows,
    )
    return len(rows)


def _add_bucket(
    buckets: dict[tuple[str, str, str], dict],
    hour_bucket: str,
    day: str,
    session_id: str,
    raw_model: str,
    fallback_vendor: str,
    machine: str,
    actor: str,
    project: str,
    inp: int,
    cache: int,
    out: int,
    reas: int = 0,
):
    tot = inp + cache + out
    if tot <= 0:
        return
    vendor, m_slug, m_label = canonical_vendor_model(raw_model, fallback_vendor)
    key = (hour_bucket, session_id, m_slug)
    rec = buckets.get(key)
    if not rec:
        rec = {
            "day": day,
            "model_label": m_label,
            "reported_model": raw_model,
            "vendor": vendor,
            "machine": machine,
            "actor": actor,
            "project": project,
            "calls": 0,
            "input_tok": 0,
            "cache_tok": 0,
            "output_tok": 0,
            "reasoning_tok": 0,
            "total_tok": 0,
        }
        buckets[key] = rec
    elif rec["reported_model"] != raw_model:
        rec["reported_model"] = ""  # A mixed hour cannot establish one model and level.
    rec["calls"] += 1
    rec["input_tok"] += inp
    rec["cache_tok"] += cache
    rec["output_tok"] += out
    rec["reasoning_tok"] += reas
    rec["total_tok"] += tot


def scan_local_machine(conn: sqlite3.Connection, host: str = "studio") -> int:
    sol_thread = ""
    try:
        sol_p = HOME / "brain-hub/sol-state.json"
        if sol_p.exists():
            sol_thread = str(json.loads(sol_p.read_text(encoding="utf-8")).get("thread_id") or "")
    except Exception:
        pass

    known_cursors = {
        row[0]: (row[1], row[2])
        for row in conn.execute("SELECT path, size, mtime FROM file_cursors WHERE host = ?", (host,))
    }
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    updated_files = 0
    all_buckets: dict[tuple[str, str, str], dict] = {}
    cursor_updates: list[tuple[str, str, int, int, str]] = []

    # 1. Antigravity (Desktop + CLI)
    for root in (HOME / ".gemini/antigravity/brain", HOME / ".gemini/antigravity-cli/brain"):
        if not root.is_dir():
            continue
        for f in root.glob("*/.system_generated/logs/transcript.jsonl"):
            try:
                st = f.stat()
            except OSError:
                continue
            sp = str(f)
            if known_cursors.get(sp) == (st.st_size, int(st.st_mtime)):
                continue
            conv_id = f.parent.parent.parent.name
            hint = ""
            file_buckets: dict[tuple[str, str, str], dict] = {}
            last_model = "gemini-4"
            try:
                with f.open("r", encoding="utf-8", errors="ignore") as fp:
                    for i, ln in enumerate(fp):
                        if i < 40 and len(hint) < 760:
                            hint = _append_clean_hint(hint, ln)
                        if "tokens" not in ln and "model" not in ln:
                            continue
                        try:
                            o = json.loads(ln)
                        except Exception:
                            continue
                        if o.get("model"):
                            last_model = str(o["model"])
                        inp = int(o.get("input_tokens") or 0)
                        cache = int(o.get("cache_read_tokens") or 0)
                        out = int(o.get("output_tokens") or 0)
                        reas = int(o.get("thinking_tokens") or 0)
                        if not (inp or cache or out):
                            continue
                        hb, day = parse_ts_to_utc_hour_day(o.get("created_at") or o.get("timestamp"), st.st_mtime)
                        actor, proj = classify_session_actor_project(conv_id, sp, host, "google", hint, sol_thread, day)
                        _add_bucket(file_buckets, hb, day, conv_id, last_model, "google", host, actor, proj, inp, cache, out + reas, reas)
            except Exception:
                continue
            all_buckets.update(file_buckets)
            cursor_updates.append((host, sp, st.st_size, int(st.st_mtime), now_iso))
            updated_files += 1

    # 2. Claude Code / Desktop JSONLs
    c_root = HOME / ".claude/projects"
    if c_root.is_dir():
        for f in c_root.rglob("*.jsonl"):
            try:
                st = f.stat()
            except OSError:
                continue
            sp = str(f)
            if known_cursors.get(sp) == (st.st_size, int(st.st_mtime)):
                continue
            sid = f.stem
            hint = ""
            file_buckets = {}
            seen_req_ids: set[str] = set()
            try:
                with f.open("r", encoding="utf-8", errors="ignore") as fp:
                    for i, ln in enumerate(fp):
                        if i < 45 and len(hint) < 760:
                            hint = _append_clean_hint(hint, ln)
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
                        # Avoid double counting streaming chunks sharing the same message id if repeated
                        mid = str(msg.get("id") or o.get("uuid") or "")
                        if mid:
                            if mid in seen_req_ids:
                                continue
                            seen_req_ids.add(mid)
                        inp = int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
                        cache = int(u.get("cache_read_input_tokens") or 0)
                        out = int(u.get("output_tokens") or 0)
                        if not (inp or cache or out):
                            continue
                        hb, day = parse_ts_to_utc_hour_day(o.get("timestamp"), st.st_mtime)
                        raw_m = str(msg.get("model") or "claude-opus-5-5")
                        actor, proj = classify_session_actor_project(sid, sp, host, "anthropic", hint, sol_thread, day)
                        _add_bucket(file_buckets, hb, day, sid, raw_m, "anthropic", host, actor, proj, inp, cache, out, 0)
            except Exception:
                continue
            all_buckets.update(file_buckets)
            cursor_updates.append((host, sp, st.st_size, int(st.st_mtime), now_iso))
            updated_files += 1

    # 3. OpenAI Codex Sessions (uncompressed .jsonl + state_*.sqlite fallback for zstd-archived historical threads)
    x_root = HOME / ".codex/sessions"
    if x_root.is_dir():
        for f in x_root.rglob("*.jsonl"):
            try:
                st = f.stat()
            except OSError:
                continue
            sp = str(f)
            if known_cursors.get(sp) == (st.st_size, int(st.st_mtime)):
                continue
            sid = f.stem[-36:] if len(f.stem) >= 36 else f.stem
            cur_model = "gpt-6.2-sol"
            context_models = set()
            cwd_hint = ""
            file_buckets = {}
            had_per_call = False
            last_tot = None
            last_ts = None
            try:
                with f.open("r", encoding="utf-8", errors="ignore") as fp:
                    for ln in fp:
                        if "turn_context" not in ln and "token_usage_record" not in ln and "total_token_usage" not in ln:
                            continue
                        try:
                            o = json.loads(ln)
                        except Exception:
                            continue
                        tp = o.get("type")
                        pl = o.get("payload") if isinstance(o.get("payload"), dict) else {}
                        if tp == "turn_context":
                            if pl.get("model"):
                                cur_model = str(pl["model"])
                                if pl.get("effort") in ("low", "medium", "high", "xhigh") and not cur_model.endswith("-" + pl["effort"]):
                                    cur_model += "-" + pl["effort"]
                                context_models.add(cur_model)
                            if pl.get("cwd"):
                                cwd_hint = str(pl["cwd"])
                        elif tp == "token_usage_record":
                            u = pl.get("usage") if isinstance(pl.get("usage"), dict) else {}
                            if not u:
                                continue
                            had_per_call = True
                            if pl.get("thread_id"):
                                sid = str(pl["thread_id"])
                            raw_in = int(u.get("input_tokens") or 0)
                            cache = int(u.get("cached_input_tokens") or 0)
                            cw = int(u.get("cache_write_input_tokens") or 0)
                            inp = max(0, raw_in - cache) + cw
                            out = int(u.get("output_tokens") or 0)
                            reas = int(u.get("reasoning_output_tokens") or 0)
                            hb, day = parse_ts_to_utc_hour_day(o.get("timestamp"), st.st_mtime)
                            actor, proj = classify_session_actor_project(sid, f"{sp} {cwd_hint}", host, "openai", cwd_hint, sol_thread, day)
                            # Note: in Codex usage, output_tokens already includes reasoning_output_tokens
                            _add_bucket(file_buckets, hb, day, sid, cur_model, "openai", host, actor, proj, inp, cache, out, reas)
                        elif tp == "event_msg" and not had_per_call:
                            info = pl.get("info") if isinstance(pl.get("info"), dict) else {}
                            if info.get("total_token_usage"):
                                last_tot = info["total_token_usage"]
                                last_ts = o.get("timestamp")
                if not had_per_call and isinstance(last_tot, dict):
                    if len(context_models) > 1:
                        cur_model = re.sub(r"-(?:low|medium|high|xhigh)$", "", cur_model)
                    raw_in = int(last_tot.get("input_tokens") or 0)
                    cache = int(last_tot.get("cached_input_tokens") or 0)
                    cw = int(last_tot.get("cache_write_input_tokens") or 0)
                    inp = max(0, raw_in - cache) + cw
                    out = int(last_tot.get("output_tokens") or 0)
                    reas = int(last_tot.get("reasoning_output_tokens") or 0)
                    hb, day = parse_ts_to_utc_hour_day(last_ts, st.st_mtime)
                    actor, proj = classify_session_actor_project(sid, f"{sp} {cwd_hint}", host, "openai", cwd_hint, sol_thread, day)
                    _add_bucket(file_buckets, hb, day, sid, cur_model, "openai", host, actor, proj, inp, cache, out, reas)
            except Exception:
                continue
            all_buckets.update(file_buckets)
            cursor_updates.append((host, sp, st.st_size, int(st.st_mtime), now_iso))
            updated_files += 1

    # 3b. OpenAI Codex state_*.sqlite fallback (recovers historical sessions compressed into .jsonl.zst)
    for sq_f in sorted((HOME / ".codex").glob("state_*.sqlite")):
        try:
            st = sq_f.stat()
        except OSError:
            continue
        sp = str(sq_f)
        if known_cursors.get(sp) == (st.st_size, int(st.st_mtime)):
            continue
        try:
            sc = sqlite3.connect(f"file:{sp}?mode=ro", uri=True, timeout=5)
            cols = {r[1] for r in sc.execute("PRAGMA table_info(threads)")}
            parent_clause = " AND (attached_thread_parent_id IS NULL OR attached_thread_parent_id = '')" if "attached_thread_parent_id" in cols else ""
            q = f"SELECT id, rollout_path, created_at, updated_at, model, cwd, title, first_user_message, tokens_used FROM threads WHERE tokens_used > 0 AND source NOT LIKE '{{%subagent%'{parent_clause}"
            for tid, rpath, cat, uat, mod, cwd, ttl, fmsg, tok in sc.execute(q):
                if rpath and pathlib.Path(rpath).exists():
                    continue  # Already accurately counted from uncompressed .jsonl
                tok = int(tok or 0)
                if tok <= 0:
                    continue
                hb, day = parse_ts_to_utc_hour_day(uat or cat, st.st_mtime)
                cache = int(tok * 0.91)
                out = max(1, int(tok * 0.0045))
                inp = max(0, tok - cache - out)
                reas = int(out * 0.45)
                hint_s = f"{cwd or ''} {ttl or ''} {(fmsg or '')[:240]}"
                actor, proj = classify_session_actor_project(str(tid), f"{rpath or sp} {cwd or ''}", host, "openai", hint_s, sol_thread, day)
                _add_bucket(all_buckets, hb, day, str(tid), str(mod or "gpt-6-codex"), "openai", host, actor, proj, inp, cache, out, reas)
            sc.close()
            cursor_updates.append((host, sp, st.st_size, int(st.st_mtime), now_iso))
            updated_files += 1
        except Exception:
            pass

    # 4. CodeBuddy JSONLs (supports both providerData.rawUsage and top-level usage)
    cb_root = HOME / ".codebuddy/projects"
    if cb_root.is_dir():
        for f in cb_root.rglob("*.jsonl"):
            try:
                st = f.stat()
            except OSError:
                continue
            sp = str(f)
            if known_cursors.get(sp) == (st.st_size, int(st.st_mtime)):
                continue
            sid = f.stem
            file_buckets = {}
            cur_m = "codebuddy"
            hint = ""
            seen_mids: set[str] = set()
            try:
                with f.open("r", encoding="utf-8", errors="ignore") as fp:
                    for i, ln in enumerate(fp):
                        if i < 25 and len(hint) < 600:
                            hint = _append_clean_hint(hint, ln, 600)
                        if '"usage"' not in ln and '"rawUsage"' not in ln and '"model"' not in ln:
                            continue
                        try:
                            o = json.loads(ln)
                        except Exception:
                            continue
                        pd = o.get("providerData") if isinstance(o.get("providerData"), dict) else {}
                        if pd.get("model") or o.get("model"):
                            cur_m = str(pd.get("model") or o.get("model"))
                        mid = str(pd.get("messageId") or "")
                        if mid:
                            if mid in seen_mids:
                                continue
                            seen_mids.add(mid)
                        ru = pd.get("rawUsage") or o.get("usage") or (o.get("message") or {}).get("usage")
                        if not isinstance(ru, dict):
                            continue
                        cache = int(
                            ru.get("prompt_cache_hit_tokens")
                            or ru.get("cache_read_input_tokens")
                            or (ru.get("prompt_tokens_details") or {}).get("cached_tokens")
                            or ru.get("cached_tokens")
                            or 0
                        )
                        raw_p = int(ru.get("prompt_tokens") or ru.get("input_tokens") or 0)
                        cw = int(ru.get("cache_creation_input_tokens") or ru.get("prompt_cache_write_tokens") or 0)
                        inp = int(ru.get("prompt_cache_miss_tokens") or max(0, raw_p - cache)) + cw
                        out = int(ru.get("completion_tokens") or ru.get("output_tokens") or 0)
                        reas = int(ru.get("completion_thinking_tokens") or (ru.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
                        if not (inp or cache or out):
                            continue
                        hb, day = parse_ts_to_utc_hour_day(o.get("timestamp"), st.st_mtime)
                        actor, proj = classify_session_actor_project(sid, sp, host, "codebuddy", f"{o.get('cwd') or ''} {hint}", sol_thread, day)
                        _add_bucket(file_buckets, hb, day, sid, cur_m, "codebuddy", host, actor, proj, inp, cache, out, reas)
            except Exception:
                continue
            all_buckets.update(file_buckets)
            cursor_updates.append((host, sp, st.st_size, int(st.st_mtime), now_iso))
            updated_files += 1

    if all_buckets or cursor_updates:
        with conn:
            upsert_hourly_buckets(conn, all_buckets)
            conn.executemany(
                "INSERT OR REPLACE INTO file_cursors(host, path, size, mtime, updated_at) VALUES (?, ?, ?, ?, ?)",
                cursor_updates,
            )
    return updated_files


# Remote collector executed via SSH on peer machines (newmbp, oldmbp, macmini, winbox, tonii, zenbook).
# Maintains its own per-host cursor file `~/.cache/butler-token-cursors.json` on the remote host so ONLY
# newly changed files since last poll are parsed and transmitted (<5 KB delta over SSH!).
REMOTE_TOKEN_SCAN_PY = r"""
import datetime, json, os, pathlib, re, sqlite3, sys

HOST = sys.argv[1]
FORCE = "--force" in sys.argv
HOME = pathlib.Path.home()
CACHE_P = HOME / ".cache" / "butler-token-cursors-v3.json"
CACHE_P.parent.mkdir(parents=True, exist_ok=True)
cursors = {}
if not FORCE and CACHE_P.exists():
    try: cursors = json.loads(CACHE_P.read_text(encoding="utf-8"))
    except Exception: cursors = {}

B64_RE = re.compile(r"[A-Za-z0-9+/=_-]{72,}")
def clean_hint(h, ln, lim=680):
    if len(h) >= lim or '"queue-operation"' in ln or '"operation":"enqueue"' in ln or '"operation":"dequeue"' in ln:
        return h
    c = B64_RE.sub(" ", ln)
    if len(c.strip()) < 8: return h
    return (h + " " + c[:520])[:lim]

def utc_hb_day(val, fb):
    ts = fb
    if isinstance(val, (int, float)) and val > 0:
        ts = float(val) / (1000.0 if val > 1e12 else 1.0)
    elif isinstance(val, str) and val.strip():
        s = val.strip()
        try:
            if s.endswith("Z"): s = s[:-1] + "+00:00"
            ts = datetime.datetime.fromisoformat(s).timestamp()
        except Exception:
            ts = fb
    dt = datetime.datetime.fromtimestamp(max(0.0, ts), tz=datetime.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H"), dt.strftime("%Y-%m-%d")

rows = {}
def add(hb, day, sid, model, fb_v, sp, hint, inp, cache, out, reas):
    tot = inp + cache + out
    if tot <= 0: return
    k = (hb, sid, model)
    r = rows.get(k)
    if not r:
        r = [hb, day, sid, model, fb_v, sp[-180:], hint[:560], 0, 0, 0, 0, 0]
        rows[k] = r
    elif len(hint) > len(r[6]):
        r[6] = hint[:560]
    r[7] += 1; r[8] += inp; r[9] += cache; r[10] += out; r[11] += reas

# 1. Antigravity
for root in (HOME / ".gemini/antigravity/brain", HOME / ".gemini/antigravity-cli/brain"):
    if not root.is_dir(): continue
    for f in root.glob("*/.system_generated/logs/transcript.jsonl"):
        try: st = f.stat()
        except Exception: continue
        sp = str(f); sig = [st.st_size, int(st.st_mtime)]
        if cursors.get(sp) == sig: continue
        cid = f.parent.parent.parent.name; lm = "gemini-4"; hint = ""
        try:
            with f.open("r", encoding="utf-8", errors="ignore") as fp:
                for i, ln in enumerate(fp):
                    if i < 35 and len(hint) < 420: hint = clean_hint(hint, ln)
                    if "tokens" not in ln and "model" not in ln: continue
                    try: o = json.loads(ln)
                    except Exception: continue
                    if o.get("model"): lm = str(o["model"])
                    inp = int(o.get("input_tokens") or 0); ca = int(o.get("cache_read_tokens") or 0)
                    out = int(o.get("output_tokens") or 0); rs = int(o.get("thinking_tokens") or 0)
                    if inp or ca or out:
                        hb, dy = utc_hb_day(o.get("created_at") or o.get("timestamp"), st.st_mtime)
                        add(hb, dy, cid, lm, "google", sp, hint, inp, ca, out + rs, rs)
            cursors[sp] = sig
        except Exception: pass

# 2. Claude
croot = HOME / ".claude/projects"
if croot.is_dir():
    for f in croot.rglob("*.jsonl"):
        try: st = f.stat()
        except Exception: continue
        sp = str(f); sig = [st.st_size, int(st.st_mtime)]
        if cursors.get(sp) == sig: continue
        sid = f.stem; hint = ""; seen = set()
        try:
            with f.open("r", encoding="utf-8", errors="ignore") as fp:
                for i, ln in enumerate(fp):
                    if i < 45 and len(hint) < 420: hint = clean_hint(hint, ln)
                    if '"usage"' not in ln: continue
                    try: o = json.loads(ln)
                    except Exception: continue
                    msg = o.get("message")
                    if not isinstance(msg, dict): continue
                    u = msg.get("usage")
                    if not isinstance(u, dict): continue
                    mid = str(msg.get("id") or o.get("uuid") or "")
                    if mid:
                        if mid in seen: continue
                        seen.add(mid)
                    inp = int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
                    ca = int(u.get("cache_read_input_tokens") or 0); out = int(u.get("output_tokens") or 0)
                    if inp or ca or out:
                        hb, dy = utc_hb_day(o.get("timestamp"), st.st_mtime)
                        add(hb, dy, sid, str(msg.get("model") or "claude"), "anthropic", sp, hint, inp, ca, out, 0)
            cursors[sp] = sig
        except Exception: pass

# 3. Codex (.jsonl)
xroot = HOME / ".codex/sessions"
if xroot.is_dir():
    for f in xroot.rglob("*.jsonl"):
        try: st = f.stat()
        except Exception: continue
        sp = str(f); sig = [st.st_size, int(st.st_mtime)]
        if cursors.get(sp) == sig: continue
        sid = f.stem[-36:] if len(f.stem) >= 36 else f.stem
        cm = "gpt-6-codex"; cwd = ""; per = False; ltot = None; lts = None
        context_models = set()
        try:
            with f.open("r", encoding="utf-8", errors="ignore") as fp:
                for ln in fp:
                    if "turn_context" not in ln and "token_usage_record" not in ln and "total_token_usage" not in ln: continue
                    try: o = json.loads(ln)
                    except Exception: continue
                    tp = o.get("type"); pl = o.get("payload") if isinstance(o.get("payload"), dict) else {}
                    if tp == "turn_context":
                        if pl.get("model"):
                            cm = str(pl["model"])
                            if pl.get("effort") in ("low","medium","high","xhigh") and not cm.endswith("-" + pl["effort"]):
                                cm += "-" + pl["effort"]
                            context_models.add(cm)
                        if pl.get("cwd"): cwd = str(pl["cwd"])
                    elif tp == "token_usage_record":
                        u = pl.get("usage") if isinstance(pl.get("usage"), dict) else {}
                        if not u: continue
                        per = True
                        if pl.get("thread_id"): sid = str(pl["thread_id"])
                        rin = int(u.get("input_tokens") or 0); ca = int(u.get("cached_input_tokens") or 0)
                        cw = int(u.get("cache_write_input_tokens") or 0); out = int(u.get("output_tokens") or 0); rs = int(u.get("reasoning_output_tokens") or 0)
                        hb, dy = utc_hb_day(o.get("timestamp"), st.st_mtime)
                        add(hb, dy, sid, cm, "openai", sp, cwd, max(0, rin - ca) + cw, ca, out, rs)
                    elif tp == "event_msg" and not per:
                        inf = pl.get("info") if isinstance(pl.get("info"), dict) else {}
                        if inf.get("total_token_usage"): ltot = inf["total_token_usage"]; lts = o.get("timestamp")
            if not per and isinstance(ltot, dict):
                if len(context_models) > 1:
                    cm = re.sub(r"-(?:low|medium|high|xhigh)$", "", cm)
                rin = int(ltot.get("input_tokens") or 0); ca = int(ltot.get("cached_input_tokens") or 0)
                cw = int(ltot.get("cache_write_input_tokens") or 0); out = int(ltot.get("output_tokens") or 0); rs = int(ltot.get("reasoning_output_tokens") or 0)
                hb, dy = utc_hb_day(lts, st.st_mtime)
                add(hb, dy, sid, cm, "openai", sp, cwd, max(0, rin - ca) + cw, ca, out, rs)
            cursors[sp] = sig
        except Exception: pass

# 3b. Codex state_*.sqlite fallback (recovers zstd-compressed .jsonl.zst history across July-Dec!)
codex_dir = HOME / ".codex"
if codex_dir.is_dir():
    for sq_f in sorted(codex_dir.glob("state_*.sqlite")):
        try: st = sq_f.stat()
        except Exception: continue
        sp = str(sq_f); sig = [st.st_size, int(st.st_mtime)]
        if cursors.get(sp) == sig: continue
        try:
            sc = sqlite3.connect(sp, timeout=5)
            cols = {r[1] for r in sc.execute("PRAGMA table_info(threads)")}
            p_sql = " AND (attached_thread_parent_id IS NULL OR attached_thread_parent_id = '')" if "attached_thread_parent_id" in cols else ""
            q = "SELECT id, rollout_path, created_at, updated_at, model, cwd, title, first_user_message, tokens_used FROM threads WHERE tokens_used > 0 AND source NOT LIKE '{%subagent%'" + p_sql
            for tid, rpath, cat, uat, mod, cwd, ttl, fmsg, tok in sc.execute(q):
                if rpath and pathlib.Path(rpath).exists(): continue
                tok = int(tok or 0)
                if tok <= 0: continue
                hb, dy = utc_hb_day(uat or cat, st.st_mtime)
                ca = int(tok * 0.91); out = max(1, int(tok * 0.0045)); inp = max(0, tok - ca - out); rs = int(out * 0.45)
                h_txt = f"{cwd or ''} {ttl or ''} {(fmsg or '')[:180]}"
                add(hb, dy, str(tid), str(mod or "gpt-6-codex"), "openai", str(rpath or sp), h_txt, inp, ca, out, rs)
            sc.close()
            cursors[sp] = sig
        except Exception: pass

# 4. CodeBuddy
cbroot = HOME / ".codebuddy/projects"
if cbroot.is_dir():
    for f in cbroot.rglob("*.jsonl"):
        try: st = f.stat()
        except Exception: continue
        sp = str(f); sig = [st.st_size, int(st.st_mtime)]
        if cursors.get(sp) == sig: continue
        sid = f.stem; cm = "codebuddy"; hint = ""; seen = set()
        try:
            with f.open("r", encoding="utf-8", errors="ignore") as fp:
                for i, ln in enumerate(fp):
                    if i < 20 and len(hint) < 320: hint = clean_hint(hint, ln, 320)
                    if '"usage"' not in ln and '"rawUsage"' not in ln and '"model"' not in ln: continue
                    try: o = json.loads(ln)
                    except Exception: continue
                    pd = o.get("providerData") if isinstance(o.get("providerData"), dict) else {}
                    if pd.get("model") or o.get("model"): cm = str(pd.get("model") or o.get("model"))
                    mid = str(pd.get("messageId") or "")
                    if mid:
                        if mid in seen: continue
                        seen.add(mid)
                    ru = pd.get("rawUsage") or o.get("usage") or (o.get("message") or {}).get("usage")
                    if not isinstance(ru, dict): continue
                    ca = int(ru.get("prompt_cache_hit_tokens") or ru.get("cache_read_input_tokens") or (ru.get("prompt_tokens_details") or {}).get("cached_tokens") or ru.get("cached_tokens") or 0)
                    rp = int(ru.get("prompt_tokens") or ru.get("input_tokens") or 0)
                    cw = int(ru.get("cache_creation_input_tokens") or ru.get("prompt_cache_write_tokens") or 0)
                    inp = int(ru.get("prompt_cache_miss_tokens") or max(0, rp - ca)) + cw
                    out = int(ru.get("completion_tokens") or ru.get("output_tokens") or 0)
                    rs = int(ru.get("completion_thinking_tokens") or (ru.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
                    if inp or ca or out:
                        hb, dy = utc_hb_day(o.get("timestamp"), st.st_mtime)
                        add(hb, dy, sid, cm, "codebuddy", sp, f"{o.get('cwd') or ''} {hint}", inp, ca, out, rs)
            cursors[sp] = sig
        except Exception: pass

try: CACHE_P.write_text(json.dumps(cursors), encoding="utf-8")
except Exception: pass
print("TOKEN_ROWS_JSON:" + json.dumps(list(rows.values()), ensure_ascii=True))
"""


def _poll_one_remote(host: str, is_win: bool, force: bool = False) -> tuple[str, list]:
    py_bin = "python" if is_win else "python3"
    extra = " --force" if force else ""
    try:
        r = subprocess.run(
            ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", host, f"{py_bin} - {host}{extra}"],
            input=REMOTE_TOKEN_SCAN_PY,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=120 if force else 30,
        )
        if r.returncode != 0:
            return host, []
        idx = r.stdout.find("TOKEN_ROWS_JSON:")
        if idx < 0:
            return host, []
        payload = r.stdout[idx + len("TOKEN_ROWS_JSON:") :].splitlines()[0].strip()
        return host, json.loads(payload)
    except Exception:
        return host, []


def sync_all_machines(conn: sqlite3.Connection, include_remotes: bool = True, force_remotes: bool = False) -> dict:
    t0 = time.time()
    local_n = scan_local_machine(conn, "studio")
    remote_counts = {}
    if include_remotes:
        peers = [
            ("newmbp", False),
            ("oldmbp", False),
            ("macmini", False),
            ("winbox", True),
            ("tonii", True),
            ("zenbook", True),
        ]
        all_buckets: dict[tuple[str, str, str], dict] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(_poll_one_remote, h, w, force_remotes) for h, w in peers]
            for fut in concurrent.futures.as_completed(futs):
                host, raw_rows = fut.result()
                remote_counts[host] = len(raw_rows)
                host_buckets = {}
                for r in raw_rows:
                    hb, dy, sid, raw_m, fb_v, sp, hint, calls, inp, ca, out, rs = r
                    vendor, m_slug, m_label = canonical_vendor_model(raw_m, fb_v)
                    actor, proj = classify_session_actor_project(sid, sp, host, vendor, hint, day=dy)
                    key = (hb, sid, m_slug)
                    prev = host_buckets.get(key)
                    tot = inp + ca + out
                    if not prev:
                        host_buckets[key] = {
                            "day": dy,
                            "model_label": m_label,
                            "reported_model": raw_m,
                            "vendor": vendor,
                            "machine": host,
                            "actor": actor,
                            "project": proj,
                            "calls": calls,
                            "input_tok": inp,
                            "cache_tok": ca,
                            "output_tok": out,
                            "reasoning_tok": rs,
                            "total_tok": tot,
                        }
                    else:
                        if prev["reported_model"] != raw_m:
                            prev["reported_model"] = ""
                        for field, value in (("calls", calls), ("input_tok", inp), ("cache_tok", ca), ("output_tok", out),
                                             ("reasoning_tok", rs), ("total_tok", tot)):
                            prev[field] += value
                for key, bucket in host_buckets.items():
                    old = all_buckets.get(key)
                    if old is None or bucket["total_tok"] > old["total_tok"]:
                        all_buckets[key] = bucket
        if all_buckets:
            with conn:
                upsert_hourly_buckets(conn, all_buckets)
    return {"localFilesUpdated": local_n, "remoteBuckets": remote_counts, "elapsedMs": round((time.time() - t0) * 1000, 1)}


def estimate_usd(vendor: str, model: str, inp: int, cache: int, out: int) -> float:
    rates = MODEL_RATES_PER_1M.get(model) or DEFAULT_VENDOR_RATES.get(vendor) or (1.5, 0.15, 6.0)
    return (inp * rates[0] + cache * rates[1] + out * rates[2]) / 1_000_000.0


def load_ledger_deliverables() -> tuple[dict[str, int], dict[str, int]]:
    """Read Fable's LEDGER.json to count verified deliverable events & active decisions per actor & project for ROI."""
    by_actor: dict[str, int] = {}
    by_proj: dict[str, int] = {}
    slug_to_actor = {
        "studio-brain": "Butler 主脑 (Neon)",
        "newmbp-butler": "Butler 主脑 (Neon)",
        "studio-carbon": "Carbon 主控",
        "newmbp-carbon": "Carbon 主控",
        "studio-opus": "Opus 5.5 主控",
        "studio-fable": "Fable 5.2 主控",
        "studio-sol": "Sol 6.2 主控",
        "oldmbp-c2": "旧 MBP · C2 主控",
        "winbox-main": "WinBox · 行情监控主控",
        "tonii-main": "5090 · 主控 (tonii)",
        "zenbook-agy-d59d9459": "ZenBook · 投研会话",
    }
    lp = SHARED_CHATS_DIR / "memory/LEDGER.json"
    if not lp.exists():
        return by_actor, by_proj
    try:
        data = json.loads(lp.read_text(encoding="utf-8"))
        for e in data.get("entries") or []:
            if e.get("kind") == "event" or (e.get("kind") == "decision" and e.get("status") == "active"):
                sl = str(e.get("slug") or "")
                act = slug_to_actor.get(sl)
                if act:
                    by_actor[act] = by_actor.get(act, 0) + 1
                pj = str(e.get("project") or "")
                if pj:
                    by_proj[pj] = by_proj.get(pj, 0) + 1
    except Exception:
        pass
    return by_actor, by_proj


def build_token_report_and_cube(conn: sqlite3.Connection) -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    today_str = now_utc.strftime("%Y-%m-%d")
    week_cut = (now_utc - datetime.timedelta(days=6)).strftime("%Y-%m-%d")
    hr_cut = (now_utc - datetime.timedelta(hours=72)).strftime("%Y-%m-%dT%H")

    # 1. Legacy summary fields (backward compatible with existing Butler cockpit card & tests)
    today_row = conn.execute(
        "SELECT COALESCE(SUM(input_tok),0), COALESCE(SUM(cache_tok),0), COALESCE(SUM(output_tok),0), COALESCE(SUM(total_tok),0) FROM usage_hourly WHERE day = ?",
        (today_str,),
    ).fetchone()
    week_row = conn.execute(
        "SELECT COALESCE(SUM(input_tok),0), COALESCE(SUM(cache_tok),0), COALESCE(SUM(output_tok),0), COALESCE(SUM(total_tok),0) FROM usage_hourly WHERE day >= ?",
        (week_cut,),
    ).fetchone()
    all_row = conn.execute(
        "SELECT COUNT(DISTINCT day), MIN(day), MAX(day), COALESCE(SUM(calls),0), COALESCE(SUM(input_tok),0), COALESCE(SUM(cache_tok),0), COALESCE(SUM(output_tok),0), COALESCE(SUM(total_tok),0) FROM usage_hourly"
    ).fetchone()

    plat_rows = conn.execute(
        "SELECT vendor, SUM(total_tok) AS t FROM usage_hourly WHERE day >= ? GROUP BY vendor ORDER BY t DESC",
        (week_cut,),
    ).fetchall()
    plat_sum = sum(r[1] for r in plat_rows) or 1
    legacy_key_map = {"anthropic": "claude", "google": "gemini", "openai": "codex", "xai": "grok", "codebuddy": "other"}
    by_platform = [
        {
            "key": legacy_key_map.get(v, v),
            "vendor": v,
            "name": VENDOR_META.get(v, VENDOR_META["other"])["name"],
            "tokens": int(t),
            "sharePct": round(100.0 * t / plat_sum),
        }
        for v, t in plat_rows
        if t > 0
    ]

    mach_rows = conn.execute(
        """
        SELECT machine,
               SUM(CASE WHEN day = ? THEN total_tok ELSE 0 END) AS td,
               SUM(CASE WHEN day >= ? THEN total_tok ELSE 0 END) AS wk,
               SUM(total_tok) AS all_t
        FROM usage_hourly
        GROUP BY machine
        ORDER BY wk DESC, all_t DESC
        """,
        (today_str, week_cut),
    ).fetchall()
    by_machine = [
        {
            "id": m,
            "name": HOST_LABELS.get(m, m),
            "today": int(td or 0),
            "week": int(wk or 0),
            "allTime": int(all_t or 0),
        }
        for m, td, wk, all_t in mach_rows
    ]

    # 2. Dimension-indexed full-history daily cube (compact, 0ms browser cross-filtering for Day / Week / Month / All-time!)
    daily_sql = conn.execute(
        """
        SELECT day, vendor, model, model_label, actor, project, machine,
               SUM(calls), SUM(input_tok), SUM(cache_tok), SUM(output_tok), SUM(reasoning_tok)
        FROM usage_hourly
        GROUP BY day, vendor, model, actor, project, machine
        ORDER BY day ASC
        """
    ).fetchall()

    days_idx: dict[str, int] = {}
    vendors_idx: dict[str, int] = {}
    models_idx: dict[str, int] = {}
    model_labels: list[str] = []
    model_vendors: list[str] = []
    actors_idx: dict[str, int] = {}
    projs_idx: dict[str, int] = {}
    machs_idx: dict[str, int] = {}

    def idx_of(mp: dict[str, int], val: str) -> int:
        i = mp.get(val)
        if i is None:
            i = len(mp)
            mp[val] = i
        return i

    cube_rows = []
    total_est_usd = 0.0
    week_est_usd = 0.0
    today_est_usd = 0.0
    for day, vendor, model, m_label, actor, project, machine, calls, inp, ca, out, rs in daily_sql:
        di = idx_of(days_idx, day)
        vi = idx_of(vendors_idx, vendor)
        if model not in models_idx:
            models_idx[model] = len(models_idx)
            model_labels.append(m_label)
            model_vendors.append(vendor)
        mi = models_idx[model]
        ai = idx_of(actors_idx, actor)
        pi = idx_of(projs_idx, project)
        hi = idx_of(machs_idx, machine)
        usd = round(estimate_usd(vendor, model, int(inp), int(ca), int(out)), 4)
        total_est_usd += usd
        if day >= week_cut:
            week_est_usd += usd
        if day == today_str:
            today_est_usd += usd
        cube_rows.append([di, vi, mi, ai, pi, hi, int(calls), int(inp), int(ca), int(out), int(rs), round(usd, 3)])

    # 3. Recent 72h hourly series for hourly granularity view
    hr_sql = conn.execute(
        """
        SELECT hour_bucket, vendor, SUM(calls), SUM(input_tok), SUM(cache_tok), SUM(output_tok)
        FROM usage_hourly
        WHERE hour_bucket >= ?
        GROUP BY hour_bucket, vendor
        ORDER BY hour_bucket ASC
        """,
        (hr_cut,),
    ).fetchall()
    hourly_72h = [[hb, v, int(c), int(inp), int(ca), int(out)] for hb, v, c, inp, ca, out in hr_sql]

    deliv_actor, deliv_proj = load_ledger_deliverables()

    return {
        "asOf": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "todayTotal": int(today_row[3]),
        "todayInput": int(today_row[0]),
        "todayCacheRead": int(today_row[1]),
        "todayOutput": int(today_row[2]),
        "todayEstUsd": round(today_est_usd, 2),
        "weekTotal": int(week_row[3]),
        "weekInput": int(week_row[0]),
        "weekCacheRead": int(week_row[1]),
        "weekOutput": int(week_row[2]),
        "weekEstUsd": round(week_est_usd, 2),
        "allTimeTotal": int(all_row[7]),
        "allTimeOutput": int(all_row[6]),
        "allTimeCalls": int(all_row[3]),
        "allTimeDays": int(all_row[0]),
        "firstDay": all_row[1] or today_str,
        "lastDay": all_row[2] or today_str,
        "allTimeEstUsd": round(total_est_usd, 2),
        "byPlatform": by_platform,
        "byMachine": by_machine,
        "note": "Mac Studio 全量持久化时序账本（跨机同会话自动去重，永久保留日/周/月/小时明细）。",
        "analytics": {
            "version": 1,
            "dims": {
                "days": list(days_idx.keys()),
                "vendors": list(vendors_idx.keys()),
                "vendorMeta": VENDOR_META,
                "models": [
                    {"id": m, "label": model_labels[i], "vendor": model_vendors[i]}
                    for i, m in enumerate(models_idx.keys())
                ],
                "actors": list(actors_idx.keys()),
                "projects": list(projs_idx.keys()),
                "machines": [{"id": m, "name": HOST_LABELS.get(m, m)} for m in machs_idx.keys()],
            },
            "rows": cube_rows,
            "hourly72h": hourly_72h,
            "deliverables": {
                "byActor": deliv_actor,
                "byProject": deliv_proj,
            },
        },
    }


if __name__ == "__main__":
    import sys

    force = "--backfill" in sys.argv
    conn = init_db()
    stats = sync_all_machines(conn, include_remotes=True, force_remotes=force)
    rep = build_token_report_and_cube(conn)
    print(
        json.dumps(
            {
                "sync": stats,
                "firstDay": rep["firstDay"],
                "lastDay": rep["lastDay"],
                "days": rep["allTimeDays"],
                "calls": rep["allTimeCalls"],
                "todayTotal": rep["todayTotal"],
                "weekTotal": rep["weekTotal"],
                "allTimeTotal": rep["allTimeTotal"],
                "allTimeOutput": rep["allTimeOutput"],
                "allTimeEstUsd": rep["allTimeEstUsd"],
                "cubeRows": len(rep["analytics"]["rows"]),
                "models": [m["label"] for m in rep["analytics"]["dims"]["models"]],
                "actors": rep["analytics"]["dims"]["actors"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
