#!/usr/bin/env python3
"""Planning inside the dispatch core: the program finds what should be done next and opens the cards itself.

Not a second system and not a schedule of its own: `plan_round` is one step of the core's round (dispatch_shadow.py), woken
by the same events, writing to the same store. No agent is needed for it; a model is only asked to turn one finding into a
structured proposal, and any of three vendors' small models can answer.

Where a card can come from (each finding has a stable key, so the same event never opens a second card):
  gap     an exit criterion of an unfinished version that no open card carries, or that QA checked and found short
  defect  a QA or builder comment with the fixed line 【缺陷】现象｜证据：…
  follow  an agent's fixed line 【后续】要做什么｜依据：…, or a closed card whose own text names work that is left
  req     the owner's sentence on the roadmap card: 新需求：… / 设计调整：…
  reg     a workflow that failed twice in a row on the default branch (found by ci_watch.py)
The model proposes; the program checks every field, refuses what is not grounded in the finding, looks for a card that
already covers it (then that card is updated instead), creates the card, writes its structure as metadata, reads it back
and records every step in the audit trail. Nothing is opened because agents are idle.

What a card created here carries (metadata, machine-readable):
  roadmap.milestone   the version it serves, or roadmap.support = infra | ops | special for work outside product versions
  roadmap.serves      ["1.5-E8", …] the exit criteria it carries: this, not the title, is the link the roadmap counts
  plan                {"v", "key", "source", "reason", "evidence", "end", "platform", "deliverable", "accept": […], "deps": […],
                       "stages": […], "work", "caps": […], "exits": […], "risk", "difficulty", "at", "model"}
"""
from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import json
import re

import skill_lab

SOURCES = {"req": "负责人的新需求", "defect": "验收或实测发现的缺陷", "reg": "主干上连续失败的检查", "gap": "验收指标没有工单承接或核对后未达标",
           "follow": "上游工作完成后留下的下游工作", "tech": "周期维护发现的、还没试过的开源项目"}
ORDER = ["req", "defect", "reg", "gap", "follow", "tech"]         # what is planned first when several findings wait
SUPPORT = {"infra": "基础设施（CI、机器、调度）", "ops": "运维（生产总控、节点、备份）", "special": "专项支持（调研、fuzz、工具）"}
RISKS = ("low", "normal", "high")
PER_ROUND = 2                    # findings turned into proposals per round: each is one model call
PER_FINDING = 3                  # cards one finding may open
PER_DAY = 60                     # cards opened in 24 hours: a ceiling against a runaway, not the brake (the brake is BACKLOG)
BACKLOG = 10                     # cards the program opened that wait for a seat and nobody has started yet: while this many wait, it opens no more
SEAT_LANES = ("agent_build", "agent_qa")   # where a card waits for a seat; one that waits for the owner, the main session or another card is not work lying about
CUT_WORD = "要按机器拆开"         # how a proposal is refused that needs abilities no single machine has
TRIES = 3                        # a finding the models cannot turn into a valid proposal is set aside after this many rounds
RETRY_HOURS = 6
GAP_AGAIN_HOURS = 24             # a criterion that is still uncovered a day after it was decided is looked at again
STUCK_MIN = 10                   # a card that was being created this long ago and cannot be found was never created
SIMILAR = 0.8                    # titles this close, on the same end, are the same work
TRY_FIRST = ("trycua/cua", "openclaw/Peekaboo", "narmi924/slipwing")       # named by the owner 12-06: these get a real trial before anything else
TECH_LINE = re.compile(r"【评估】\s*([\w.\-]+/[\w.\-]+(?:#[\w.\-]+)?)\s*[｜|]\s*结论[：:]\s*(接入|不接入|再观察)\s*[｜|]\s*依据[：:]\s*([^\n「」【]{4,200})")
TECH_STATE = {"接入": "试用", "不接入": "已归档", "再观察": "受限"}
FOLLOW_LINE = re.compile(r"【(缺陷|后续)】\s*([^｜|\n「」]{6,200}?)\s*[｜|]\s*(?:证据|依据)\s*[：:]\s*([^\n「」]{4,300})")
ROUTINE_FOLLOW = re.compile(r"^(?:由|交|请|等|待|安排|找)?\s*(?:异厂|跨厂|独立)?\s*QA\s*(?:复核|验收|回归|测试|核验)|^(?:合并|审阅|review)\s*PR\b|^(?:等待|等)\s*CI\b", re.I)
REQ_LINE = re.compile(r"^\s*【?(?:新需求|需求|设计调整)】?[：:]\s*(.+)", re.S)
LEFT_WORDS = re.compile(r"后续|下游|还需|仍需|另开|另起|遗留|未覆盖|待补|下一步|follow[- ]?up|TODO", re.I)
FORBIDDEN = re.compile(r"攻击|渗透|漏洞利用|利用漏洞|exploit|提权|破解|入侵|绕过(?:认证|登录|授权|安全|审批|门禁)|bypass|窃取|撞库", re.I)
SOAK_GARBAGE = re.compile(r"(?:[4-9]|\d{2,})\s*小时(?:连[接线]|不断|长测|实测|连续)|28800\s*s|30\s*分钟(?:真实)?通话|(?:旧\s*MBP|Studio|WinBox|5090|tonii|骁龙本|Tart)[^。；\n]{0,28}(?:复测|连接|实测)[^。；\n]{0,12}边缘节点", re.I)
MAINLINE_FOCUS_THRESHOLD = 10    # while >= this many 1.3/1.5 cards remain open, freeze opening non-defect 2.0 / special / tech cards
FRONTEND_WORDS = re.compile(r"前端|界面|设计语言|视觉|布局")
GAP_STATES = ("没有工单承接", "工单做完了，还没有达标证据")


def h8(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:8]


def defect_fp(key: str | None) -> str | None:
    """Fingerprint of a defect key, accepting both `defect:<fp>` and legacy `defect:<card>:<fp>` (with optional `#N`)."""
    base = (key or "").split("#", 1)[0]
    parts = base.split(":")
    if len(parts) == 2 and parts[0] == "defect" and parts[1]:
        return parts[1]
    if len(parts) == 3 and parts[0] == "defect" and parts[2]:
        return parts[2]
    return None


def marker(key: str) -> str:
    """One searchable word per ticket key. It is written into the card, so a card that was created but never recorded is found again."""
    return "plan-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def stamp(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")) if s else None
    except ValueError:
        return None


def js(md: dict, key: str, default):
    raw = (md or {}).get(key)
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return default
    return v if isinstance(v, type(default)) else default


