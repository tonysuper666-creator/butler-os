#!/usr/bin/env python3
"""The roadmap layer of the dispatch core: strategic goal -> version milestones -> exit criteria -> cards -> real runs.

There is one roadmap and it lives on the roadmap card itself (TON-2295), as metadata:
  roadmap             {"v", "goal", "source", "milestones": [{"key", "name", "due", "due_source", "gate", "roots", "cards", "title_re", "after", "project", "keep"}]}
                      gate: sign-off cards (done = milestone done); roots: cards whose whole subtree belongs; cards: single members
  roadmap.c.<key>     exit criteria of one milestone: [{"id", "text", "evidence", "cards": [...], "met", "met_evidence", "met_at"}]
                      a criterion is met only when somebody recorded the evidence; finished cards alone do not prove it.
                      A card holds 8 KB of metadata at most, so a milestone may name its sign-off card in "criteria_on":
                      its criteria then live on that card under `roadmap.criteria`. The roadmap card still says where.
  roadmap.directives  the owner's standing adjustments: [{"id", "at", "text", "effect", "scope", "match", "until", "ended"}]
On every other card, three keys say where it belongs (the title never does):
  roadmap.milestone   the version it serves
  roadmap.serves      ["1.5-E8", …] the exit criteria it carries; this is what "a criterion has a card" is counted from
  roadmap.support     infra | ops | special: work that keeps the team running and belongs to no product version
Nothing here is a second plan. The program reads it every round, works out where every milestone really stands from
card and run facts, and orders the dispatch by it. The owner changes it with one sentence (`directive add`, or a
comment on the roadmap card that starts with 路线指示); a small model only suggests which cards a sentence covers.

  python3 fleet/roadmap.py show
  python3 fleet/roadmap.py directive add --text "前端暂停迭代，其余照常" --scope "界面视觉、布局、设计语言的迭代" [--platform android] [--milestone 1.5] [--until 2026-12-20]
  python3 fleet/roadmap.py directive end D1
  python3 fleet/roadmap.py due 1.5 2026-12-08
  python3 fleet/roadmap.py criterion met 2.0 2.0-2b --evidence "四端真机切门最长断声 2.1 秒，记录在 TON-2316 评论"
  python3 fleet/roadmap.py card TON-2600 --serves 1.5-E8            # this card carries that criterion (and so serves 1.5)
  python3 fleet/roadmap.py card TON-2505 --support infra            # supporting work, outside the product versions
  python3 fleet/roadmap.py card TON-2466 --milestone 1.5
  python3 fleet/roadmap.py init seed.json        # first write only; refuses when the card already has a roadmap
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys

ROOT = "TON-2295"
DONE = ("done", "cancelled")
SUPPORT = {"infra": "基础设施（CI、机器、调度）", "ops": "运维（生产总控、节点、备份）", "special": "专项支持（调研、fuzz、工具）"}   # work outside the product versions
EFFECTS = ("hold", "focus")                  # hold: matching cards are not handed out; focus: matching cards go first
OWNER_TZ = dt.timezone(dt.timedelta(hours=8))    # due dates are calendar days where the owner lives
LANE_WORDS = {"agent_qa": "等验收", "agent_build": "agent 在做或可做", "main_session": "等主会话（生产、签名、发版）", "owner": "等负责人或真机",
              "wait_dep": "等别的卡或 PR", "close": "该关单", "parent": "总卡", "unclear": "看不出"}


# ---------------------------------------------------------------- reading and writing the card

def criteria_cards(md: dict) -> list[str]:
    """Cards other than the roadmap card that hold a milestone's exit criteria: the caller reads their metadata too."""
    try:
        base = json.loads(md.get("roadmap") or "{}") if isinstance(md.get("roadmap"), str) else (md.get("roadmap") or {})
    except ValueError:
        return []
    return list(dict.fromkeys(str(m["criteria_on"]) for m in (base.get("milestones") or []) if isinstance(m, dict) and m.get("criteria_on")))


