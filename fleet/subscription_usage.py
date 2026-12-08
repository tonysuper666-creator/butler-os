"""Observed Multica run usage and official subscription pool readings.

No queries to providers, no estimated dollar cost, no conversion between pools.
Run IDs deduplicate replay; the same tokens must never be added to the chat ledger.
"""
from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path

POOL_FILE = Path.home() / ".local/state/ai-channel-watch/quota_readings.json"
DDL = """
CREATE TABLE IF NOT EXISTS run_usage_fact(
  run_id TEXT PRIMARY KEY, started_at TEXT, finished_at TEXT NOT NULL,
  status TEXT NOT NULL, measurements TEXT NOT NULL, expected_family TEXT,
  complete INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS run_usage_fact_at ON run_usage_fact(finished_at);
"""
PROVIDERS = {"codex": "Codex", "claude": "Claude", "antigravity": "Gemini",
             "grok": "Grok", "mcode": "MiniMax", "minimax": "MiniMax",
             "codebuddy": "CodeBuddy"}
FIELDS = ("input_tokens", "cache_write_tokens", "cache_read_tokens", "output_tokens")
TERMINAL = {"completed", "failed", "cancelled", "canceled", "timed_out", "timeout"}


def count(v):
    return v if type(v) is int and 0 <= v <= 2**53 - 1 else None


def timestamp(v):
    try:
        t = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t.tzinfo else None
    except (TypeError, ValueError):
        return None


def measurements(usage):
    """Keep the runtime provider, not a guess from the model name.
    Missing cache fields are unknown; a reported zero really is zero."""
    rows = []
    if not isinstance(usage, list):
        return rows
    for u in usage:
        if not isinstance(u, dict):
            rows.append({"family": None, "model": None, **dict.fromkeys(FIELDS)})
            continue
        channel = str(u.get("provider") or "").lower()
        p = PROVIDERS.get(channel)
        m = u.get("model")
        # Do not save arbitrarily long/unstructured runtime strings.
        name = m.lower() if isinstance(m, str) and 0 < len(m) <= 80 and all(c.isascii() and (c.isalnum() or c in "._-") for c in m) and m.lower() != "unknown" else None
        if channel == "antigravity":
            if name and name.startswith(("claude-", "gpt-", "codex-")):
                p = "Antigravity Claude/GPT"
            elif not name or not name.startswith("gemini"):
                p = None  # one runtime can access distinct pools; unknown is not Gemini
        if channel == "claude" and name and name.startswith("minimax"):
            p = None  # legacy Claude-compatible proxy: pool/account not proven by protocol alone
        if p == "CodeBuddy":
            # No new accounting for the deliberately paused channel.
            continue
        rows.append({"family": p, "channel": channel if p else None, "model": name, **{k: count(u.get(k)) for k in FIELDS}})
    return rows


def complete(rows):
    return bool(rows) and all(r.get("family") and all(count(r.get(k)) is not None for k in FIELDS) for r in rows)


def fact(raw, expected_family=None):
    end = timestamp(raw.get("completed_at"))
    start = timestamp(raw.get("started_at") or raw.get("created_at"))
    rid = raw.get("id")
    if not isinstance(rid, str) or not rid or len(rid) > 100 or not end or raw.get("status") not in TERMINAL:
        return None
    if expected_family == "CodeBuddy":
        return None
    if expected_family == "Claude-G":
        expected_family = "Antigravity Claude/GPT"
    usage = raw.get("usage")
    if isinstance(usage,list) and any(isinstance(u,dict) and str(u.get("provider")).lower()=="codebuddy" for u in usage):
        return None
    rows = measurements(usage)
    return (rid, start, end, raw["status"], rows, expected_family, int(complete(rows)))


def ensure(db):
    db.executescript(DDL)


def record(db, facts):
    for f in facts:
        if not f:
            continue
        rid, start, end, status, rows, expected, ok = f
        # A later replay can fill missing usage, but must not erase measured data.
        db.execute("""INSERT INTO run_usage_fact VALUES(?,?,?,?,?,?,?)
          ON CONFLICT(run_id) DO UPDATE SET started_at=excluded.started_at,
          finished_at=excluded.finished_at,status=excluded.status,
          measurements=excluded.measurements,expected_family=COALESCE(excluded.expected_family,run_usage_fact.expected_family),
          complete=excluded.complete
          WHERE excluded.complete>=run_usage_fact.complete AND
            (excluded.measurements!='[]' OR run_usage_fact.measurements='[]') AND
            (excluded.measurements!=run_usage_fact.measurements OR excluded.complete!=run_usage_fact.complete
             OR excluded.status!=run_usage_fact.status)""",
                   (rid,start,end,status,json.dumps(rows,sort_keys=True,separators=(",",":")),expected,ok))


def total(rows):
    """Only complete actual samples. Cache read and write are never conflated."""
    if not complete(rows):
        return None
    return {k: sum(r[k] for r in rows) for k in FIELDS}