def serves_of(md: dict) -> list[str]:
    """The exit criteria a card carries, from its metadata. A plain comma-separated string is accepted too."""
    raw = (md or {}).get("roadmap.serves")
    v = js(md, "roadmap.serves", [])
    if not v and isinstance(raw, str) and raw and not raw.strip().startswith("["):
        v = [x.strip() for x in raw.split(",")]
    return [str(x) for x in v if x]


def plan_of(md: dict) -> dict:
    return js(md, "plan", {})


def all_criteria(rm: dict) -> dict[str, str]:
    """criterion id -> milestone key."""
    return {c["id"]: m["key"] for m in rm["milestones"] for c in m["criteria"]}


def loose_ids(title: str, rm: dict) -> list[str]:
    """Criterion ids a title names, written loosely: `1.5 E8a`, `1.5_E8`, `1.5-E8` all mean 1.5-E8. Used once, to fill in
    the metadata of cards that were made before the link was structured; the title is never the link itself."""
    out = []
    for cid in all_criteria(rm):
        head, _, tail = cid.partition("-")
        if not tail:
            continue
        pat = r"(?<![\w.])%s[\s\-_]*%s(?:[a-z](?![A-Za-z0-9])|(?![A-Za-z0-9]))" % (re.escape(head), re.escape(tail))
        if re.search(pat, (title or "")[:24]):               # the card is named after the criterion; one that only mentions it further on is not
            out.append(cid)
    longer = [x for x in out if not any(y != x and y.startswith(x) for y in out)]     # 2.0-2 never shadows 2.0-2a
    return longer


def backfill_links(rm: dict, rows: list[dict]) -> list[tuple[str, list[str]]]:
    """Cards without a structured criterion link whose title starts with one: the link is put on the card (in memory here,
    on the platform by the caller). A card that already has `roadmap.serves` is left alone."""
    out = []
    for r in rows:
        md = r.setdefault("metadata", {})
        if "roadmap.serves" in md:
            continue
        ids = loose_ids(r.get("title") or "", rm)
        if ids:
            md["roadmap.serves"] = json.dumps(ids, ensure_ascii=False)
            out.append((r["id"], ids))
    return out


def norm(s: str) -> str:
    return re.sub(r"TON-\d+|[\s\W_]+", "", (s or "").lower())


def similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()


# ---------------------------------------------------------------- findings

def findings(road: dict, rm: dict, cards: list[dict], gone: list[dict], ci: dict, roster: dict, store, t: dt.datetime, core_tag: str, root: str, since: str | None = None) -> list[dict]:
    """Everything that may need a card, each with its stable key, the original evidence and where it belongs.
    `gone`: cards that were open last round and are done now ({"id", "title", "desc", "comments", "milestone", "parent", "serves"}).
    `since`: when planning went live; what was written on cards before that is history, not a request."""
    out = []
    crit_ms = all_criteria(rm)
    by_ms = {m["key"]: m for m in road["milestones"]}
    src_ms = {m["key"]: m for m in rm["milestones"]}
    fresh = lambda x: not since or (x.get("at") or "") >= since[:16]
    def add_marked_comments(c, under):
        is_auto_follow = plan_of(c.get("metadata") or {}).get("source") == "follow"
        for x in c.get("comments") or []:
            if x["text"].startswith(core_tag) or not fresh(x) or not (x["by"] in roster["agents"] or x["by"] == "负责人账号"):
                continue
            for line in x.get("marks") or [x["text"]]:
                for m in FOLLOW_LINE.finditer(line):
                    kind = "defect" if m.group(1) == "缺陷" else "follow"
                    if kind == "follow" and (is_auto_follow or ROUTINE_FOLLOW.search(m.group(2).strip())):
                        continue
                    fp = h8(m.group(2).strip() + m.group(3).strip())
                    key = "defect:%s" % fp if kind == "defect" else "%s:%s:%s" % (kind, c["id"], fp)
                    out.append({"key": key, "source": kind, "card": c["id"], "milestone": c.get("milestone"),
                                "support": c.get("support"), "criteria": serves_of(c["metadata"]), "parent": under,
                                "evidence": "%s（%s 在 %s 上：%s）" % (m.group(2).strip(), x["by"], c["id"], m.group(3).strip()[:160]),
                                "text": "%s。依据：%s（写在卡 %s「%s」上）" % (m.group(2).strip(), m.group(3).strip(), c["id"], c["title"][:60]), "by": x["by"]})

    for c in cards:
        if c["id"] == root:
            for x in c["comments"]:
                m = REQ_LINE.match(x.get("req") or x["text"])
                if m and x["by"] == "负责人账号" and not x["text"].startswith(core_tag) and fresh(x):
                    out.append({"key": "req:" + h8(x["at"] + x["text"]), "source": "req", "card": root, "milestone": road.get("current"), "criteria": [],
                                "evidence": m.group(1).strip()[:400], "text": m.group(1).strip()[:1500]})
            continue
        under = c["id"] if c["label"]["actor"] in ("parent", "main_session", "owner") or c.get("open_children") else (c.get("parent_id") or c["id"])
        add_marked_comments(c, under)
    for r in (ci or {}).get("regressions") or []:
        out.append({"key": "reg:%s:%s" % (h8(r["workflow"]), str(r.get("sha") or "")[:8]), "source": "reg", "card": None, "milestone": None, "support": "infra", "criteria": [],
                    "evidence": "主干上「%s」连续 %d 次失败（从提交 %s 起）" % (r["workflow"], r.get("fails") or 2, str(r.get("sha") or "")[:8]),
                    "text": "主干上的检查「%s」连续 %d 次失败，最早失败的提交是 %s，运行编号 %s。" % (r["workflow"], r.get("fails") or 2, str(r.get("sha") or "")[:8],
                                                                         "、".join(str(x) for x in (r.get("runs") or [])[:3])), "group": "reg:" + h8(r["workflow"])})
    for m in road["milestones"]:
        if m["complete"] or m["risk"] == "later":
            continue                                         # the next stage is prepared, a later one is not opened before its turn
        gate = (src_ms.get(m["key"]) or {}).get("gate") or []
        for x in m["criteria"]:
            gap = store.get("critgap:" + x["id"])
            if x["state"] == "没有工单承接":
                key, text = "gap:" + x["id"], "验收指标 %s「%s」现在没有任何工单承接。它要的证据：%s。" % (x["id"], x["text"], x.get("evidence") or "见指标原文")
            elif x["state"] == "工单做完了，还没有达标证据" and gap:
                key = "gap:%s:%s" % (x["id"], h8(gap))
                text = "验收指标 %s「%s」下面的卡（%s）都已关闭，QA 核对后未达标，缺：%s。" % (x["id"], x["text"], "、".join(x["cards"]), gap)
            else:
                continue
            out.append({"key": key, "source": "gap", "card": None, "milestone": m["key"], "criteria": [x["id"]], "parent": gate[0] if gate else None,
                        "evidence": text[:400], "text": text})
    for g in gone:
        if plan_of(g.get("metadata") or {}).get("source") == "follow":
            add_marked_comments(g, g.get("parent"))
            continue
        blob = " ".join([g.get("desc") or ""] + [x["text"] for x in g.get("comments") or []])
        if not LEFT_WORDS.search(blob):
            continue                                         # a closed card that names nothing left needs no model and no card
        out.append({"key": "follow:done:" + g["id"], "source": "follow", "card": g["id"], "milestone": g.get("milestone") or crit_ms.get((g.get("serves") or [None])[0]),
                    "support": g.get("support"), "criteria": [], "parent": g.get("parent"), "quote_from": blob,
                    "hint": "这张卡已经关闭。只有卡上明确写了必须做、但还没做、也没有别的卡承接的事才开卡；「以后可以考虑」「建议优化」这类不算。",
                    "evidence": "%s「%s」已关闭，卡上提到还有没做的事" % (g["id"], (g.get("title") or "")[:40]),
                    "text": "卡 %s「%s」已关闭。说明：%s\n最后几条评论：\n%s" % (g["id"], g.get("title"), (g.get("desc") or "")[:400],
                                                                   "\n".join("  %s: %s" % (x["by"], x["text"]) for x in (g.get("comments") or [])[-3:]))})
    out += tech(store)
    for f in out:
        f["milestone"] = f["milestone"] if f.get("milestone") in by_ms else None
    return out