def parse(md: dict, extra: dict[str, dict] | None = None) -> dict:
    """The roadmap from the roadmap card's metadata (`extra`: metadata of the cards `criteria_cards` named).
    Anything malformed is dropped, never guessed."""
    def js(key, default, src=None):
        raw = (md if src is None else src).get(key)
        try:
            v = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            return default
        return v if isinstance(v, type(default)) else default

    base = js("roadmap", {})
    ms = []
    for m in base.get("milestones") or []:
        if not isinstance(m, dict) or not m.get("key"):
            continue
        key = str(m["key"])
        ms.append({"key": key, "name": str(m.get("name") or key), "due": m.get("due") if re.fullmatch(r"\d{4}-\d\d-\d\d", str(m.get("due") or "")) else None,
                   "gate": [str(x) for x in m.get("gate") or []], "roots": [str(x) for x in m.get("roots") or []], "cards": [str(x) for x in m.get("cards") or []],
                   "title_re": m.get("title_re") or None, "due_source": m.get("due_source") or None,
                   "after": m.get("after") or None, "project": m.get("project") or None, "keep": m.get("keep") or None,
                   "criteria_on": str(m["criteria_on"]) if m.get("criteria_on") else None,
                   "criteria": [c for c in (js("roadmap.criteria", [], (extra or {}).get(str(m["criteria_on"])) or {}) if m.get("criteria_on") else js("roadmap.c." + key, []))
                                if isinstance(c, dict) and c.get("id") and c.get("text")]})
    ds = [d for d in js("roadmap.directives", []) if isinstance(d, dict) and d.get("id") and d.get("effect") in EFFECTS and d.get("text")]
    return {"v": base.get("v") or 0, "goal": base.get("goal") or "", "source": base.get("source") or "", "milestones": ms, "directives": ds}


def active_directives(roadmap: dict, t: dt.datetime) -> list[dict]:
    today = t.astimezone(OWNER_TZ).date().isoformat()
    return [d for d in roadmap["directives"] if not d.get("ended") and (not d.get("until") or d["until"] >= today)]


def version(roadmap: dict, t: dt.datetime) -> str:
    """Changes when the milestone list or the active directives change: every card is judged again then."""
    return "%s|%s|%s" % (roadmap["v"], ",".join(m["key"] for m in roadmap["milestones"]), ",".join(d["id"] for d in active_directives(roadmap, t)))


# ---------------------------------------------------------------- which milestone a card serves

def milestone_of(card: dict, roadmap: dict, parent_of: dict[str, str]) -> tuple[str | None, str]:
    """(milestone key, how it was decided). Explicit beats structure beats title beats the small model's suggestion."""
    keys = {m["key"] for m in roadmap["milestones"]}
    md = card.get("metadata") or {}
    explicit = md.get("roadmap.milestone")
    if explicit in keys:
        return explicit, "卡上写明"
    if md.get("roadmap.support") in SUPPORT:
        return None, "支持性工作"
    crit = {c["id"]: m["key"] for m in roadmap["milestones"] for c in m["criteria"]}
    for x in serves(md):
        if x in crit:
            return crit[x], "承接的验收指标"
    chain, cur = [card["id"]], card["id"]
    while parent_of.get(cur) and parent_of[cur] not in chain and len(chain) < 6:
        cur = parent_of[cur]
        chain.append(cur)
    for m in roadmap["milestones"]:
        if any(c in m["gate"] or c in m["roots"] for c in chain):
            return m["key"], "签发卡或它下面的卡"
    for m in roadmap["milestones"]:
        if card["id"] in m["cards"]:
            return m["key"], "路线卡上列名"
    for m in roadmap["milestones"]:
        if m["title_re"] and re.search(m["title_re"], card.get("title") or ""):
            return m["key"], "标题"
    said = (card.get("label") or {}).get("serves")
    if said in keys:
        return said, "小模型建议"
    if str(said or "").startswith("support:") and str(said)[8:] in SUPPORT:
        return None, "支持性工作"
    return None, "没有挂到任何目标"


