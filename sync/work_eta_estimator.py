#!/usr/bin/env python3
"""
Butler Left-Pane Active Work & ETA Estimator (work_eta_estimator.py)
Runs periodically on Mac Studio (every 2 minutes via LaunchAgent, hash-gated: zero LLM calls when idle/unchanged).

Model priority (per owner decision):
  1. gemini-4-hydrogen        (Antigravity Hydrogen fast)
  2. gemini-4-hydrogen-high   (Antigravity Hydrogen high)
  3. codex-medium             (Codex read-only ephemeral, model_reasoning_effort="medium")
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SYNC_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SYNC_DIR))
from relay_common import BUTLER_BASE, INGEST_URL, SECRET_FILE, redact  # noqa: E402

HOME = Path.home()
SHARED_DIR = HOME / "shared-chats"
SUMMARIES_DIR = SHARED_DIR / "summaries"
CHATS_DIR = SHARED_DIR / "chats"
STATE_DIR = HOME / ".local" / "state" / "butler-work-eta"
STATE_FILE = STATE_DIR / "eta-state-v1.json"
LOCK_FILE = STATE_DIR / "eta.lock"

AGY_BIN = str(HOME / ".local" / "bin" / "agy")
CODEX_BIN = "/opt/homebrew/bin/codex"
SNAPSHOT_URL = os.environ.get("BUTLER_WORK_SNAPSHOT_URL", f"{BUTLER_BASE}/api/relay/work-snapshot")

MODEL_ORDER = ["gemini-4-hydrogen", "gemini-4-hydrogen-high", "codex-medium"]

# Map shared-chats slugs to Butler chat channel keys & human display labels
SESSION_META = {
    "studio-brain": {"targetKey": "butler", "whoRole": "Butler 主脑", "machine": "Mac Studio"},
    "studio-carbon": {"targetKey": "carbon", "whoRole": "Carbon 主控", "machine": "Mac Studio"},
    "studio-sol": {"targetKey": "sol-62", "whoRole": "Sol 6.2 主控", "machine": "Mac Studio"},
    "oldmbp-opus": {"targetKey": "oldmbp-opus", "whoRole": "Opus 主控", "machine": "Mac Studio"},
    "fable": {"targetKey": "fable", "whoRole": "Fable 主控", "machine": "Mac Studio"},
    "oldmbp-fable-local": {"targetKey": "fable", "whoRole": "旧 MBP · Fable", "machine": "旧 MBP"},
    "oldmbp-opus-local": {"targetKey": "oldmbp-opus", "whoRole": "旧 MBP · Opus", "machine": "旧 MBP"},
    "winbox-main": {"targetKey": "", "whoRole": "WinBox · 看盘主控", "machine": "WinBox"},
    "tonii-main": {"targetKey": "", "whoRole": "5090 · 主控", "machine": "5090"},
    "newmbp-butler": {"targetKey": "", "whoRole": "新 MBP · 主控", "machine": "新 MBP"},
}

TON_RE = re.compile(r"\bTON-\d{3,5}\b")


def iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg: str) -> None:
    print(f"[{iso_now()}] {msg}", flush=True)


def parse_iso_ms(s: str | None) -> int:
    if not s:
        return 0
    try:
        clean_s = str(s).strip()
        if clean_s.endswith("Z"):
            clean_s = clean_s[:-1] + "+00:00"
        return int(datetime.fromisoformat(clean_s).timestamp() * 1000)
    except Exception:
        return 0


def hmac_request(url: str, payload: dict | None = None, timeout: int = 15) -> dict:
    secret = SECRET_FILE.read_text(encoding="utf-8").strip().encode("utf-8")
    ts = str(int(time.time() * 1000))
    if payload is None:
        sig = hmac.new(secret, ts.encode("utf-8") + b".", hashlib.sha256).hexdigest()
        req = urllib.request.Request(
            url,
            method="GET",
            headers={"x-butler-ts": ts, "x-butler-sig": sig},
        )
    else:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        sig = hmac.new(secret, ts.encode("utf-8") + b"." + body, hashlib.sha256).hexdigest()
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "x-butler-ts": ts,
                "x-butler-sig": sig,
            },
        )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace") or "{}")


def call_light_model(prompt: str, timeout: int = 42) -> tuple[str, str]:
    env = dict(os.environ)
    env["PATH"] = f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

    for m in MODEL_ORDER:
        try:
            if m in ("gemini-4-hydrogen", "gemini-4-hydrogen-high") and Path(AGY_BIN).exists():
                r = subprocess.run(
                    [AGY_BIN, "--model", m, "--disable-slash-commands", f"-p={prompt}"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    env=env,
                )
                out = (r.stdout or "").strip()
                if r.returncode == 0 and len(out) >= 15 and "{" in out:
                    label = "Hydrogen" if m == "gemini-4-hydrogen" else "Hydrogen High"
                    return out, f"{m} ({label})"
                log(f"{m} non-ok rc={r.returncode} err={(r.stderr or '')[:120]}")

            elif m == "codex-medium" and Path(CODEX_BIN).exists():
                fd, out_path = tempfile.mkstemp(prefix="eta-codex-", suffix=".out")
                os.close(fd)
                try:
                    r = subprocess.run(
                        [
                            CODEX_BIN,
                            "exec",
                            "-c",
                            'model_reasoning_effort="medium"',
                            "--skip-git-repo-check",
                            "--ephemeral",
                            "-s",
                            "read-only",
                            "-o",
                            out_path,
                            prompt,
                        ],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        env=env,
                        cwd=tempfile.gettempdir(),
                    )
                    out = Path(out_path).read_text(encoding="utf-8").strip()
                finally:
                    Path(out_path).unlink(missing_ok=True)
                if r.returncode == 0 and len(out) >= 15 and "{" in out:
                    return out, "codex-medium"
                log(f"codex-medium non-ok rc={r.returncode} err={(r.stderr or '')[-120:]}")
        except Exception as e:
            log(f"model {m} exception: {str(e)[:140]}")
    return "", ""


def extract_json_obj(raw: str) -> dict | None:
    s = raw.strip()
    m = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", s)
    if m:
        s = m.group(1)
    else:
        i, j = s.find("{"), s.rfind("}")
        if 0 <= i < j:
            s = s[i : j + 1]
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def read_chat_tail(slug: str, max_chars: int = 900) -> tuple[int, str, str]:
    """Return (last_turn_ms, last_speaker, compact_tail_text) from ~/shared-chats/chats/<slug>.md."""
    p = CHATS_DIR / f"{slug}.md"
    if not p.is_file():
        return 0, "", ""
    try:
        txt = p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return 0, "", ""
    turns = re.findall(r"### \[([^\]]+)\]\s*(老板|助手)\s*\n+([\s\S]*?)(?=\n### \[|\Z)", txt)
    if not turns:
        return 0, "", ""
    last_ts_ms = parse_iso_ms(turns[-1][0])
    last_who = "me" if turns[-1][1] == "老板" else "agent"
    snippets = []
    for ts, who, body in turns[-3:]:
        clean_b = re.sub(r"\s+", " ", redact(body)).strip()[:320]
        snippets.append(f"[{ts[11:16]} {who}] {clean_b}")
    return last_ts_ms, last_who, "\n".join(snippets)[-max_chars:]


def collect_candidates(snap: dict) -> list[dict]:
    now_ms = int(time.time() * 1000)
    candidates: list[dict] = []
    seen_keys: set[str] = set()

    # 1. Multica active tasks (`doing`)
    for d in snap.get("doing") or []:
        key = d.get("identifier") or d.get("id")
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        since_ms = parse_iso_ms(d.get("since"))
        elapsed_min = max(0, round((now_ms - since_ms) / 60000)) if since_ms else 0
        candidates.append(
            {
                "key": key,
                "kind": "issue_running",
                "identifier": d.get("identifier") or "",
                "title": d.get("title") or key,
                "state": d.get("state") or "running",
                "who": (d.get("who") or {}).get("role") or (d.get("who") or {}).get("name") or "",
                "elapsedMin": elapsed_min,
                "totalRounds": (d.get("total") or {}).get("rounds") or 1,
                "detail": redact(str(d.get("recentContext") or d.get("progressLabel") or ""))[:600],
            }
        )

    # 2. Master sessions with a confirmed live execution signal. Shared
    # summaries describe recent work, not whether the model is running now.
    live_targets_by_card = {}
    for t in snap.get("targets") or []:
        live_targets_by_card[t.get("key")] = t
        if t.get("cardTarget"):
            live_targets_by_card[t.get("cardTarget")] = t

    if SUMMARIES_DIR.is_dir():
        for sf in sorted(SUMMARIES_DIR.glob("*.json")):
            try:
                sdata = json.loads(sf.read_text(encoding="utf-8"))
            except Exception:
                continue
            slug = str(sdata.get("slug") or sf.stem)
            tier = str(sdata.get("tier") or "")
            if tier == "noise":
                continue
            upd_ms = parse_iso_ms(sdata.get("updated_at"))
            age_min = (now_ms - upd_ms) / 60000 if upd_ms else 99999

            meta = SESSION_META.get(slug, {})
            t_live = live_targets_by_card.get(slug) or live_targets_by_card.get(meta.get("targetKey", ""))
            is_typing = bool(t_live and t_live.get("executing"))
            if not is_typing:
                continue

            last_turn_ms, last_who, chat_tail = read_chat_tail(slug)
            eff_upd_ms = max(upd_ms, last_turn_ms)
            age_min = (now_ms - eff_upd_ms) / 60000 if eff_upd_ms else 99999

            in_prog_list = sdata.get("in_progress") or []
            recent_done_list = sdata.get("recent_done") or []
            refs = TON_RE.findall(" ".join(in_prog_list) + " " + " ".join(sdata.get("keywords") or []) + " " + chat_tail)
            primary_ref = refs[0] if refs else ""

            skey = f"session:{slug}"
            seen_keys.add(skey)
            started_ms = parse_iso_ms(t_live.get("startedAt")) if is_typing and t_live else eff_upd_ms
            run_min = max(0, round((now_ms - started_ms) / 60000)) if (is_typing and started_ms) else 0

            candidates.append(
                {
                    "key": skey,
                    "kind": "session",
                    "slug": slug,
                    "targetKey": meta.get("targetKey") or (t_live.get("key") if t_live else ""),
                    "who": meta.get("whoRole") or str(sdata.get("title") or slug)[:26],
                    "machine": meta.get("machine") or str(sdata.get("host") or ""),
                    "project": str(sdata.get("project") or ""),
                    "topic": str(sdata.get("topic") or ""),
                    "isTyping": is_typing,
                    "liveStep": str(t_live.get("progress") or "") if t_live else "",
                    "stepCount": int(t_live.get("stepCount") or 0) if t_live else 0,
                    "ageMin": round(age_min, 1),
                    "runMin": run_min,
                    "lastSpeaker": last_who,
                    "inProgress": in_prog_list[:2],
                    "recentDone": recent_done_list[:2],
                    "hintIssue": primary_ref,
                    "tail": chat_tail,
                }
            )

    # 3. Multica in_progress / in_review campaigns not already running in `doing`
    for c in (snap.get("campaigns") or [])[:16]:
        key = c.get("identifier") or c.get("id")
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        upd_ms = parse_iso_ms(c.get("updatedAt"))
        idle_min = max(0, round((now_ms - upd_ms) / 60000)) if upd_ms else 0
        candidates.append(
            {
                "key": key,
                "kind": "campaign",
                "identifier": c.get("identifier") or "",
                "title": c.get("title") or key,
                "status": c.get("status") or "in_progress",
                "who": (c.get("who") or {}).get("role") or (c.get("who") or {}).get("name") or "",
                "idleMin": idle_min,
                "exactProgress": c.get("exactProgress"),
                "detail": redact(str(c.get("recentContext") or ""))[:500],
            }
        )

    return candidates


def fingerprint_item(it: dict) -> str:
    core = {
        "kind": it.get("kind"),
        "state": it.get("state") or it.get("status") or "",
        "isTyping": it.get("isTyping"),
        "liveStep": it.get("liveStep"),
        "inProgress": it.get("inProgress"),
        "detail": it.get("detail"),
        "tail": it.get("tail"),
    }
    return hashlib.sha256(json.dumps(core, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def build_prompt(batch: list[dict]) -> str:
    compact = []
    for it in batch:
        c = {k: v for k, v in it.items() if v not in ("", None, [], {})}
        compact.append(c)

    return (
        "你是工程研发进度评估器。请根据以下正在推进的工单和主控会话实况，逐项给出客观、克制的阶段进度与剩余时间预估。\n"
        "严禁编造夸张词汇，严禁瞎报假精确个位数分钟。\n\n"
        "判断规则：\n"
        "1. `health` 只能取以下之一：\n"
        "   - `running`：此刻正在跑命令/写代码/测真机，正常推进中；给出合理的剩余分钟区间 `[etaMinLow, etaMinHigh]`（例如 `[3, 8]`、`[10, 20]`、`[20, 40]`）。\n"
        "   - `active_multi_step`：主控或工单处于多步推进间歇（刚做完一步、还有后续步骤在推进）；给出剩余分钟区间。\n"
        "   - `waiting_boss`：当前轮其实已经回复完毕，正在等老板拍板、确认、发截图或择机重启机器；此时 `etaMinLow` 和 `etaMinHigh` 设为 `null`！\n"
        "   - `waiting_external`：卡在等锁、等 CI 队列、等验收槽位或外部依赖；若可估则给区间，不可估设 `null`。\n"
        "   - `standing`：周期性常驻值班任务（如每小时定时看盘巡检，平时休眠待命）；`etaMinLow`/`etaMinHigh` 设 `null`。\n"
        "   - `in_review`：开发已做完，正等验收/签发（通常 5–20 分钟内或等真机）。\n"
        "   - `stalled`：明显报错死循环或长时间无实质进展。\n"
        "2. `title`（仅对 `kind == \"session\"` 必填，10～22字）：用平实中文写出该主控当前正在干的具体活儿（不要写主控名字）。\n"
        "3. `stage`（8～24字）：一句大白话写出当前跑到哪一步了（如 `已合入修复 PR，正等 5090 真机终验`、`195 项单测已过，正分发新脚本`）。\n"
        "4. `pct`：0～95 的整数进度估计。\n"
        "5. `linkedIssue`：若 `session` 明确正在主攻某张 `TON-xxxx` 工单，填该 `TON-xxxx`（否则填 `\"\"`）。\n"
        "6. `activeNow`（布尔）：对 `session` 而言，若该会话确实有未完结的工作在推进（`running` / `active_multi_step` / `waiting_external` / `standing`），填 `true`；若其实已做完当前事纯等老板新指令（`waiting_boss`），填 `false`。\n\n"
        "只输出严格合法的 JSON，格式如下（不要任何额外解释）：\n"
        "{\"items\": {\"<key>\": {\"title\": \"...\", \"stage\": \"...\", \"pct\": 65, \"etaMinLow\": 5, \"etaMinHigh\": 12, \"health\": \"running\", \"linkedIssue\": \"\", \"activeNow\": true}}}\n\n"
        f"待评估条目（共 {len(compact)} 项）：\n"
        + json.dumps(compact, ensure_ascii=False, indent=2)
    )


def load_state() -> dict:
    try:
        if STATE_FILE.is_file():
            d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    return {"cache": {}, "lastPushSig": "", "lastModel": ""}


def save_state(st: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def run_once(force: bool = False, dry_run: bool = False) -> int:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("w") as lf:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("another work_eta_estimator instance is running; skip")
            return 0

        try:
            snap = hmac_request(SNAPSHOT_URL, None, timeout=15)
        except Exception as e:
            log(f"fetch work-snapshot failed: {e}")
            return 1

        candidates = collect_candidates(snap)
        st = load_state()
        cache: dict = st.get("cache") or {}
        now_ms = int(time.time() * 1000)

        to_eval: list[dict] = []
        for it in candidates:
            k = it["key"]
            fp = fingerprint_item(it)
            it["_fp"] = fp
            prev = cache.get(k)
            if not force and isinstance(prev, dict) and prev.get("fp") == fp:
                age_ms = now_ms - int(prev.get("evaluatedAtMs") or 0)
                high_at = prev.get("etaHighAtMs")
                overrun = bool(high_at and now_ms > int(high_at) + 4 * 60000 and it.get("kind") in ("issue_running", "session"))
                if age_ms < 20 * 60000 and not overrun:
                    continue
            to_eval.append(it)

        used_model = st.get("lastModel") or "gemini-4-hydrogen (cached)"
        if to_eval:
            # Evaluate in batches of up to 14 items so prompt stays ultra-compact & fast
            for i in range(0, len(to_eval), 14):
                chunk = to_eval[i : i + 14]
                raw, m_label = call_light_model(build_prompt(chunk), timeout=45)
                parsed = extract_json_obj(raw) if raw else None
                if parsed and isinstance(parsed.get("items"), dict):
                    used_model = m_label
                    res_items = parsed["items"]
                    for it in chunk:
                        k = it["key"]
                        est = res_items.get(k)
                        if not isinstance(est, dict):
                            continue
                        low = est.get("etaMinLow")
                        high = est.get("etaMinHigh")
                        low_i = int(low) if isinstance(low, (int, float)) and low > 0 else None
                        high_i = int(high) if isinstance(high, (int, float)) and high > 0 else None
                        if low_i and high_i and high_i < low_i:
                            low_i, high_i = high_i, low_i
                        pct_val = max(5, min(96, int(est.get("pct") or 35)))
                        cache[k] = {
                            "fp": it["_fp"],
                            "evaluatedAtMs": now_ms,
                            "title": str(est.get("title") or it.get("title") or it.get("topic") or "")[:64],
                            "stage": str(est.get("stage") or "")[:80],
                            "pct": pct_val,
                            "etaMinLow": low_i,
                            "etaMinHigh": high_i,
                            "etaLowAtMs": (now_ms + low_i * 60000) if low_i else None,
                            "etaHighAtMs": (now_ms + high_i * 60000) if high_i else None,
                            "health": str(est.get("health") or "running")[:24],
                            "linkedIssue": str(est.get("linkedIssue") or it.get("hintIssue") or "")[:20],
                            "activeNow": bool(est.get("activeNow", True)),
                        }
                    log(f"evaluated {len(chunk)} changed work items via {m_label}")
                else:
                    log("model output parse failed or empty; keeping cached/fallback values")
        else:
            log(f"0 changed items across {len(candidates)} candidates (zero LLM tokens used)")

        # Assemble clean payload for active candidates only, pruning stale keys >12h
        active_keys = {it["key"] for it in candidates}
        for old_k in list(cache.keys()):
            if old_k not in active_keys and now_ms - int(cache[old_k].get("evaluatedAtMs") or 0) > 12 * 3600 * 1000:
                cache.pop(old_k, None)

        items_out = {}
        sessions_out = []
        for it in candidates:
            k = it["key"]
            est = cache.get(k)
            if not est:
                continue
            entry = {
                "title": est.get("title") or it.get("title") or "",
                "stage": est.get("stage") or "",
                "pct": est.get("pct") or 30,
                "etaMinLow": est.get("etaMinLow"),
                "etaMinHigh": est.get("etaMinHigh"),
                "etaLowAtMs": est.get("etaLowAtMs"),
                "etaHighAtMs": est.get("etaHighAtMs"),
                "evaluatedAtMs": est.get("evaluatedAtMs"),
                "health": est.get("health") or "running",
                "linkedIssue": est.get("linkedIssue") or "",
                "activeNow": bool(est.get("activeNow", True)),
            }
            items_out[k] = entry
            if it.get("kind") == "session":
                sessions_out.append(
                    {
                        "key": k,
                        "slug": it["slug"],
                        "targetKey": it.get("targetKey") or "",
                        "who": it.get("who") or "",
                        "machine": it.get("machine") or "",
                        "project": it.get("project") or "",
                        "isTyping": bool(it.get("isTyping")),
                        "updatedAt": datetime.fromtimestamp((now_ms - it.get("ageMin", 0) * 60000) / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        **entry,
                    }
                )

        work_payload = {
            "asOf": iso_now(),
            "model": used_model,
            "items": items_out,
            "sessions": sessions_out,
        }
        push_sig = hashlib.sha256(json.dumps({"items": items_out, "sessions": sessions_out}, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]

        if dry_run:
            print(json.dumps(work_payload, ensure_ascii=False, indent=2))
            return 0

        if force or push_sig != st.get("lastPushSig"):
            hmac_request(INGEST_URL, {"workEstimates": work_payload}, timeout=15)
            st["lastPushSig"] = push_sig
            log(f"pushed workEstimates ({len(items_out)} items, {len(sessions_out)} sessions) to Butler")

        st["cache"] = cache
        st["lastModel"] = used_model
        save_state(st)
        return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="Re-evaluate even if fingerprints match")
    ap.add_argument("--dry-run", action="store_true", help="Print payload without posting to Butler")
    args = ap.parse_args()
    raise SystemExit(run_once(force=args.force, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