def tech(store) -> list[dict]:
    """One evaluation stream, including individual skills, using the existing planner and ledger."""
    try:
        rows = store._rows("SELECT key,name,licence,latest,note FROM asset WHERE kind IN ('开源项目','技能候选') AND state='待评估'")
    except Exception:
        return []
    priorities = skill_lab.priorities()
    # Use canonical identifiers, not the display name. A closed/decided finding must not hide every later candidate.
    for r in rows:
        r["id"] = r["key"].split(":", 1)[-1]
    rows += skill_lab.renewals(store.db)
    for r in rows:
        r["finding"] = r["id"] + ("@" + r["renewal"] if r.get("renewal") else "")
    rows = [r for r in rows if skill_lab.ID.fullmatch(r["id"]) and
            (store.get("plan:tech:" + r["finding"]) or {}).get("state") not in ("done", "none")]
    rows.sort(key=lambda r: (0 if r["id"] in TRY_FIRST or r.get("renewal") else 1 if r["id"] in priorities else 2,
                             priorities.get(r["id"], 999), r["id"].lower()))
    out = []
    for r in rows[:1]:
        cid = r["id"]
        text = ("开源项目或技能 %s（许可证 %s，最新版本 %s；%s）尚未在我们的机器上完成受控对照。仅使用核对过来源和许可证的固定版本；"
                "隔离目录或无生产凭据的试验环境，不运行没有核对过的安装脚本，不装进系统目录；"
                "同一模型、版本、工具、设备和任务，每种条件至少三组有标准答案或盲评标准的对照，记录质量、耗时和 token，保存可复核证据。"
                "桌面只在授权测试环境操作，不抢焦点，遇到锁屏或系统授权止步。若方案重复、无收益或不具备合法安全条件，记录不接入的依据。"
                "由异厂 QA 独立复核原始产物后才有资格进入限量试用。"
                % (cid, r["licence"] or "未知", r["latest"] or "待查", r["note"] or "用途待查"))
        if r.get("renewal"):
            text += " 上游新修订 "+r["renewal"]+"；以旧的已验证修订为对照，不覆盖现有安装。"
        out.append({"key": "tech:" + r["finding"], "source": "tech", "card": None, "milestone": None, "support": "special", "criteria": [], "group": "tech:",
                    "evidence": "候选 %s 尚未完成受控对照" % cid, "text": text,
                    "hint": "只开一张研究试验卡，work 填 research，risk 填 low；保留异厂 QA 独立复核阶段，不修改产品或全局工具。",
                    "note": "试验及复核须按 fleet/SKILL_LAB.md 的 JSON 证据协议在本卡留痕。未通过程序证据门禁不能接入；结论只表示进入限量试用，不自动安装。" })
    return out


def tech_verdicts(cards: list[dict], roster: dict, store, t: dt.datetime) -> list[dict]:
    """What a trial concluded, written on its card in the fixed line by an agent or the owner, sets the project's state."""
    events = skill_lab.verdicts(cards, roster, store, t)
    events += skill_lab.canary_verdicts(cards, roster, store, t)
    for c in cards:
        for x in c["comments"]:
            if not (x["by"] in roster["agents"] or x["by"] == "负责人账号"):
                continue
            for m in TECH_LINE.finditer(x["text"]):
                candidate, renewal = skill_lab.parse_trial_key(plan_of(c.get("metadata") or {}).get("key"))
                if candidate == m.group(1) and not renewal and m.group(2) != "接入" and x["by"].startswith("QA-") and any(r.get("agent")==x["by"] and r.get("status")=="completed" for r in c.get("runs",[])):
                    lab_key = "lab:"+candidate
                    a = store.db.execute("SELECT state FROM asset WHERE key=?", (lab_key,)).fetchone()
                    if a and a[0]=="待评估":
                        store.db.execute("UPDATE asset SET state=?,note=?,checked_at=? WHERE key=?", (TECH_STATE[m.group(2)], "QA 无需运行的限制审查：" + m.group(3)[:120],stamp(t),lab_key))
                        events.append(store.audit("tech_verdict",t,c["id"],x["by"],project=candidate,verdict=m.group(2)))
                try:
                    row = store._rows("SELECT state FROM asset WHERE key=?", "repo:" + m.group(1))
                except Exception:
                    return events
                if row and row[0]["state"] == "待评估" and m.group(2) != "接入":
                    store.db.execute("UPDATE asset SET state=?, note=?, checked_at=? WHERE key=?",
                                     (TECH_STATE[m.group(2)], ("%s 上的试用（%s）：%s" % (c["id"], x["by"], m.group(3).strip()))[:200], stamp(t), "repo:" + m.group(1)))
                    events.append(store.audit("tech_verdict", t, c["id"], x["by"], project=m.group(1), verdict=m.group(2)))
    return events