def serves(md: dict) -> list[str]:
    """The exit criteria a card carries: metadata `roadmap.serves`, a JSON list of criterion ids (a comma-separated string is read too)."""
    raw = (md or {}).get("roadmap.serves")
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        v = [x.strip() for x in str(raw).split(",")]
    return [str(x) for x in v if x] if isinstance(v, list) else []


def support_of(card: dict) -> str | None:
    """Work that keeps the team running and belongs to no product version: infra, ops or special. From the card's metadata,
    or from the small model's suggestion when nobody wrote it down."""
    kind = (card.get("metadata") or {}).get("roadmap.support")
    said = str((card.get("label") or {}).get("serves") or "")
    return kind if kind in SUPPORT else said[8:] if said.startswith("support:") and said[8:] in SUPPORT else None


def held_by(card: dict, mkey: str | None, directives: list[dict]) -> dict | None:
    """The hold directive that covers this card, if any. Structured matches are rules; a free-text scope needs the small
    model to have named the directive for this card with a quote that is really in the card."""
    lab = card.get("label") or {}
    for d in directives:
        if d["effect"] != "hold":
            continue
        mt = d.get("match") or {}
        if card["id"] in (mt.get("except") or []):
            continue
        if card["id"] in (mt.get("cards") or []):
            return d
        structured = [k for k in ("platforms", "milestones") if mt.get(k)]
        hit = bool(structured) and all((lab.get("platform") in mt["platforms"]) if k == "platforms" else (mkey in mt["milestones"]) for k in structured)
        if d.get("scope"):
            named = lab.get("held_by") == d["id"] and lab.get("held_verbatim")
            if named and (hit or not structured):
                return d
        elif hit:
            return d
    return None


def focus_rank(card: dict, mkey: str | None, directives: list[dict]) -> int:
    for d in directives:
        mt = d.get("match") or {}
        if d["effect"] == "focus" and (card["id"] in (mt.get("cards") or []) or (mkey and mkey in (mt.get("milestones") or []))):
            return 0
    return 1


# ---------------------------------------------------------------- where every milestone stands

def due_end(due: str) -> dt.datetime:
    y, mo, d = (int(x) for x in due.split("-"))
    return dt.datetime(y, mo, d, 23, 59, 59, tzinfo=OWNER_TZ)


def waits_for(state: str, open_cards: list[dict]) -> str | None:
    """Whose move a criterion is waiting for, in one word: None (met), nocard, evidence (cards done, nothing proves it),
    agent (an agent still has work on it, running or not), dep (only waits for other cards), owner (everything left needs
    the owner or a real device), main (everything left needs the production window or the release gate)."""
    if state == "已达成":
        return None
    if state == "没有工单承接":
        return "nocard"
    if state != "在做":
        return "evidence"
    lanes = {c.get("lane") for c in open_cards}
    if any(c.get("running") for c in open_cards) or lanes & {"agent_build", "agent_qa", "close", "unclear", None}:
        return "agent"
    return "owner" if "owner" in lanes else "main" if "main_session" in lanes else "dep"


