"""Task/effort routing inside the existing dispatcher. No extra scheduler or model calls.

Only dispatch-time or runtime-confirmed effort counts toward learned recommendations.
A clean finish is not independent QA; a cheap model is not good just because it replies.
"""
from __future__ import annotations

import datetime as dt

import intel

EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
MIN_DELIVERIES = 8
MIN_CHECKS = 5


def effort(a: dict) -> str:
    return intel.level(a.get("model"), a.get("effort"))


def reserved(a: dict) -> bool:
    return effort(a) in ("xhigh", "max", "ultra") or "opus" in intel.base(a.get("model")).split("-")


def reported(run: dict) -> tuple[str, str]:
    """The platform's actual run usage names the model. Only an explicit level
    carried by the run/model name is evidence; current seat settings are not."""
    names = {u.get("model") for u in (run.get("usage") or []) if isinstance(u, dict) and isinstance(u.get("model"), str)}
    if isinstance(run.get("model"), str):
        names.add(run["model"])
    if any(not intel.family_of(n) or len(n) >= 100 for n in names):
        return "", ""
    exact = {(intel.base(n), intel.level(n)) for n in names if intel.level(n)}
    bases = {intel.base(n) for n in names}
    if len(bases) != 1 or len(exact) > 1:
        return "", ""
    model = next(iter(bases))
    level = intel.level(run.get("model"), run.get("thinking_level") or run.get("reasoning_effort"))
    if level and exact and (model, level) not in exact:
        return "", ""
    if not level and exact:
        level = next(iter(exact))[1]
    return model, level


def profiles(rows: list[dict]) -> dict[tuple, dict]:
    groups = {}
    for r in sorted(rows, key=lambda r: (r.get("at") or "", r.get("lease") or 0)):
        e = effort(r)
        d = r.get("difficulty")
        if not e or d not in ("light", "normal", "hard") or not r.get("model"):
            continue
        if r.get("effort_src") not in ("dispatch", "runtime") or r.get("src") != "core":
            continue
        if r.get("result") not in ("ok", "failed", "empty", "timeout", "no_start"):
            continue
        # Historical "docs" can mean either docs or research, "hard" several kinds of work.
        work = r.get("work_type") or {"dev": "engineering", "verify": "verify", "security": "security",
                                     "ui": "frontend", "plan": "plan"}.get(r.get("domain"))
        if work:
            groups.setdefault((intel.base(r["model"]), e, work, d), []).append(r)
    out = {}
    for k, g in groups.items():
        own = [r for r in g if r.get("fault") not in intel.EXTERNAL or r["result"] == "ok"]
        n = len(own)
        ok = sum(r["result"] == "ok" for r in own)
        checks = [r for r in own if r.get("checked_by") and r.get("family") and r["checked_by"] != r["family"]
                  and r.get("verdict") in ("pass", "returned")]
        passed = sum(r["verdict"] == "pass" and not r.get("rework") for r in checks)
        served = sum(r["result"] == "ok" for r in own[-5:])
        # Cost includes unsuccessful attempts; missing or fabricated zeroes cannot make a model look cheap.
        timed = [r for r in own if r.get("run_s") is not None and r.get("wait_s") is not None]
        paid = [r for r in own if r.get("usd") is not None]
        tokens = [r for r in own if r.get("usage_scope") == "exact_trigger" and all(r.get(k) is not None for k in ("in_tok", "cache_tok", "out_tok"))]
        out[k] = {
            "model": k[0], "effort": k[1], "work": k[2], "domain": g[-1]["domain"], "difficulty": k[3], "n": n, "ok": ok,
            "checked": len(checks), "passed": passed, "outside": len(g) - n,
            "first_pass_rate": round(passed / len(checks), 3) if checks else None,
            "delivery_floor": round(intel.wilson(ok, n), 3),
            "qa_floor": round(intel.wilson(passed, len(checks)), 3),
            "recent_ok": served, "recent_n": min(n, 5),
            "time_coverage": len(timed), "cost_coverage": len(paid), "token_coverage": len(tokens),
            "sec_per_delivery": round(sum(r["wait_s"] + r["run_s"] for r in timed) / ok, 1) if ok and len(timed) == n else None,
            "usd_per_delivery": round(sum(r["usd"] for r in paid) / ok, 4) if ok and len(paid) == n else None,
            "tokens_per_delivery": round(sum(r["in_tok"] + r["cache_tok"] + r["out_tok"] for r in tokens) / ok) if ok and len(tokens) == n else None,
        }
    return out


def read(it, since: dt.datetime) -> dict:
    return profiles(it._rows("SELECT * FROM work WHERE at>=? AND result IS NOT NULL", intel.iso(since)))


def evidence(records: dict, a: dict, dom: str, d: str) -> dict:
    work = {"dev": "engineering", "ui": "frontend"}.get(dom, dom)
    return records.get((intel.base(a.get("model")), effort(a), work, d), {})


def proven(p: dict) -> bool:
    # Earned normal-work downgrade: finished the work AND independent check, without recent regression.
    return (p.get("n", 0) >= MIN_DELIVERIES and p.get("delivery_floor", 0) >= .60
            and p.get("checked", 0) >= MIN_CHECKS and p.get("qa_floor", 0) >= .60
            and p.get("recent_ok", 0) >= 4)