def waiting(found: list[dict], cards: list[dict], store, t: dt.datetime) -> list[dict]:
    """Findings that still need a decision, in the order they are planned. One that was decided, or that failed three times
    within the last six hours, is not asked again; a regression with an open card of its own is not opened twice."""
    open_keys = [plan_of(c["metadata"]).get("key") or "" for c in cards]
    open_defect_fps = {fp for k in open_keys if (fp := defect_fp(k))}
    decided_defect_fps = {
        fp for k, v in store.items("plan:defect:")
        if isinstance(v, dict) and v.get("state") in ("done", "none") and (fp := defect_fp(k[len("plan:"):]))
    }
    out, seen = [], set()
    for f in found:
        if f["key"] in seen:
            continue
        st = store.get("plan:" + f["key"]) or {}
        if f["source"] == "defect" and not st:
            fp = defect_fp(f["key"])
            if fp and (fp in open_defect_fps or fp in decided_defect_fps):
                continue
        age = (t - (parse_ts(st.get("at")) or t)).total_seconds()
        if st.get("state") in ("done", "none") and not (f["source"] == "gap" and age >= GAP_AGAIN_HOURS * 3600):
            continue                                         # decided. A criterion that is uncovered again a day later (its card was cancelled, a hold ended) is asked again
        if st.get("state") == "failed" and (t - (parse_ts(st.get("at")) or t)).total_seconds() < RETRY_HOURS * 3600:
            continue
        if f.get("group") and any(k.startswith(f["group"]) for k in open_keys):
            continue
        seen.add(f["key"])
        out.append(f)
    out.sort(key=lambda f: ORDER.index(f["source"]))
    return out


# ---------------------------------------------------------------- the proposal

def prompt(f: dict, rm: dict, road: dict, cards: list[dict], holds: list[dict], caps: dict, ends: dict, platforms: list[str], works: list[str], standing: str, machines: list[str] = ()) -> str:
    ms = "\n".join("  %s：%s%s" % (m["key"], m["name"], "，截止 " + m["due"] if m.get("due") else "") for m in rm["milestones"])
    crit = "\n".join("  %s（%s）：%s" % (x["id"], x["state"], x["text"]) for m in road["milestones"] if not m["complete"] and (not f.get("milestone") or m["key"] == f["milestone"])
                     for x in m["criteria"])
    near = [c for c in cards if (not f.get("milestone") or c.get("milestone") == f["milestone"] or c["id"] == f.get("card")) and not c["metadata"].get("core.hold")][:70]
    have = "\n".join("  %s｜%s｜%s｜%s" % (c["id"], c["title"][:60], c.get("milestone") or "-", ",".join(serves_of(c["metadata"])) or "-") for c in near) or "  （无）"
    hold = "".join("\n  %s：%s（范围：%s）" % (d["id"], d["text"], d.get("scope") or "见原话") for d in holds)
    return (
        "你是 AI 开发团队的任务规划员。程序发现了一条需要决定是否开新工单的依据，请把它整理成结构化的任务建议。只输出一行 JSON，不要解释，不要执行任何操作，不要调用工具。\n"
        "程序会逐项校验你的建议，不合格的不会开卡，所以宁可少而准。\n\n"
        "规则：\n"
        "- 只为这条依据直接要求的工作提建议，最多 %d 张；每张是一个 agent（或一个出口）能独立做完并验收的一件事，按平台或交付物切开。\n"
        "- 现有的卡已经能承接的，不要新开：在 covered_by 填那张卡的卡号，其余字段照填。\n"
        "- 依据里没有要求的事不要编；没有需要开的就给空数组，并在 none_reason 写一句原因。不要为了让 agent 有活干而开卡。\n"
        "- quote 必须从依据原文里逐字抄 8~40 个字，说明这张卡对应依据的哪一句。\n"
        "- 不提攻击、漏洞利用复现、绕过认证或侵入性操作的任务。\n"
        "- 严禁提出数小时干挂连线（如 8 小时不断线）、30 分钟通话死等这类占死机位的低效形式主义任务；连接稳定性一律设计为 ≤15 分钟的自动化故障注入或单测回归。\n"
        "- 负责人现行的暂停指示范围内的工作不要开卡；拿不准时照常给出建议，并在 held_by 填那条指示的编号。%s\n\n"
        "字段：\n"
        "  title：60 字以内，写清做什么。\n"
        "  milestone：服务哪个版本，取下面的版本编号之一；不属于任何产品版本的支持性工作填 support:infra（CI、机器、调度）、support:ops（生产总控、节点、备份）或 support:special（调研、工具）。\n"
        "  criteria：服务的验收指标编号数组，取下面的指标编号；没有就空数组。\n"
        "  end：%s。 platform：%s。\n"
        "  deliverable：一句话写清交付物（代码合入哪里、哪份记录、哪个包）。\n"
        "  accept：1~5 条可以验证的验收条件，每条写清怎么看出达标（命令和结果、数字门槛、截图、记录位置）。\n"
        "  deps：必须先完成的卡号数组（只能是现有的卡）。 parent：应挂在哪张现有的卡下，没有就空串。\n"
        "  work：%s。 difficulty：light、normal、hard。\n"
        "  caps：必须用到的机器能力数组，用不到给空数组：%s。一张卡用到的能力必须都在同一台机器上（或者能分成先出包、后实测两段）；要在两台机器上各做一遍的活，拆成两张卡；下面没有任何机器具备的能力照实填，这种卡 exits 填 owner。\n"
        "    各机器的能力：%s\n"
        "  exits：这张卡要经过哪几种手，按先后：agent（agent 能做）、prod（主会话的生产窗口）、release（签发）、owner（负责人本人）。\n"
        "  risk：low（只读、文档、测试）、normal（改代码走 PR）、high（涉及生产、签发、密钥、账号、系统授权）。\n\n"
        "权限边界：\n%s\n"
        "版本：\n%s\n相关的验收指标：\n%s\n现有未完成的卡（卡号｜标题｜版本｜已承接的指标）：\n%s\n\n"
        '输出格式：{"tickets":[{"title":"","milestone":"","criteria":[],"end":"","platform":"","deliverable":"","accept":[],"deps":[],"parent":"","work":"","difficulty":"","caps":[],"exits":[],"risk":"","covered_by":"","held_by":"","quote":""}],"none_reason":""}\n\n'
        "【依据】来源：%s\n%s\n%s" % (PER_FINDING, hold, "、".join(ends), "、".join(platforms), "、".join(works), "、".join("%s（%s）" % kv for kv in caps.items()), "；".join(machines) or "（未提供）",
                              standing, ms, crit or "  （无）", have, SOURCES[f["source"]], f["text"], "【注意】%s\n" % f["hint"] if f.get("hint") else ""))