def window_hours_for_pool(pool_name: str, source: str | None = None) -> float:
    """Infer official rolling/cycle window length in hours (5h rolling, 168h weekly, or 720h monthly)."""
    tag = f"{pool_name or ''} {source or ''}".lower()
    if any(k in tag for k in ("5h", "five_hour", "5-hour", "300m")):
        return 5.0
    if any(k in tag for k in ("month", "codebuddy", "30d")):
        return 720.0
    return 168.0


def pace_verdict(
    used_pct: float | None,
    reset_iso: str | None,
    now_dt: dt.datetime,
    window_hours: float | None = 168.0,
) -> dict | None:
    """Compute advisory pace telemetry from fresh official pool readings & real windows only.

    Guardrails (per cross-director convergence contract):
    - Strictly advisory (`advisory_only=True`): NEVER acts as a hard dispatch gate, NEVER overrides
      vendor `assign_now` / blackout rules (e.g. CodeBuddy), and NEVER fabricates synthetic tasks
      just to burn quota.
    - Returns `None` when pool telemetry is stale, missing, or has an unverified window.
    """
    if used_pct is None or not reset_iso or not window_hours or window_hours <= 0:
        return None
    if not (isinstance(used_pct, (int, float)) and math.isfinite(used_pct) and 0.0 <= used_pct <= 100.0):
        return None
    try:
        reset_dt = dt.datetime.fromisoformat(str(reset_iso).replace("Z", "+00:00"))
        now_utc = now_dt.astimezone(dt.timezone.utc) if now_dt.tzinfo else now_dt.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None
    rem_hours = (reset_dt - now_utc).total_seconds() / 3600.0
    if rem_hours <= 0 or rem_hours > float(window_hours) * 1.1:
        return None
    clamped_rem = min(float(window_hours), rem_hours)
    elapsed_pct = round(max(0.0, min(100.0, ((window_hours - clamped_rem) / window_hours) * 100.0)), 2)
    pace_delta = round(float(used_pct) - elapsed_pct, 2)
    rem_pct = round(100.0 - float(used_pct), 2)
    harvest_horizon = 0.75 if window_hours <= 6.0 else 6.0

    if used_pct >= 98.0:
        verdict = "exhausted"
    elif rem_hours <= harvest_horizon and rem_pct >= 20.0:
        verdict = "harvest_surplus"
    elif pace_delta >= 18.0:
        verdict = "over_pace"
    elif pace_delta <= -18.0:
        verdict = "under_pace"
    else:
        verdict = "on_pace"

    return {
        "window_hours": float(window_hours),
        "remaining_hours": round(rem_hours, 2),
        "elapsed_pct": elapsed_pct,
        "remaining_pct": rem_pct,
        "pace_delta_pp": pace_delta,
        "verdict": verdict,
        "advisory_only": True,
    }


def harvestable_pools(pools: list[dict]) -> list[dict]:
    """Return fresh pools currently in `harvest_surplus` window sorted by largest expiring surplus."""
    hits = [
        p for p in (pools or [])
        if isinstance(p, dict) and p.get("fresh") and (p.get("pace") or {}).get("verdict") == "harvest_surplus"
    ]
    return sorted(hits, key=lambda p: (p["pace"]["remaining_pct"], -p["pace"]["remaining_hours"]), reverse=True)


def quota_view(t, path=None):
    try:
        data = json.loads((path or POOL_FILE).read_text())
    except (OSError, ValueError, TypeError):
        return []
    if not isinstance(data,dict):
        return []
    out = []
    for pool, rows in data.items():
        if not isinstance(rows,list) or not rows:
            continue
        last = rows[-1]
        if not isinstance(last, dict):
            continue
        at = timestamp(last.get("at"))
        reset = timestamp(last.get("reset"))
        if not at:
            continue
        age = (t - dt.datetime.fromisoformat(at.replace("Z","+00:00"))).total_seconds()
        val = last.get("used_pct")
        valid = type(val) in (int,float) and math.isfinite(val) and 0 <= val <= 100
        fresh = valid and 0 <= age <= 3*3600 and bool(reset and reset > timestamp(t.isoformat()))
        # No arithmetic spanning reset, a change of source or a backwards correction.
        prev = next((r for r in reversed(rows[:-1]) if isinstance(r,dict)
                     and r.get("at") != at), None)
        delta = unit_delta = None
        units = last.get("official_units")
        old_units = prev.get("official_units") if prev else None
        same_total = not (units and old_units) or units.get("total") == old_units.get("total")
        if fresh and prev and prev.get("reset") == reset and prev.get("source") == last.get("source") and same_total:
            past = prev.get("used_pct")
            if type(past) in (int,float) and math.isfinite(past) and 0 <= past <= val:
                delta = round(val-past, 4)
                if units and old_units and count(units.get("used")) is not None and count(old_units.get("used")) is not None and units["used"] >= old_units["used"]:
                    unit_delta=units["used"]-old_units["used"]
        if str(pool).lower().startswith("codebuddy"):
            pace = None
        else:
            win_h = float(last.get("window_hours") or window_hours_for_pool(pool, last.get("source")))
            pace = pace_verdict(val if fresh else None, reset, t, window_hours=win_h)
        out.append({"pool":pool, "at":at, "reset":reset, "source":last.get("source"),
                    "used_pct":val if fresh else None,"last_used_pct":val if valid else None,
                    "fresh":bool(fresh),"delta_pp":delta,"delta_units":unit_delta,"official_units":units if fresh else None,
                    "previous_at":prev.get("at") if delta is not None else None,
                    "pace":pace})
    return out