def assess(roadmap: dict, cards: list[dict], t: dt.datetime) -> list[dict]:
    """One entry per milestone, from facts only. `cards` are all cards that belong to the roadmap, finished ones included:
    {"id", "title", "status", "milestone", "lane", "needs", "idle_hours", "running", "blocking", "closed_at"}."""
    status_of = {c["id"]: c["status"] for c in cards}
    by_id = {c["id"]: c for c in cards}
    out, done_keys = [], set()
    for i, m in enumerate(roadmap["milestones"]):
        mine = [c for c in cards if c.get("milestone") == m["key"]]
        open_ = [c for c in mine if c["status"] not in DONE]
        finished = [c for c in mine if c["status"] == "done"]
        crit = []
        for c in m["criteria"]:
            # a card carries a criterion when its metadata says so (`roadmap.serves`) or the roadmap lists it; never because of how its title is spelt
            linked = [x for x in dict.fromkeys([x for x in c.get("cards") or []] + [x["id"] for x in cards if c["id"] in (x.get("serves") or [])])
                      if status_of.get(x) != "cancelled"]
            states = [status_of.get(x) for x in linked]
            crit.append({"id": c["id"], "text": c["text"], "cards": linked, "evidence": c.get("met_evidence") if c.get("met") else c.get("evidence"),
                         "state": "已达成" if c.get("met") and c.get("met_evidence") else "没有工单承接" if not linked
                         else "工单做完了，还没有达标证据" if all(s == "done" for s in states) else "在做"})
            crit[-1]["hold"] = waits_for(crit[-1]["state"], [by_id[x] for x in linked if x in by_id and by_id[x]["status"] not in DONE])
        gates_done = bool(m["gate"]) and all(status_of.get(g) == "done" for g in m["gate"])
        complete = gates_done or (bool(mine) and not open_ and bool(crit) and all(c["state"] == "已达成" for c in crit) and not m["gate"])
        recent = [c for c in finished if c.get("closed_at") and (t - c["closed_at"]).total_seconds() < 48 * 3600]
        per_day = len(recent) / 2
        left_days = (due_end(m["due"]) - t).total_seconds() / 86400 if m["due"] else None
        eta_days = len(open_) / per_day if per_day else None
        waiting = [c for c in open_ if c.get("lane") in ("main_session", "owner")]
        stuck = sorted([c for c in waiting if (c.get("idle_hours") or 0) >= 24], key=lambda c: -(c.get("idle_hours") or 0))
        blocked = bool(m["after"]) and m["after"] not in done_keys
        if complete:
            risk, why = "done", "签发卡已完成" if gates_done else "全部完成"
        elif blocked and not mine:
            risk, why = "later", "排在 %s 之后" % m["after"]
        elif left_days is not None and left_days < 0:
            risk, why = "late", "已过截止日 %.1f 天，还有 %d 张没完成" % (-left_days, len(open_))
        elif left_days is not None and open_ and (eta_days is None or eta_days > left_days):
            risk, why = "at_risk", ("按最近两天每天关 %.1f 张，还要 %.1f 天，只剩 %.1f 天" % (per_day, eta_days, left_days) if eta_days is not None
                                    else "最近两天一张都没关，只剩 %.1f 天" % left_days)
        elif stuck and left_days is not None and left_days <= 3:
            risk, why = "at_risk", "%d 张卡在主会话或负责人手里超过一天" % len(stuck)
        elif any(c["state"] == "没有工单承接" for c in crit):
            risk, why = "at_risk", "有验收指标没有工单承接"
        elif not open_ and any(c["state"] != "已达成" for c in crit):
            risk, why = "at_risk", "卡都做完了，但还有验收指标没有达标证据"
        else:
            risk, why = "on_track", "按现在的速度赶得上" if m["due"] else "没有截止日"
        # a version is not fine while the one before it is unsigned or while its own evidence is missing: say so instead of a green light
        upstream = [{"key": o["key"], "risk": o["risk"], "open": o["open"]} for o in out if not o["complete"]]
        unproven = [c["id"] for c in crit if c["state"] in ("工单做完了，还没有达标证据", "没有工单承接")]
        if risk == "on_track" and upstream:
            words = {"late": "已超期", "at_risk": "有风险"}
            risk, why = "at_risk", "前面的 %s 还没签发，这一版的日期没有保证；自己的卡%s" % (
                "、".join("%s（%s，还剩 %d 张）" % (u["key"], words.get(u["risk"], "没做完"), u["open"]) for u in upstream), why)
        elif risk == "on_track" and unproven:
            risk, why = "at_risk", "%d 条验收指标没有达标证据或没人承接（%s）" % (len(unproven), "、".join(unproven[:6]))
        lanes: dict[str, int] = {}
        for c in open_:
            lanes[c.get("lane") or "unclear"] = lanes.get(c.get("lane") or "unclear", 0) + 1
        critical = sorted(open_, key=lambda c: (0 if c["id"] in m["gate"] else 1, -len(c.get("blocking") or []), 0 if c.get("lane") in ("main_session", "owner") else 1, -(c.get("idle_hours") or 0)))
        moving = [c["id"] for c in open_ if c.get("running")]
        if complete:
            done_keys.add(m["key"])
        out.append({"key": m["key"], "name": m["name"], "due": m["due"], "order": i, "risk": risk, "why": why, "complete": complete,
                    "total": len(mine), "done": len(finished), "open": len(open_), "lanes": lanes, "per_day": per_day,
                    "days_left": round(left_days, 1) if left_days is not None else None, "eta_days": round(eta_days, 1) if eta_days is not None else None,
                    "criteria": crit, "criteria_met": sum(1 for c in crit if c["state"] == "已达成"),
                    "gaps": {k: [c["id"] for c in crit if c["hold"] == k] for k in ("agent", "owner", "main", "dep", "evidence", "nocard") if any(c["hold"] == k for c in crit)},
                    "critical": [{"id": c["id"], "title": c["title"][:50], "lane": c.get("lane"), "needs": c.get("needs"), "idle_hours": c.get("idle_hours"), "blocks": len(c.get("blocking") or [])} for c in critical[:8]],
                    "stuck": [c["id"] for c in stuck], "moving": moving, "stalled": bool(open_) and not moving and not complete and not blocked,
                    "due_source": m.get("due_source"), "upstream": upstream, "unproven": unproven,
                    "after": m["after"], "keep": m["keep"], "gate": m["gate"], "project": m.get("project")})
    return out