def check(tk: dict, f: dict, rm: dict, cards: list[dict], holds: list[dict], caps: dict, ends: dict, platforms: list[str], works: list[str], squash, doable=None) -> tuple[dict | None, str]:
    """One proposal against the rules. Returns (the cleaned ticket, "") or (None, why it is refused)."""
    if not isinstance(tk, dict):
        return None, "不是一张任务建议"
    crit_ms, keys, ids = all_criteria(rm), {m["key"] for m in rm["milestones"]}, {c["id"] for c in cards}
    s = lambda k, n: re.sub(r"\s+", " ", str(tk.get(k) or "")).strip()[:n]
    title, deliverable = s("title", 80), s("deliverable", 200)
    accept = [re.sub(r"\s+", " ", str(x)).strip()[:160] for x in tk.get("accept") or [] if str(x).strip()][:5] if isinstance(tk.get("accept"), list) else []
    quote = s("quote", 80)
    source = squash(f.get("quote_from") or f["text"])
    if len(squash(quote)) < 6 or squash(quote) not in source:
        return None, "依据核不上：quote 不是从原文里抄的"
    if len(title) < 6 or not deliverable or not accept:
        return None, "缺标题、交付物或验收条件"
    if FORBIDDEN.search(title + deliverable + " ".join(accept)):
        return None, "涉及攻击、漏洞利用或绕过认证，程序不开这类卡"
    if SOAK_GARBAGE.search(title + " " + deliverable + " " + " ".join(accept)):
        return None, "负责人拍板禁开数小时干挂长测或 30 分钟通话占机卡，须改为短时自动化故障注入回归"
    ms_raw = s("milestone", 30)
    support = ms_raw.split(":", 1)[1] if ms_raw.startswith("support:") and ms_raw.split(":", 1)[1] in SUPPORT else None
    criteria = [x for x in dict.fromkeys(str(x) for x in tk.get("criteria") or []) if x in crit_ms] if isinstance(tk.get("criteria"), list) else []
    if f["source"] == "gap":                                 # the finding says where it belongs; the model does not get to move it
        milestone, support, criteria = f["milestone"], None, list(dict.fromkeys(f["criteria"] + [x for x in criteria if crit_ms[x] == f["milestone"]]))
    else:
        milestone = ms_raw if ms_raw in keys else None
        if not milestone and not support:
            milestone, support = (f.get("milestone"), None) if f.get("milestone") else (None, f.get("support"))
        if not milestone and not support:
            return None, "没说清服务哪个版本，也没登记为支持性工作"
        criteria = [x for x in criteria if crit_ms[x] == milestone] if milestone else []
    work = s("work", 20) if s("work", 20) in works else "engineering"
    # the owner's hold on front-end iteration: a functional defect in the interface is still fixed, anything else on the interface waits
    hit = next((d for d in holds if work == "frontend" and f["source"] != "defect" and FRONTEND_WORDS.search((d.get("scope") or "") + d["text"])), None)
    said = next((d for d in holds if str(tk.get("held_by") or "") == d["id"]), None)      # or the model itself says the work falls under a hold
    if hit or said:
        return None, "负责人指示 %s 暂停这类工作，不开卡" % (hit or said)["id"]
    need = [x for x in dict.fromkeys(tk.get("caps") or []) if x in caps] if isinstance(tk.get("caps"), list) else []
    cannot = doable(need) if doable and need else None
    exits = [x for x in dict.fromkeys(tk.get("exits") or []) if x in ("agent", "prod", "release", "owner")] if isinstance(tk.get("exits"), list) else []
    if cannot and cannot.startswith(NO_MACHINE):
        exits = ["owner"]                                    # nobody in the fleet offers this to agents: the card is real, and it is the owner's until a machine does
    elif cannot and exits != ["owner"]:                      # work the proposal itself gives to the owner alone needs no machine of the fleet
        return None, "这张卡没有机器能做完（%s），要按机器拆开" % cannot
    risk = s("risk", 10) if s("risk", 10) in RISKS else "normal"
    if any(x != "agent" for x in exits):
        risk = "high"                                        # anything that passes production, the release gate or the owner is high by rule, whatever the model says
    covered = s("covered_by", 12)
    parent = s("parent", 12)
    return {"title": title, "milestone": milestone, "support": support, "criteria": criteria, "end": s("end", 10) if s("end", 10) in ends else "other",
            "platform": s("platform", 10) if s("platform", 10) in platforms else "any", "deliverable": deliverable, "accept": accept,
            "deps": [x for x in dict.fromkeys(str(x) for x in tk.get("deps") or []) if x in ids][:4] if isinstance(tk.get("deps"), list) else [],
            "parent": parent if parent in ids else f.get("parent") if f.get("parent") else None,
            "work": work, "difficulty": s("difficulty", 10) if s("difficulty", 10) in ("light", "normal", "hard") else "normal",
            "caps": need,
            "exits": exits or ["agent"], "risk": risk, "covered_by": covered if covered in ids and covered != f.get("card") and not next(c for c in cards if c["id"] == covered)["metadata"].get("core.hold") else None,
            "quote": quote}, ""


def covered_by(tk: dict, cards: list[dict]) -> str | None:
    """The open card that already is this work: the one the model named, or one whose title says the same thing."""
    if tk.get("covered_by"):
        return tk["covered_by"]
    same_end = lambda c: "other" in (tk["end"], c["label"].get("end") or "other") or c["label"].get("end") == tk["end"]     # the same sentence for another platform is other work
    best = max(((similar(tk["title"], c["title"]), c["id"]) for c in cards if c["label"]["actor"] != "parent" and same_end(c) and not c["metadata"].get("core.hold")), default=(0, None))
    return best[1] if best[0] >= SIMILAR else None