def offpeak_candidate(start, end):
    """Native MiniMax Code; only runs wholly inside the window qualify here.
    Eligibility is not proof of provider billing or actual per-run quota impact."""
    try:
        a=dt.datetime.fromisoformat(start.replace("Z","+00:00"))
        b=dt.datetime.fromisoformat(end.replace("Z","+00:00"))
    except (ValueError, AttributeError):
        return False
    first=a.replace(hour=15,minute=0,second=0,microsecond=0)
    if a<first:
        first-=dt.timedelta(days=1)
    return first <= a <= b < first+dt.timedelta(hours=10)


def interval_observations(db, pools):
    """Compare actual same-period readings with observed platform runs. Manual,
    background, in-flight and unreported usage can consume quota too, so this
    never implies a conversion or an allocation to a run."""
    for p in pools:
        begin,end=p.get("previous_at"),p.get("at")
        if not begin or not end or begin>=end or p.get("delta_pp") is None:
            continue
        fam=p["pool"].split("·")[0]
        if fam not in (*PROVIDERS.values(),"Antigravity Claude/GPT"):
            continue
        result={"contained_runs":0,"complete_runs":0,"crossing_runs":0,**dict.fromkeys(FIELDS,None)}
        for start,finish,raw,good in db.execute(
            "SELECT started_at,finished_at,measurements,complete FROM run_usage_fact WHERE finished_at>? AND (started_at IS NULL OR started_at<?)",(begin,end)):
            rows=json.loads(raw)
            if not rows or {r["family"] for r in rows}!={fam}:
                continue
            if not start or start<begin or finish>end:
                result["crossing_runs"]+=1
                continue
            result["contained_runs"]+=1
            result["complete_runs"]+=bool(good)
            for r in rows:
                for k in FIELDS:
                    if r[k] is not None:
                        result[k]=(result[k] or 0)+r[k]
        result["account_coverage"]="unknown"
        p["coobserved"]=result


def report(db, t, path=None):
    """Observed terminal runs only; unknown/mixed channels excluded from pool
    comparisons. Time is completion time, not the time all tokens were billed."""
    since = timestamp((t-dt.timedelta(hours=24)).isoformat())
    data, models = {}, {}
    def bucket(f):
        return data.setdefault(f or "未识别", {"family":f or "未识别","runs":0,"complete":0,
                    **dict.fromkeys(FIELDS,None)})
    for row in db.execute("SELECT expected_family,measurements,complete,started_at,finished_at FROM run_usage_fact WHERE finished_at>=? AND finished_at<=?", (since,timestamp(t.isoformat()))):
        fam, raw, good, started, ended = tuple(row)
        rows=json.loads(raw)
        fs={r["family"] for r in rows}
        # Missing or mixed providers cannot be labelled as a specific pool.
        family=next(iter(fs)) if len(fs)==1 and None not in fs else fam if not rows else None
        if family=="CodeBuddy":
            continue
        d=bucket(family);d["runs"]+=1
        d["complete"]+=bool(good)
        if family=="MiniMax":
            d["native_offpeak_candidates"]=d.get("native_offpeak_candidates",0)+int(bool(rows) and all(r.get("channel")=="mcode" for r in rows) and offpeak_candidate(started,ended))
        for r in rows:
            x=models.setdefault((r["family"],r["model"]),{"family":r["family"],"model":r["model"],"records":0,"complete_records":0,**dict.fromkeys(FIELDS,None)})
            x["records"]+=1
            x["complete_records"]+=int(complete([r]))
            for k in FIELDS:
                if r[k] is not None:
                    d[k]=(d[k] or 0)+r[k]
                    x[k]=(x[k] or 0)+r[k]
    pools=quota_view(t,path)
    interval_observations(db,pools)
    return {"since":since,"scope":"Multica 已观测终止运行；不与聊天账本相加，不代表完整订阅账户",
            "families":sorted(data.values(),key=lambda r:r["family"]),
            "models":sorted(models.values(),key=lambda r:(r["family"] or "",r["model"] or "")),
            "pools":pools,"attribution":"未建立按任务的订阅百分比换算；只用官方池读数控制额度"}