def current(assessed: list[dict]) -> dict | None:
    """The milestone the mainline is on: the first one that is neither finished nor waiting for an earlier one."""
    return next((m for m in assessed if m["risk"] not in ("done", "later")), None)


def dispatch_rank(mkey: str | None, assessed: list[dict], blocks: int, focus: int) -> tuple:
    """Sort key for handing out work: owner focus first, then the earliest unfinished milestone, then whatever unblocks more."""
    order = next((m["order"] for m in assessed if m["key"] == mkey and not m["complete"]), 99)
    return (focus, order, -blocks)


def render(roadmap: dict, assessed: list[dict], directives: list[dict], orphans: list[dict]) -> list[str]:
    words = {"done": "已完成", "late": "已超期", "at_risk": "有风险", "on_track": "正常", "later": "还没轮到"}
    L = ["## 路线图（唯一来源：%s）" % ROOT, "", "目标：%s" % (roadmap["goal"] or "（路线卡上还没写）"), "",
         "| 版本 | 截止 | 状态 | 完成 | 验收指标 | 卡在哪 |", "| :--- | :--- | :--- | ---: | ---: | :--- |"]
    for m in assessed:
        lanes = "、".join("%s %d" % (LANE_WORDS.get(k, k), v) for k, v in sorted(m["lanes"].items(), key=lambda kv: -kv[1])) or "—"
        L.append("| %s | %s | **%s**：%s | %d / %d | %d / %d | %s |" % (m["name"], m["due"] or "—", words[m["risk"]], m["why"], m["done"], m["total"], m["criteria_met"], len(m["criteria"]), lanes))
    cur = current(assessed)
    if cur:
        L += ["", "**主线现在在 %s。**关键路径上的卡：" % cur["name"], ""]
        L += ["- `%s` %s（%s，闲置 %s 小时%s）" % (c["id"], c["title"], LANE_WORDS.get(c["lane"], c["lane"] or "未判"), c["idle_hours"], "，挡着 %d 张" % c["blocks"] if c["blocks"] else "") for c in cur["critical"]]
        for state in ("没有工单承接", "工单做完了，还没有达标证据"):
            gaps = [c for c in cur["criteria"] if c["state"] == state]
            if gaps:
                L += ["", "%s的验收指标：" % state + "；".join("%s %s" % (c["id"], c["text"]) for c in gaps)]
    if directives:
        L += ["", "负责人现行指示："] + ["- %s（%s）：%s%s" % (d["id"], d.get("at", "")[:10], d["text"], "，到 %s" % d["until"] if d.get("until") else "") for d in directives]
    if orphans:
        L += ["", "既没有挂到版本、也没有登记为支持性工作的卡（%d 张）：%s" % (len(orphans), "、".join("`%s`" % c["id"] for c in orphans[:30]))]
    return L