def describe(tk: dict, f: dict, key: str, stages: list[str]) -> str:
    serve = "版本 %s%s" % (tk["milestone"], "，验收指标 %s" % "、".join(tk["criteria"]) if tk["criteria"] else "") if tk["milestone"] else "支持性工作（%s），不属于产品版本" % SUPPORT[tk["support"]]
    exits = {"agent": "agent 能做", "prod": "主会话的生产窗口", "release": "发版门签发", "owner": "负责人本人"}
    L = ["**交付物**：%s" % tk["deliverable"], "", "**验收条件**"] + ["- %s" % a for a in tk["accept"]] + [
        "", "**服务目标**：%s" % serve, "**为什么开这张卡**：%s。依据：%s" % (SOURCES[f["source"]], f["evidence"]),
        "**平台和能力**：%s%s" % (tk["platform"], "；要用到 " + "、".join(tk["caps"]) if tk["caps"] else ""),
        "**经手**：%s；风险 %s" % (" → ".join(exits[x] for x in tk["exits"]), {"low": "低", "normal": "一般", "high": "高（生产、签发、密钥、账号或系统授权不由 agent 做）"}[tk["risk"]])]
    if stages:
        L.append("**跨机分段**：%s" % " → ".join(stages))
    if tk["deps"]:
        L.append("**前置**：%s 完成后才能开始" % "、".join(tk["deps"]))
    if f.get("note"):
        L.append("**交付时**：%s" % f["note"])
    L += ["", "这张卡由调度程序根据上面的依据开出，结构化信息在卡片元数据 `plan` 里。范围之外的缺陷或后续工作，另起一行写「【缺陷】现象｜证据：…」或「【后续】事项｜依据：…」，程序核对后开卡。",
          "", "开单依据编号：`%s`（%s）" % (key, marker(key))]
    return "\n".join(L)


# ---------------------------------------------------------------- opening a card and proving it is there

def open_card(api, tk: dict, f: dict, key: str, store, t: dt.datetime, stages: list[str], model: str) -> tuple[str | None, str]:
    """Create one card, write its structure, read it back. Every step is recorded first, with the checked ticket itself, so
    a round that dies in the middle is finished by the next one (`repair`) instead of creating the card again.
    Returns (card id, "") or (None, what failed)."""
    rec = store.get("ticket:" + key) or {}
    if rec.get("state") == "verified":
        return rec["card"], ""
    keep = {"tk": tk, "f": {k: f.get(k) for k in ("source", "evidence", "card", "key", "note")}, "stages": stages, "model": model}
    card = rec.get("card")
    if not card:
        found = api.search(marker(key))                      # the round before may have created it and died before writing it down
        card = found[0] if found else None
    if not card:
        store.put("ticket:" + key, dict(keep, state="creating", at=stamp(t)))
        card = api.create(tk, describe(tk, f, key, stages))
        if not card:
            store.put("ticket:" + key, dict(keep, state="failed", at=stamp(t)))
            return None, ("平台没有建出卡：" + str(getattr(api, "last_error", "") or "没有返回原因"))[:160]
    store.put("ticket:" + key, dict(keep, state="created", card=card, at=rec.get("at") or stamp(t)))
    plan = {"v": 1, "key": key, "source": f["source"], "reason": SOURCES[f["source"]], "evidence": (f.get("evidence") or "")[:300], "from": f.get("card"), "end": tk["end"], "platform": tk["platform"],
            "deliverable": tk["deliverable"], "accept": tk["accept"], "deps": tk["deps"], "stages": stages, "work": tk["work"], "caps": tk["caps"], "exits": tk["exits"],
            "risk": tk["risk"], "difficulty": tk["difficulty"], "at": stamp(t), "model": model}
    want = {"plan": json.dumps(plan, ensure_ascii=False), "roadmap.serves": json.dumps(tk["criteria"], ensure_ascii=False)}
    want.update({"roadmap.milestone": tk["milestone"]} if tk["milestone"] else {"roadmap.support": tk["support"]})
    for k, v in want.items():
        api.set_meta(card, k, v)
    back = api.get(card) or {}
    md = back.get("metadata") or {}
    same = lambda k, v: md.get(k) == v or (not isinstance(md.get(k), str) and md.get(k) is not None and json.dumps(md.get(k), ensure_ascii=False) == v)
    missing = [k for k, v in want.items() if not same(k, v)]
    if not back.get("id") or missing:
        return None, "卡 %s 建出来了，但结构化信息没写全（%s），下一轮补写" % (card, "、".join(missing) or "读不回来")
    if tk["parent"] and back.get("parent") not in (tk["parent"], True):
        api.set_parent(card, tk["parent"])
        return None, "卡 %s 没挂到 %s 下面，已重挂，下一轮核对" % (card, tk["parent"])
    store.put("ticket:" + key, {"state": "verified", "card": card, "at": stamp(t), "f": keep["f"]})
    return card, ""


def repair(api, store, t: dt.datetime) -> list[dict]:
    """Cards whose creation was started and never proved. Each is finished from the ticket that was recorded, without asking
    a model again; one that was never created is given back to its finding."""
    out = []
    for k, rec in store.items("ticket:"):
        if not isinstance(rec, dict) or rec.get("state") not in ("creating", "created") or not rec.get("tk"):
            continue
        key = k[len("ticket:"):]
        old = (t - (parse_ts(rec.get("at")) or t)).total_seconds() >= STUCK_MIN * 60
        if rec["state"] == "creating" and not api.search(marker(key)):
            if old:
                store.put(k, dict(rec, state="failed"))
            continue
        card, why = open_card(api, rec["tk"], rec["f"], key, store, t, rec.get("stages") or [], rec.get("model") or "")
        if card:
            fkey = rec["f"].get("key") or key.rsplit("#", 1)[0]
            st = store.get("plan:" + fkey) or {}
            store.put("plan:" + fkey, {"state": "done", "at": stamp(t), "cards": list(dict.fromkeys((st.get("cards") or []) + [card]))})
            out.append(store.audit("ticket_created", t, card, source=rec["f"].get("source"), key=key, title=rec["tk"]["title"][:60], note="上一轮中断，这一轮补全并核对", recovered=True))
        elif old and (t - (parse_ts(rec.get("at")) or t)).total_seconds() >= 6 * 3600:
            store.put(k, dict(rec, state="failed"))
            out.append(store.audit("ticket_failed", t, rec.get("card"), source=rec["f"].get("source"), key=key, note="补了 6 小时还没补全：%s" % why))
    return out