def poor(p: dict) -> bool:
    return bool((p.get("n", 0) >= MIN_DELIVERIES and p["ok"] / p["n"] < .65)
                or (p.get("checked", 0) >= 3 and p["passed"] / p["checked"] < .67)
                or (p.get("recent_n", 0) == 5 and p.get("recent_ok", 0) <= 2))


def band(records: dict, a: dict, dom: str, d: str) -> int:
    p = evidence(records, a, dom, d)
    return 2 if poor(p) else 0 if proven(p) else 1


def rank(records: dict, a: dict, dom: str, d: str) -> tuple:
    """Lower is better. Unknown level is neither medium nor a qualified cheap model.
    Hard jobs keep the existing model-strength gates outside this ranking.
    """
    e = effort(a)
    p = evidence(records, a, dom, d)
    earned = proven(p)
    if d == "hard":
        fit = {"xhigh": 0, "max": 0, "ultra": 0, "high": 1, "": 2, "medium": 3, "low": 4}[e]
    elif d == "light" or dom == "verify":
        fit = {"medium": 0, "high": 1, "": 2, "low": 0 if earned else 3,
               "xhigh": 4, "max": 5, "ultra": 5}[e]
        if d == "light" and "hydrogen" in intel.base(a.get("model")).split("-"):
            fit = 0
    else:
        fit = {"high": 0, "medium": 1 if earned else 3, "": 2, "low": 4,
               "xhigh": 1, "max": 2, "ultra": 2}[e]
    return (int(poor(p)), fit)


def order(records: dict, candidates: list[str], agents: dict, dom: str, d: str) -> list[str]:
    """Reorder an already eligible & capability-sorted group.
    A matched, sufficiently verified sample can win on actual end-to-end time.
    API list prices and raw token totals never stand in for subscription capacity.
    """
    if not candidates:
        return []
    out = sorted(candidates, key=lambda n: (rank(records, agents[n], dom, d), not proven(evidence(records, agents[n], dom, d))))
    first = out[0]
    r = rank(records, agents[first], dom, d)
    ref = evidence(records, agents[first], dom, d)
    if proven(ref):
        for n in out[1:]:
            a = agents[n]
            p = evidence(records, a, dom, d)
            if rank(records, a, dom, d) != r or not proven(p):
                continue
            # Only comparable complete time/cost samples; require a material advantage and no worse quality.
            if p["qa_floor"] < ref["qa_floor"] - .05 or p["delivery_floor"] < ref["delivery_floor"] - .05:
                continue
            keys = ("sec_per_delivery",)
            vals = [(p.get(k), ref.get(k)) for k in keys if p.get(k) is not None and ref.get(k) is not None and ref[k] > 0]
            if vals and any(x <= .85 * y for x, y in vals) and all(x <= 1.1 * y for x, y in vals):
                first, ref = n, p
    return [first] + [n for n in out if n != first]


def describe(records: dict, a: dict, dom: str, d: str) -> dict:
    p = evidence(records, a, dom, d)
    return {"model": intel.base(a.get("model")), "effort": effort(a) or "unknown/fixed",
            "work": dom, "difficulty": d, "wanted": "xhigh/high" if d == "hard" else "medium" if d == "light" or dom == "verify" else "high",
            "basis": "regression" if poor(p) else "verified" if proven(p) else "policy",
            "n": p.get("n", 0), "checked": p.get("checked", 0), "passed": p.get("passed", 0)}


def comparisons(db, since: str) -> list[dict]:
    """Exact same benchmark questions, paired levels, never compare aggregate grades
    based on different questions. These are lab results, not live delivery evidence."""
    try:
        rows = list(db.execute("SELECT model, effort, task, score, passed, secs, in_tok, out_tok, usd, note FROM eval_run WHERE at>=? ORDER BY id", (since,)))
    except Exception:
        return []
    data = {}
    for r in rows:
        m,e,task,score,passed,secs,tin,tout,usd,note = tuple(r)
        if e in EFFORTS and not str(note or "").startswith("没有答复"):
            data.setdefault((m,e),{})[task] = (score,passed,secs,tin,tout,usd)
    out = []
    for m in sorted({m for m,e in data}):
        for lo,hi in (("medium","high"),("high","xhigh")):
            a,b=data.get((m,lo),{}),data.get((m,hi),{})
            common=sorted(set(a)&set(b))
            if not common:
                continue
            def metrics(d):
                x=[d[t] for t in common]
                return {"score":round(sum(r[0] or 0 for r in x)/len(x),3),
                        "passed":sum(bool(r[1]) for r in x), "seconds":round(sum(r[2] or 0 for r in x),1),
                        "input_tokens":sum(r[3] for r in x) if all(r[3] is not None for r in x) else None,
                        "output_tokens":sum(r[4] for r in x) if all(r[4] is not None for r in x) else None}
            out.append({"model":m,"lower":lo,"higher":hi,"tasks":common,"n":len(common),
                        "lower_result":metrics(a),"higher_result":metrics(b)})
    return out