# ---------------------------------------------------------------- the owner's one-sentence adjustments

def next_id(directives: list[dict]) -> str:
    return "D%d" % (max([int(d["id"][1:]) for d in directives if re.fullmatch(r"D\d+", d["id"])] or [0]) + 1)


def add_directive(directives: list[dict], text: str, t: dt.datetime, effect: str = "hold", scope: str | None = None, platforms=None, milestones=None,
                  cards=None, until: str | None = None, source: str = "负责人") -> dict:
    if effect not in EFFECTS:
        raise ValueError("effect must be one of %s" % (EFFECTS,))
    match = {k: v for k, v in (("platforms", platforms), ("milestones", milestones), ("cards", cards)) if v}
    if effect == "hold" and not scope and not match:
        raise ValueError("a hold needs a scope or a match, or it would stop everything")
    d = {"id": next_id(directives), "at": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "text": text.strip()[:300], "effect": effect, "scope": (scope or "").strip()[:200] or None,
         "match": match, "until": until, "ended": None, "source": source}
    directives.append(d)
    return d


def prune(directives: list[dict], keep_ended: int = 3) -> list[dict]:
    """What is written back to the card: every directive still in force and the last few ended ones (the card holds 8 KB;
    the full history stays in the core's audit trail and in the comments on the roadmap card)."""
    ended = [d for d in directives if d.get("ended")]
    drop = {d["id"] for d in ended[:-keep_ended]} if len(ended) > keep_ended else set()
    return [d for d in directives if d["id"] not in drop]


def end_directive(directives: list[dict], did: str, t: dt.datetime) -> bool:
    for d in directives:
        if d["id"] == did and not d.get("ended"):
            d["ended"] = t.strftime("%Y-%m-%dT%H:%M:%SZ")
            return True
    return False