def plan_round(api, rm: dict, road: dict, cards: list[dict], gone: list[dict], ci: dict, roster: dict, store, t: dt.datetime, cfg: dict) -> dict:
    """One planning step of the round. `cfg`: the core's constants and switches (see dispatch_shadow.plan_cfg).
    Returns {"events": audit entries, "waiting": findings still open, "problems": [...]}."""
    events, problems = [], []
    if cfg["live"] and not cfg["dry"]:
        events += repair(api, store, t)
    events += tech_verdicts(cards + gone, roster, store, t)
    found = findings(road, rm, cards, gone, ci, roster, store, t, cfg["core_tag"], cfg["root"], cfg.get("since"))
    todo = waiting(found, cards, store, t)
    made = sum(1 for e in store.actions(t - dt.timedelta(hours=24), limit=4000) if e["kind"] == "ticket_created")
    left = [dict(f, state=(store.get("plan:" + f["key"]) or {}).get("state") or "new") for f in todo]
    if cfg["dry"] or not cfg["live"] or not todo or not cfg["models"]:
        if todo and not cfg["models"] and cfg["live"]:
            problems.append("有 %d 条开单依据在等，但额度记录不是最新的或没有放行的厂商，这一轮不调模型规划" % len(todo))
        return {"events": events, "waiting": left, "problems": problems, "found": len(found)}
    # the brake is what is waiting, not what was opened: while the fleet works its cards off, the next ones are opened;
    # while cards the program opened lie unstarted, it opens no more
    # … that a seat could pick up. 12-08: twenty such cards lay unstarted, nineteen of them waiting for the owner, the main
    # session or another card; the brake stayed on for two hours with twelve findings waiting and four seats of fifty at work.
    # A card not judged yet counts: it was opened a moment ago
    idle = [c["id"] for c in cards if plan_of(c["metadata"]) and c.get("status") in ("todo", "backlog") and not c.get("runs")
            and ((c.get("label") or {}).get("actor") or SEAT_LANES[0]) in SEAT_LANES]
    blocking_ids = {c["id"] for c in cards if c.get("blocking") or c.get("unlocks")}      # a card others wait behind counts, linked or only written in a judgment
    mainline_open_n = sum(1 for c in cards if c.get("milestone") in MAINLINE_MILESTONES and c.get("status") not in ("done", "cancelled"))
    if mainline_open_n >= MAINLINE_FOCUS_THRESHOLD:
        todo = [f for f in todo if f["source"] in ("req", "defect", "reg") or is_mainline_finding(f, blocking_ids) or is_asked_split(f, store)]
    todo.sort(key=lambda f: (0 if (f["source"] in ("req", "reg") or is_mainline_finding(f, blocking_ids)) else 1, ORDER.index(f["source"])))
    full, new = made >= PER_DAY or len(idle) >= BACKLOG, 0
    if full:                                                 # a split the core itself asked for is the same work cut by machine, not new work: the limit does not hold it
        asked = [f for f in todo if f["source"] in ("follow", "defect") and f.get("card") and store.get("struct:" + f["card"])]
        if len(idle) < BACKLOG and made < MAINLINE_PER_DAY:
            asked += [f for f in todo if f not in asked and is_mainline_finding(f, blocking_ids)]
        if made >= MAINLINE_PER_DAY:
            problems.append("24 小时内已经开了 %d 张卡，到了上限 %d（主线安全硬顶），剩下 %d 条依据先不处理（开得这么多本身要查）" % (made, MAINLINE_PER_DAY, len(todo) - len(asked)))
        elif made >= PER_DAY and len(todo) > len(asked):
            problems.append("24 小时内已经开了 %d 张卡，非主线到了上限 %d，剩下 %d 条低优或远期依据先限流（主线 1.3/1.5 及 infra/ops 照常处理）" % (made, PER_DAY, len(todo) - len(asked)))
        if not asked:
            return {"events": events, "waiting": left, "problems": problems, "found": len(found)}
        todo = asked
    holds = [d for d in road.get("directives") or [] if d["effect"] == "hold"]
    for f in todo[:PER_ROUND]:
        st = store.get("plan:" + f["key"]) or {}
        ask = prompt(f, rm, road, cards, holds, cfg["caps"], cfg["ends"], cfg["platforms"], cfg["works"], cfg["standing"], cfg.get("machines") or ())
        raw, model = api.model(ask)
        d = cfg["parse"](raw)
        tickets = d.get("tickets") if isinstance(d.get("tickets"), list) else None
        if tickets is None:                                  # no model answered, or not in the format: the finding stays and is asked again
            n = int(st.get("tries") or 0) + 1
            store.put("plan:" + f["key"], {"state": "failed" if n >= TRIES else "retry", "tries": 0 if n >= TRIES else n, "at": stamp(t)})
            events.append(store.audit("plan_failed", t, f.get("card"), source=f["source"], key=f["key"], note="模型没有给出合格的建议（第 %d 次）" % n))
            if n >= TRIES:
                problems.append("这条开单依据 %d 次都没整理成合格的建议，%d 小时后再试：%s" % (TRIES, RETRY_HOURS, f["evidence"][:60]))
            continue
        results, pending, refused, limited, again, cut_why = [], False, [], False, False, ""
        while True:
          for i, raw_tk in enumerate(tickets[:PER_FINDING]):
              tk, why = check(raw_tk, f, rm, cards, holds, cfg["caps"], cfg["ends"], cfg["platforms"], cfg["works"], cfg["squash"], cfg.get("doable"))
              key = "%s#%d" % (f["key"], i + 1)
              if not tk:
                  refused.append(why)
                  events.append(store.audit("ticket_rejected", t, f.get("card"), source=f["source"], key=key, note=why, title=str((raw_tk or {}).get("title") if isinstance(raw_tk, dict) else "")[:60]))
                  continue
              same = covered_by(tk, cards)
              if same:                                         # an open card already is this work: it gets the link and the finding, nothing new is opened
                  c = next(c for c in cards if c["id"] == same)
                  have = serves_of(c["metadata"])
                  add = [x for x in tk["criteria"] if x not in have]
                  if add:
                      api.set_meta(same, "roadmap.serves", json.dumps(have + add, ensure_ascii=False))
                      c["metadata"]["roadmap.serves"] = json.dumps(have + add, ensure_ascii=False)
                  if not store.get("linked:%s:%s" % (f["key"], same)):
                      api.comment(same, "%s这张卡同时承接：%s。依据：%s%s。不另开新卡。" % (cfg["core_tag"], tk["deliverable"], f["evidence"][:200], "（已登记验收指标 %s）" % "、".join(add) if add else ""),
                                  "plan-link-%s-%s" % (h8(f["key"]), same))
                      store.put("linked:%s:%s" % (f["key"], same), stamp(t))
                  events.append(store.audit("ticket_linked", t, same, source=f["source"], key=key, note="已有的卡能承接，没有新开", title=tk["title"][:60]))
                  results.append(same)
                  continue
              if (made >= PER_DAY or len(idle) + new >= BACKLOG) and not full:
                  if not is_mainline_ticket(tk, f, blocking_ids) or made >= MAINLINE_PER_DAY or len(idle) + new >= BACKLOG:
                      pending = limited = True
                      break
              if full and not is_asked_split(f, store) and (len(idle) + new >= BACKLOG or made >= (MAINLINE_PER_DAY if is_mainline_ticket(tk, f, blocking_ids) else PER_DAY)):
                  pending = limited = True
                  break
              card, why = open_card(api, tk, f, key, store, t, cfg["stages"](tk["caps"]), model)
              if not card:
                  pending = True
                  events.append(store.audit("ticket_failed", t, f.get("card"), source=f["source"], key=key, note=why, title=tk["title"][:60]))
                  continue
              made, new = made + 1, new + 1
              results.append(card)
              events.append(store.audit("ticket_created", t, card, source=f["source"], key=key, title=tk["title"][:60], milestone=tk["milestone"] or "support:" + tk["support"],
                                        criteria=tk["criteria"], parent=tk["parent"], note=f["evidence"][:120], model=model))
          if results or pending or again or not any(CUT_WORD in w for w in refused):
              break
          # every proposal asked for abilities no single machine has. The model is told so, once, and cuts the work by machine
          again = True
          raw, model = api.model(ask + "\n\n上一次的建议被程序退回，原因：%s。\n请照上面的机器登记表重写：每张卡要的能力必须是同一台机器全部具备的；"
                                 "要两台机器才能做完的事拆成两张卡，各写各的能力和交付；确实没有任何机器能做的那一部分，单独成卡并把出口写成 owner。" % "；".join(dict.fromkeys(refused))[:300])
          d = cfg["parse"](raw)
          tickets = d.get("tickets") if isinstance(d.get("tickets"), list) else []
          events.append(store.audit("plan_again", t, f.get("card"), source=f["source"], key=f["key"], note="；".join(dict.fromkeys(refused))[:160]))
          cut_why, refused = refused[0], []
        if limited:                                          # held by the limit, not by a fault: it keeps its place and costs it no try
            continue
        if pending:
            n = int(st.get("tries") or 0) + 1
            store.put("plan:" + f["key"], {"state": "failed" if n >= TRIES else "retry", "tries": 0 if n >= TRIES else n, "at": stamp(t), "cards": results})
            continue
        if not results:
            events.append(store.audit("ticket_none", t, f.get("card"), source=f["source"], key=f["key"], note=("；".join(dict.fromkeys(refused)) or str(d.get("none_reason") or "") or "没有给出建议")[:120]))
        cut = not results and again                                     # still no card after the second asking: not dropped, asked again later, and said
        if cut:
            problems.append("这条依据要的能力没有一台机器全有，重写一次后仍开不出卡，%d 小时后再试：%s｜%s" % (RETRY_HOURS, f.get("card") or "-", cut_why[:70]))
        store.put("plan:" + f["key"], {"state": "done" if results else "failed" if cut else "none", "at": stamp(t), "cards": results})
        if f["source"] == "req" and results:
            api.comment(cfg["root"], "%s这条需求已经落成工单：%s。程序会照路线图的优先级派出去。" % (cfg["core_tag"], "、".join(results)), "plan-req-" + h8(f["key"]))
        elif f["source"] == "req":
            api.comment(cfg["root"], "%s这条需求没有开出工单：%s。" % (cfg["core_tag"], ("；".join(dict.fromkeys(refused)) or str(d.get("none_reason") or "") or "模型没有给出可校验的建议，请写清要交付什么")[:200]),
                        "plan-req-" + h8(f["key"]))
    left = [dict(f, state=(store.get("plan:" + f["key"]) or {}).get("state") or "new") for f in waiting(found, cards, store, t)]
    return {"events": events, "waiting": left, "problems": problems, "found": len(found)}


NO_MACHINE = "没有哪台机器具备"            # how the core says that no machine at all has a capability (dispatch_shadow.stage_plan)
NAMED = re.compile(r"负责人|额度|已满|暂停|隔离|闲置满|不在线|没有哪台机器|重判")     # reasons that say who or what the card waits for


def landed(cards: list[dict], store, t: dt.datetime) -> list[dict]:
    """Cards the program opened that have gone nowhere: no run, no hand-out, and nothing that says what they wait for, half
    an hour after they were made. A card nobody can work on is a planning fault and is shown as one."""
    out = []
    for c in cards:
        p = plan_of(c["metadata"])
        made = parse_ts(p.get("at"))
        if not p or not made or (t - made).total_seconds() < 1800 or c["runs"] or c["active"] or store.held(c["id"]):
            continue
        lane, prop = c["label"]["actor"], c.get("proposal") or {}
        if prop.get("dep") or prop.get("held") or c.get("held"):
            continue                                         # waiting for another card, or under the owner's hold: a reason, not a fault
        why = prop.get("blocked") or "规则下没有合格的 agent"
        if lane in ("agent_build", "agent_qa") and not prop.get("agent") and not NAMED.search(why):
            out.append({"card": c["id"], "title": c["title"][:46], "why": why})
        elif lane == "unclear":
            out.append({"card": c["id"], "title": c["title"][:46], "why": "卡里信息不足，判不出下一步"})
    return out


MAINLINE_PER_DAY = 180
MAINLINE_MILESTONES = ("1.3", "1.5")
MAINLINE_SUPPORT = ("infra", "ops")


def is_mainline_finding(f: dict, blocking_ids: set[str] | frozenset = frozenset()) -> bool:
    """Whether a finding serves the critical mainline (1.3, 1.5, support:infra, support:ops) or unblocks a mainline blocker."""
    if f.get("source") == "tech" or f.get("support") == "special":
        return False
    if f.get("milestone") in MAINLINE_MILESTONES or f.get("support") in MAINLINE_SUPPORT:
        return True
    if any(str(cid).startswith(("1.3-", "1.5-")) for cid in (f.get("criteria") or ())):
        return True
    return (bool(f.get("blocking")) or f.get("card") in blocking_ids) and f.get("milestone") not in ("2.0", "LC")


def is_mainline_ticket(tk: dict, f: dict, blocking_ids: set[str] | frozenset = frozenset()) -> bool:
    """Whether a checked ticket serves the critical mainline rather than 2.0, LC, none or low-priority exploration."""
    if f.get("source") == "tech" or tk.get("support") == "special":
        return False
    if tk.get("milestone") in MAINLINE_MILESTONES or tk.get("support") in MAINLINE_SUPPORT:
        return True
    if any(str(cid).startswith(("1.3-", "1.5-")) for cid in (tk.get("criteria") or ())):
        return True
    return (bool(f.get("blocking")) or f.get("card") in blocking_ids) and tk.get("milestone") not in ("2.0", "LC")


def is_asked_split(f: dict, store) -> bool:
    """A structural split the dispatch core itself asked for on an existing card."""
    return bool(f["source"] in ("follow", "defect") and f.get("card") and store.get("struct:" + f["card"]))