def main(argv: list[str]) -> int:
    import argparse
    import dispatch_shadow as core            # the one place that talks to the platform
    ap = argparse.ArgumentParser(description="Read or adjust the roadmap kept on %s" % ROOT)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    p = sub.add_parser("due"); p.add_argument("key"); p.add_argument("date")
    p = sub.add_parser("directive"); ds = p.add_subparsers(dest="op", required=True)
    a = ds.add_parser("add"); a.add_argument("--text", required=True); a.add_argument("--effect", default="hold", choices=EFFECTS); a.add_argument("--scope")
    a.add_argument("--platform", action="append"); a.add_argument("--milestone", action="append"); a.add_argument("--card", action="append"); a.add_argument("--until"); a.add_argument("--source", default="负责人")
    e = ds.add_parser("end"); e.add_argument("id")
    p = sub.add_parser("criterion"); cs = p.add_subparsers(dest="op", required=True)
    cm = cs.add_parser("met"); cm.add_argument("key"); cm.add_argument("id"); cm.add_argument("--evidence", required=True)
    p = sub.add_parser("card"); p.add_argument("card"); p.add_argument("--serves", action="append"); p.add_argument("--milestone"); p.add_argument("--support", choices=sorted(SUPPORT))
    p = sub.add_parser("init"); p.add_argument("file"); p.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    md = core.mq("issue", "metadata", "list", ROOT) or {}
    rm, t = parse(md, {c: core.mq("issue", "metadata", "list", c) or {} for c in criteria_cards(md)}), core.now()

    def put(key: str, value, card: str = ROOT) -> bool:
        return core.mq("issue", "metadata", "set", card, "--key", key, "--type", "string", "--value", json.dumps(value, ensure_ascii=False)) is not None

    def put_criteria(m: dict, value) -> bool:
        return put("roadmap.criteria", value, m["criteria_on"]) if m.get("criteria_on") else put("roadmap.c." + m["key"], value)

    if args.cmd == "show":
        print(json.dumps(rm, ensure_ascii=False, indent=1))
        return 0
    if args.cmd == "card":
        crit = {c["id"] for m in rm["milestones"] for c in m["criteria"]}
        bad = [x for x in args.serves or [] if x not in crit]
        if bad or (args.milestone and args.milestone not in {m["key"] for m in rm["milestones"]}) or not (args.serves or args.milestone or args.support):
            print("没有这条验收指标或这个版本：%s" % "、".join(bad or [args.milestone or "（什么都没给）"]))
            return 1
        ok = True
        if args.serves:
            have = serves(core.mq("issue", "metadata", "list", args.card) or {})
            ok = put("roadmap.serves", list(dict.fromkeys(have + args.serves)), args.card)
        for key, value in (("roadmap.milestone", args.milestone), ("roadmap.support", args.support)):
            if value:
                ok = core.mq("issue", "metadata", "set", args.card, "--key", key, "--type", "string", "--value", value) is not None and ok
        print("%s %s" % (args.card, "已登记" if ok else "没写进去"))
        return 0 if ok else 1
    if args.cmd == "init":
        if rm["milestones"] and not getattr(args, "force", False):
            print("路线卡上已经有路线数据，不覆盖。改日期用 due，调整用 directive。")
            return 1
        seed = json.loads(open(args.file, encoding="utf-8").read())
        by_key = {m["key"]: m for m in seed["roadmap"]["milestones"]}
        ok = (put("roadmap", seed["roadmap"]) and all(put_criteria(by_key[k], v) for k, v in (seed.get("criteria") or {}).items())
              and put("roadmap.directives", seed.get("directives") or []))
        print("路线数据%s写到 %s" % ("已" if ok else "没能", ROOT))
        return 0 if ok else 1
    if args.cmd == "criterion":
        m = next((m for m in rm["milestones"] if m["key"] == args.key), None)
        c = next((c for c in (m or {}).get("criteria") or [] if c["id"] == args.id), None)
        if not c:
            print("没有这条验收指标")
            return 1
        c.update(met=True, met_evidence=args.evidence.strip()[:300], met_at=t.strftime("%Y-%m-%dT%H:%M:%SZ"))
        ok = put_criteria(m, m["criteria"])
        print("%s %s %s" % (args.id, "已记为达成", "" if ok else "（没写进去）"))
        return 0 if ok else 1
    if args.cmd == "due":
        base = json.loads(md["roadmap"]) if isinstance(md.get("roadmap"), str) else (md.get("roadmap") or {})
        hit = [m for m in base.get("milestones") or [] if m.get("key") == args.key]
        if not hit or not re.fullmatch(r"\d{4}-\d\d-\d\d", args.date):
            print("没有这个版本，或日期不是 YYYY-MM-DD")
            return 1
        old, hit[0]["due"] = hit[0].get("due"), args.date
        base["v"] = int(base.get("v") or 0) + 1
        ok = put("roadmap", base)
        print("%s 的截止日 %s → %s%s" % (args.key, old, args.date, "" if ok else "（没写进去）"))
        return 0 if ok else 1
    if args.op == "add":
        d = add_directive(rm["directives"], args.text, t, args.effect, args.scope, args.platform, args.milestone, args.card, args.until, args.source)
        ok = put("roadmap.directives", prune(rm["directives"]))
        print("%s 已记下：%s%s" % (d["id"], d["text"], "" if ok else "（没写进去）"))
        return 0 if ok else 1
    ok = end_directive(rm["directives"], args.id, t) and put("roadmap.directives", prune(rm["directives"]))
    print("%s %s" % (args.id, "已结束" if ok else "没找到或没写进去"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
