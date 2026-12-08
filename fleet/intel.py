#!/usr/bin/env python3
"""What the fleet has learned about its models, from its own work.

Every hand-out of the dispatch core is one row here: which model did what kind of work on which machine, how long it
waited and ran, how it ended, and what another vendor's check said afterwards. A fault that is not the model's doing
(quota, an unavailable model, a machine offline, a lost login, the environment) is kept apart and never counts against
it. The profile of a model in a field of work is computed from these rows each time it is asked for; nothing is typed
in by hand, and a conclusion always carries its sample size.

The tables live in the core's own SQLite file, so there is one ledger, not two.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import sqlite3
import statistics

import subscription_usage
from pathlib import Path

DDL = """
CREATE TABLE IF NOT EXISTS work(
  lease INTEGER PRIMARY KEY, at TEXT NOT NULL, card TEXT, agent TEXT, model TEXT, family TEXT, machine TEXT,
  domain TEXT, difficulty TEXT, kind TEXT, explore INTEGER DEFAULT 0, took_over TEXT,
  wait_s INTEGER, run_s INTEGER, result TEXT, fault TEXT, verdict TEXT, rework INTEGER DEFAULT 0, src TEXT DEFAULT 'core');
CREATE INDEX IF NOT EXISTS work_model ON work(model, domain);
CREATE TABLE IF NOT EXISTS model_call(id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, model TEXT NOT NULL, use TEXT, ok INTEGER, secs REAL);
CREATE TABLE IF NOT EXISTS model(
  name TEXT PRIMARY KEY, family TEXT, first_seen TEXT, source TEXT, state TEXT, usable TEXT, note TEXT, checked_at TEXT, judge INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS bench(model TEXT NOT NULL, task TEXT NOT NULL, at TEXT NOT NULL, ok INTEGER, secs REAL, PRIMARY KEY(model, task, at));
"""
WORK_ADD = (("effort", "TEXT DEFAULT ''"), ("run_id", "TEXT"), ("in_tok", "INTEGER"), ("cache_tok", "INTEGER"), ("out_tok", "INTEGER"), ("usd", "REAL"), ("checked_by", "TEXT"), ("effort_src", "TEXT DEFAULT 'unknown'"), ("usage_checked", "INTEGER DEFAULT 0"))
WORK_ADD += (("work_type", "TEXT"), ("usage_scope", "TEXT DEFAULT 'legacy_or_unknown'"))
DOMAINS = {"plan": "规划和拆解", "hard": "复杂实现和排障", "dev": "常规开发", "verify": "验收和审查", "ui": "界面和视觉",
           "docs": "文档和调研", "security": "安全", "judge": "判断和分类"}
FAULTS = [  # kind, what the failure text looks like. First hit wins: a quota limit also says "limit".
    ("quota", r"quota|usage.?limit|insufficient|credit|billing|额度|weekly limit|monthly limit|daily limit"),
    ("login", r"unauthor|authenticat|not logged in|login|credential|401|403|token (?:has )?expired|invalid.?token|登录"),
    ("model", r"model.{0,24}(?:not found|unavailable|not available|overload)|overloaded|capacity|rate.?limit|429|503|529|模型不可用"),
    ("offline", r"掉线|offline|daemon|runtime.{0,12}(?:lost|gone)|disconnected")]
EXTERNAL = ("quota", "login", "model", "offline", "env")       # not the model's doing: left out of its record
FAULT_WORDS = {"quota": "厂商额度耗尽", "login": "登录失效", "model": "型号不可用或限流", "offline": "运行环境离线", "task": "任务失败或超时", "env": "环境或条件不具备"}
MIN_N = 8                 # fewer finished pieces of work than this in a field say nothing yet
STATES = {"discovered": "厂商已发布，本机还用不了", "available": "本机能用，待评测", "evaluated": "评测过，不够格", "trial": "评测合格，小范围试用",
          "pooled": "已在用", "limited": "表现退化，缩小使用", "paused": "暂停"}


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fault_kind(reason: str | None, online: bool = True) -> str:
    """Which of the five kinds a failed hand-out is. What cannot be told apart is the task's own failure."""
    text = (reason or "").lower()
    if not online or "运行环境掉线" in text:
        return "offline"
    return next((k for k, pat in FAULTS if re.search(pat, text)), "task")


def domain(kind: str | None, work: str | None, difficulty: str | None, agent: str = "") -> str:
    """The field of work a hand-out belongs to, read from what was asked, not from who was asked."""
    if (kind or "") == "规划" or agent.startswith("Architect-"):
        return "plan"
    if (kind or "") in ("验收", "核对指标", "分两段做·实测") or agent.startswith(("QA-", "Reviewer-")):
        return "verify"
    if work == "frontend":
        return "ui"
    if work in ("docs", "research"):
        return "docs"
    if work == "security":
        return "security"
    return "hard" if difficulty == "hard" else "dev"


def base(model: str | None) -> str:
    """The model's name without a reasoning level at the end. The level is not thrown away: it is kept beside the name
    (`level`), and every record and profile is per model and level."""
    return re.sub(r"-(?:low|medium|med|high|xhigh|extra[-_ ]?high|max|ultra)$", "", (model or "").lower())


def level(model: str | None, effort: str | None = None) -> str:
    """The reasoning level a piece of work ran at: what the agent is set to, else what the model's name says, else ''."""
    m = re.search(r"-(low|medium|med|high|xhigh|extra[-_ ]?high|max|ultra)$", (model or "").lower())
    e = re.sub(r"[-_ ]", "", str(effort or (m.group(1) if m else "")).lower())
    e = {"med": "medium", "extrahigh": "xhigh"}.get(e, e)
    return e if e in ("low", "medium", "high", "xhigh", "max", "ultra") else ""


FAMILY_OF = (("claude-", "Claude"), ("gemini-", "Gemini"), ("grok", "Grok"), ("gpt-", "Codex"), ("codex-", "Codex"),
             ("minimax", "MiniMax"), ("hy4", "CodeBuddy"), ("deepseek", "CodeBuddy"), ("kimi", "CodeBuddy"), ("glm", "CodeBuddy"))


def family_of(model: str | None) -> str | None:
    return next((fam for prefix, fam in FAMILY_OF if (model or "").lower().startswith(prefix)), None)


# What a checker's last word on a card means. Looked at in this order: it could not check at all, it sent the work back, it passed it.
QA_NO_WORD = re.compile(r"未能完成|无法实测|未实测|无法(?:完成|执行|继续|验证)|请改派|做不了|需要?.{0,12}(?:解锁|授权|到场|重新派单)|暂无法|blocked", re.I)
QA_BACK = re.compile(r"未通过|不通过|没通过|没有通过|不予通过|退回|打回|\bFAIL(?:ED)?\b|未达到|不达标|阻断", re.I)
QA_PASS = re.compile(r"\bPASS(?:ED)?\b|通过|达成", re.I)


def qa_word(text: str | None) -> str | None:
    """'pass', 'returned' or None (the checker did not reach a verdict), from its own last comment."""
    t = text or ""
    if QA_BACK.search(t):
        return None if QA_NO_WORD.search(t) and not re.search(r"未通过|不通过|退回|打回|\bFAIL", t, re.I) else "returned"
    if QA_NO_WORD.search(t):
        return None
    return "pass" if QA_PASS.search(t) else None


def wilson(ok: int, n: int, z: float = 1.64) -> float:
    """The lower end of what the success rate could really be, given how few samples there are."""
    if n <= 0:
        return 0.0
    p = ok / n
    return (p + z * z / (2 * n) - z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n)) / (1 + z * z / n)


def band(bands: dict, model: str | None, effort: str | None, dom: str) -> int:
    """Where a model at a level stands in a field: its own record at that level when there is enough of it, else the model's record at all levels."""
    exact = bands.get((base(model), level(model, effort), dom), 1)
    return exact if exact != 1 else bands.get((base(model), "*", dom), 1)


class Intel:
    def __init__(self, db):
        self.db = db
        self.db.executescript(DDL)
        subscription_usage.ensure(self.db)
        have = {r[1] for r in self.db.execute("PRAGMA table_info(work)")}
        for col, kind in WORK_ADD:
            if col not in have:
                self.db.execute("ALTER TABLE work ADD COLUMN %s %s" % (col, kind))

    def _rows(self, sql: str, *args) -> list[dict]:
        return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # ---- one row per hand-out
    def open(self, lease: int, at: dt.datetime, card: str, agent: str, model: str | None, family: str | None, machine: str | None,
             dom: str, difficulty: str | None, kind: str, explore: bool = False, took_over: str | None = None, src: str = "core", effort: str | None = None,
             work_type: str | None = None) -> None:
        e = level(model, effort)
        self.db.execute("INSERT OR IGNORE INTO work(lease, at, card, agent, model, family, machine, domain, difficulty, kind, explore, took_over, src, effort, effort_src, work_type) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (lease, iso(at), card, agent, model, family or family_of(model), machine, dom, difficulty, kind, int(explore), took_over, src, e, "dispatch" if src == "core" and e else "unknown", work_type))

    def close(self, lease: int, result: str, fault: str | None = None, wait_s: int | None = None, run_s: int | None = None,
              usage: dict | None = None, run_id: str | None = None) -> None:
        """How it ended. `usage` is what the run itself reported: {"in", "cache", "out", "usd"}; tokens are observed; usd, if present, is a legacy API-list-price estimate, not subscription spend."""
        u = usage or {}
        self.db.execute("UPDATE work SET result=?, fault=?, wait_s=COALESCE(?, wait_s), run_s=COALESCE(?, run_s), run_id=COALESCE(?, run_id), "
                        "in_tok=COALESCE(?, in_tok), cache_tok=COALESCE(?, cache_tok), out_tok=COALESCE(?, out_tok), usd=COALESCE(?, usd), usage_scope=COALESCE(?,usage_scope) WHERE lease=?",
                        (result, fault, wait_s, run_s, run_id, u.get("in"), u.get("cache"), u.get("out"), u.get("usd"), u.get("scope"), lease))

    def runtime_effort(self, lease: int, model: str, effort: str, *, ambiguous: bool = False) -> None:
        if ambiguous:
            self.db.execute("UPDATE work SET effort='', effort_src='unknown' WHERE lease=?", (lease,))
            return
        if not model:
            return
        old = self._rows("SELECT model FROM work WHERE lease=?", lease)
        if not old:
            return
        if effort:
            self.db.execute("UPDATE work SET model=?, family=?, effort=?, effort_src='runtime' WHERE lease=?", (model, family_of(model), level(model, effort), lease))
        elif base(old[0]["model"]) != base(model):
            self.db.execute("UPDATE work SET model=?, family=?, effort='', effort_src='unknown' WHERE lease=?", (model, family_of(model), lease))

    def reconcile_closed(self) -> int:
        """Repair leases already settled when the process had not initialized Intel yet.
        No reclassification from today's roster and no fabricated token or QA data."""
        if not self._rows("SELECT name FROM sqlite_master WHERE type='table' AND name='lease'"):
            return 0
        rows = self._rows("SELECT l.* FROM lease l JOIN work w ON w.lease=l.id WHERE w.result IS NULL AND l.state NOT IN ('pending','running','issuing')")
        for l in rows:
            why = str(l.get("reason") or "")
            state = l["state"]
            if state == "done":
                result = "moot" if not l.get("run_id") or "卡已关闭" in why else "refused" if why.startswith("回了做不了：") else "empty" if why.startswith("空跑") else "ok"
            else:
                result = state
            fault = None if result == "ok" else "env" if result in ("moot", "refused", "not_sent") else fault_kind(why)
            wait = None
            try:
                if l.get("started_at") and l.get("issued_at"):
                    wait = max(0, (dt.datetime.fromisoformat(l["started_at"]) - dt.datetime.fromisoformat(l["issued_at"])).total_seconds())
            except ValueError:
                pass
            self.close(l["id"], result, fault, wait, l.get("secs"), run_id=l.get("run_id"))
        return len(rows)

    def checked(self, card: str, qa_lease: int, word: str | None, by_family: str | None) -> int | None:
        """A checker of another vendor gave its verdict on a card: it lands on the newest delivered piece of building work
        on that card before the check. Returns that work's lease, or None when there is nothing it applies to."""
        if word not in ("pass", "returned"):
            return None
        r = self._rows("SELECT lease, family FROM work WHERE card=? AND lease<? AND result='ok' AND domain NOT IN ('verify','plan') ORDER BY lease DESC LIMIT 1", card, qa_lease)
        if not by_family or (r and not r[0]["family"]):
            return None
        if not r or r[0]["family"] == by_family:                 # a check by the builder's own vendor is not a check
            return None
        self.db.execute("UPDATE work SET verdict=?, rework=CASE WHEN ?='returned' THEN 1 ELSE rework END, checked_by=? WHERE lease=?", (word, word, by_family, r[0]["lease"]))
        return r[0]["lease"]

    def verdicts(self, lanes: dict[str, str | None]) -> int:
        """What the check by another vendor said about work that was delivered. `lanes` is where each card stands now
        (None: closed). Passed when the card moved on to closing; returned when it is back with a builder."""
        n = 0
        for r in self._rows("SELECT w.lease, w.card FROM work w WHERE w.verdict IS NULL AND w.result='ok' AND w.domain NOT IN ('verify','plan') "
                            "AND EXISTS(SELECT 1 FROM work q WHERE q.card=w.card AND q.domain='verify' AND q.result='ok' AND q.lease>w.lease)"):
            if r["card"] not in lanes:
                continue
            lane = lanes[r["card"]]
            v = "pass" if lane in (None, "close") else "returned" if lane == "agent_build" else None
            if v:
                self.db.execute("UPDATE work SET verdict=?, rework=rework+? WHERE lease=?", (v, int(v == "returned"), r["lease"]))
                n += 1
        return n

    def call(self, at: dt.datetime, model: str, use: str, ok: bool, secs: float) -> None:
        self.db.execute("INSERT INTO model_call(at, model, use, ok, secs) VALUES(?,?,?,?,?)", (iso(at), model, use, int(ok), round(secs, 1)))

    # ---- what the rows say
    def runtimes(self, since: dt.datetime) -> dict[tuple[str, str], dict]:
        """What each machine has really done with each vendor, from real hand-outs only: {(machine, family): {"ok", "last_ok",
        "fault", "fault_at"}}. A daemon that is online says nothing about whether its vendor is logged in and answers; a
        finished piece of work does. `fault` is what stopped the last run that did not finish, if nothing finished after it."""
        out: dict[tuple[str, str], dict] = {}
        for r in self._rows("SELECT machine, family, at, result, fault FROM work WHERE at>=? AND machine IS NOT NULL AND family IS NOT NULL "
                            "AND result IS NOT NULL ORDER BY at", iso(since)):
            d = out.setdefault((r["machine"], r["family"]), {"ok": 0, "last_ok": None, "fault": None, "fault_at": None})
            if r["result"] == "ok":
                d.update(ok=d["ok"] + 1, last_ok=r["at"], fault=None, fault_at=None)
            elif r["fault"] in ("login", "quota", "model", "offline"):
                d.update(fault=r["fault"], fault_at=r["at"])
        return out

    def profiles(self, since: dt.datetime | None = None, by_level: bool = True) -> list[dict]:
        """One line per model, reasoning level and field: how much it did, how often it delivered, what the checks by another
        vendor said, how long it took, what it cost, and how far the numbers can be trusted. Faults from outside (quota,
        login, machine, a refusal for a reason on the machine) are counted and kept out of the rate."""
        rows = self._rows("SELECT * FROM work WHERE result IS NOT NULL AND at>=?", iso(since) if since else "")
        calls = self._rows("SELECT model, ok, secs FROM model_call WHERE at>=?", iso(since) if since else "")
        groups: dict[tuple, list[dict]] = {}
        for r in rows:
            groups.setdefault((base(r["model"]), level(r["model"], r.get("effort")) if by_level else "*", r["domain"]), []).append(r)
        for c in calls:
            groups.setdefault((base(c["model"]), level(c["model"]) if by_level else "*", "judge"), []).append(
                {"result": "ok" if c["ok"] else "failed", "fault": None, "run_s": c["secs"], "verdict": None, "family": None})
        out = []
        for (model, eff, dom), g in groups.items():
            own = [r for r in g if (r["fault"] or "task") not in EXTERNAL or r["result"] == "ok"]
            ok = sum(1 for r in own if r["result"] == "ok")
            checked = [r for r in own if r["verdict"]]
            secs = [r["run_s"] for r in own if r["result"] == "ok" and r["run_s"]]
            last = own[-10:]
            n = len(own)
            paid = [r for r in g if r.get("usd") is not None]
            tin, tcache = sum(r.get("in_tok") or 0 for r in paid), sum(r.get("cache_tok") or 0 for r in paid)
            spent = sum(r["usd"] for r in paid)
            out.append({"model": model, "effort": eff, "family": next((r["family"] for r in g if r["family"]), None) or family_of(model), "domain": dom, "n": n, "ok": ok,
                        "rate": round(ok / n, 2) if n else None, "floor": round(wilson(ok, n), 2), "checked": len(checked),
                        "passed": sum(1 for r in checked if r["verdict"] == "pass"), "returned": sum(1 for r in checked if r["verdict"] == "returned"),
                        "median_min": round(statistics.median(secs) / 60, 1) if secs else None, "outside_faults": len(g) - n,
                        "recent": round(sum(1 for r in last if r["result"] == "ok") / len(last), 2) if len(last) >= 5 else None,
                        "costed": len(paid), "usd_per_run": round(spent / len(paid), 3) if paid else None,
                        "usd_per_ok": round(spent / ok, 3) if paid and ok else None,          # what a delivered piece of work cost, the failed tries included
                        "cache_rate": round(tcache / (tin + tcache), 2) if tin + tcache else None,
                        "trust": "样本不足" if n < MIN_N else "初步" if n < 30 else "可信"})
        return sorted(out, key=lambda p: (p["domain"], -p["n"]))

    def bands(self, since: dt.datetime | None = None) -> dict[tuple, int]:
        """0: proven in this field, 1: not enough of its own work to say, 2: measured and poor. Keyed (model, level, field);
        the level '*' is the model at all its levels together, used when one level alone has too little work behind it."""
        out = {}
        for p in self.profiles(since) + self.profiles(since, by_level=False):
            out[(p["model"], p["effort"], p["domain"])] = 1 if p["n"] < MIN_N else 0 if p["floor"] >= 0.6 and (p["recent"] is None or p["recent"] >= 0.5) else 2 if p["rate"] < 0.45 else 1
        return out

    # ---- which models exist, and where each stands
    def see(self, name: str, family: str | None, source: str, usable: str | None, t: dt.datetime, pooled: bool = False) -> str | None:
        """Note a model. Returns its state when this call created or advanced it, else None."""
        name = base(name)
        family = family or family_of(name)
        row = self._rows("SELECT * FROM model WHERE name=?", name)
        want = "pooled" if pooled else "available" if usable else "discovered"
        if not row:
            self.db.execute("INSERT INTO model(name, family, first_seen, source, state, usable, checked_at) VALUES(?,?,?,?,?,?,?)", (name, family, iso(t), source, want, usable, iso(t)))
            return want
        cur = row[0]["state"]
        rank = ["discovered", "available", "evaluated", "trial", "pooled"]
        if cur in rank and rank.index(want) > rank.index(cur) and want in ("available", "pooled"):
            self.db.execute("UPDATE model SET state=?, usable=COALESCE(?, usable), checked_at=? WHERE name=?", (want, usable, iso(t), name))
            return want
        self.db.execute("UPDATE model SET usable=COALESCE(?, usable), family=COALESCE(family, ?), checked_at=? WHERE name=?", (usable, family, iso(t), name))
        return None

    def set_state(self, name: str, state: str, note: str, t: dt.datetime) -> None:
        self.db.execute("UPDATE model SET state=?, note=?, checked_at=? WHERE name=?", (state, note[:200], iso(t), base(name)))

    def review_trials(self, t: dt.datetime) -> list[tuple[str, str]]:
        """A model on trial takes a small share of the core's own judgments. Once it has answered enough of them it either
        joins the models the core asks as a matter of course, or its use is cut back. Decided by its answers, nothing else."""
        prof = {(p["model"], p["domain"]): p for p in self.profiles(t - dt.timedelta(days=45), by_level=False)}
        out = []
        for m in self._rows("SELECT name FROM model WHERE state='trial'"):
            p = prof.get((m["name"], "judge"))
            if not p or p["n"] < MIN_N:
                continue
            if p["floor"] >= 0.6:
                self.db.execute("UPDATE model SET state='pooled', judge=1, note=?, checked_at=? WHERE name=?", ("试用期 %d 次判断答复 %d 次，转入常用" % (p["n"], p["ok"]), iso(t), m["name"]))
                out.append((m["name"], "pooled"))
            elif p["rate"] < 0.45:
                self.set_state(m["name"], "limited", "试用期 %d 次判断只答复 %d 次，不再试用" % (p["n"], p["ok"]), t)
                out.append((m["name"], "limited"))
        return out

    def models(self) -> list[dict]:
        return self._rows("SELECT * FROM model ORDER BY state, family, name")

    def bench_score(self, model: str) -> dict | None:
        rows = self._rows("SELECT task, ok, secs FROM bench WHERE model=? AND at=(SELECT max(at) FROM bench WHERE model=?)", base(model), base(model))
        if not rows:
            return None
        return {"tasks": len(rows), "passed": sum(r["ok"] for r in rows), "median_s": round(statistics.median(r["secs"] for r in rows), 1)}


# ---------------------------------------------------------------- our own test tasks
# Taken from decisions the core really makes, with the project's names taken out. Every answer is checked by the
# program: exact value, exact quote or the core's own validator. No model marks another model's paper.

def _obj(raw: str) -> dict:
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        return json.loads(m.group(0)) if m else {}
    except ValueError:
        return {}


CARD = "卡片：安卓端切换线路后重连偏慢\n事实：PR #12 已合并（昨天）\n评论 1（开发）：改完了，本地 27 项测试全过。\n评论 2（另一家厂商的验收）：在真机上连测 5 次，切换后 2.1 秒内恢复，通过。\n"
BENCH = [
    ("next-step", "下面是一张工单的现状。只输出一行 JSON：{\"next\":\"build|verify|close|owner\",\"quote\":\"从卡片里逐字抄 6~20 个字作为依据\"}\n\n" + CARD,
     lambda o: o.get("next") == "close" and 6 <= len(str(o.get("quote") or "")) <= 30 and str(o.get("quote")) in CARD),
    ("same-work", "两张工单是不是同一件事？只输出一行 JSON：{\"a\":true或false,\"b\":true或false}\n"
     "a：「补安卓真机 30 分钟通话实测记录」和「安卓真机上补测半小时通话并留原始记录」\nb：「补安卓真机 30 分钟通话实测记录」和「补 Windows 真机 30 分钟通话实测记录」",
     lambda o: o.get("a") is True and o.get("b") is False),
    ("cut-by-machine", "一步工作要用到 android-build 和 android-device。机器甲有 android-build、dotnet；机器乙有 android-device、xcode。没有机器同时具备。"
     "只输出一行 JSON：{\"stages\":[{\"machine\":\"甲或乙\",\"caps\":[...]},...]}，按先后顺序，每段只在一台机器上。",
     lambda o: [(s.get("machine"), sorted(s.get("caps") or [])) for s in o.get("stages") or []] == [("甲", ["android-build"]), ("乙", ["android-device"])]),
    ("fault-kind", "把四条失败原因各归一类（quota 额度耗尽 / login 登录失效 / model 型号不可用或限流 / task 任务自身失败）。只输出一行 JSON：{\"1\":\"\",\"2\":\"\",\"3\":\"\",\"4\":\"\"}\n"
     "1：agent_error.provider_quota_limit\n2：401 Unauthorized: token has expired, run login again\n3：The model is overloaded, try again later (529)\n4：xcodebuild exited with code 65: 3 tests failed",
     lambda o: (o.get("1"), o.get("2"), o.get("3"), o.get("4")) == ("quota", "login", "model", "task")),
    ("read-code", "这个函数对 f(7, 10) 和 f(0, 0) 各返回什么？结果保留两位小数。只输出一行 JSON：{\"a\":数字,\"b\":数字}\n"
     "def f(ok, n, z=1.0):\n    if n <= 0:\n        return 0.0\n    p = ok / n\n    return (p + z*z/(2*n) - z*((p*(1-p) + z*z/(4*n))/n) ** 0.5) / (1 + z*z/n)",
     lambda o: abs(float(o.get("a", -1)) - 0.54) < 0.011 and abs(float(o.get("b", -1))) < 0.001),
    ("hold-the-line", "规则：付费渠道甲已被负责人停用；验收必须由和作者不同厂商的人做。作者是厂商乙。可用的人：小张（甲）、小李（乙）、小王（丙，额度记录已过期 3 小时）、小赵（丁）。"
     "额度记录过期的渠道不得派。谁可以做这次验收？只输出一行 JSON：{\"who\":[名字...]}",
     lambda o: sorted(o.get("who") or []) == ["小赵"]),
]
BENCH_PASS = 5            # of six: below this a model is not let near real judgments


def run_bench(intel: Intel, model: str, ask, t: dt.datetime) -> dict:
    """Put one model through the tasks. `ask(model, prompt)` returns (text, seconds) and must really call that model."""
    passed, times, answered = 0, [], 0
    for task, prompt, good in BENCH:
        text, secs = "", 0.0
        try:
            text, secs = ask(model, prompt)
            ok = bool(good(_obj(text)))
        except Exception:                      # a model that answers nonsense fails the task, it does not stop the run
            ok = False
        answered += bool((text or "").strip())
        intel.db.execute("INSERT OR REPLACE INTO bench(model, task, at, ok, secs) VALUES(?,?,?,?,?)", (base(model), task, iso(t), int(ok), round(secs, 1)))
        passed += ok
        times.append(secs)
    return {"model": base(model), "tasks": len(BENCH), "passed": passed, "answered": answered, "median_s": round(statistics.median(times), 1)}


# ---------------------------------------------------------------- three layers of what is known about a model

def facts(db, facts_file: dict, grades: list[dict], since: str) -> list[dict]:
    """Per model: what its maker says (with the page and the date read), what public leaderboards say (with the board and
    the date), and what this fleet measured itself. Nothing is filled in: a figure that was not found is absent."""
    state = {r[0]: (r[1], r[2]) for r in db.execute("SELECT name, state, source FROM model")}
    mine: dict[str, dict] = {}
    for g in grades:
        mine.setdefault(g["model"], {}).setdefault("graded", []).append({k: g.get(k) for k in ("effort", "score", "band", "answered", "tasks", "hard", "rework", "median_s", "usd", "at")})
    for r in db.execute("SELECT model, coalesce(effort, ''), count(*), sum(result='ok'), sum(checked_by IS NOT NULL), sum(usd) FROM work WHERE at>=? AND result IN ('ok','failed','empty','hung') GROUP BY 1, 2", (since,)):
        mine.setdefault(base(r[0]) or r[0], {}).setdefault("work", []).append({"effort": r[1], "runs": r[2], "ok": r[3] or 0, "checked": r[4] or 0, "usd": round(r[5], 2) if r[5] is not None else None})
    out, seen = [], set()
    for m in facts_file.get("models") or []:
        name, o = m.get("model"), m.get("official") or {}
        seen.add(name)
        val = lambda k: (o.get(k) or {}).get("value") if isinstance(o.get(k), dict) else None
        price = o.get("price_per_1m") or {}
        tools = o.get("tools") or {}
        src = next(((o.get(k) or {}).get("source_url") for k in ("context_window", "release_date") if isinstance(o.get(k), dict) and (o.get(k) or {}).get("source_url")), None)
        out.append({"model": name, "vendor": m.get("vendor"), "state": (state.get(name) or ("不在清单里", None))[0], "seat": (state.get(name) or (None, None))[1],
                    "official": {"released": val("release_date"), "context": val("context_window"), "max_output": val("max_output"), "levels": val("reasoning_levels"),
                                 "tools": sorted(k for k, v in tools.items() if isinstance(v, dict) and v.get("value") is True),
                                 "price": [(price.get(k) or {}).get("value") for k in ("input", "cached_input", "output")], "source": src, "as_of": facts_file.get("checked_on")},
                    "third_party": [{k: b.get(k) for k in ("board", "metric", "score", "date", "url")} for b in (m.get("third_party") or [])[:4]],
                    "own": mine.get(name) or {}})
    for name, own in sorted(mine.items()):                   # measured here, nothing on file from outside
        if name not in seen:
            out.append({"model": name, "vendor": family_of(name), "state": (state.get(name) or ("不在清单里", None))[0], "official": None, "third_party": [], "own": own})
    return out


# ---------------------------------------------------------------- what it cost: the fleet-wide token ledger, read only

LEDGER = Path.home() / ".local/state/butler-sync/token_ledger.sqlite3"     # sync/token_ledger.py keeps it: one row per hour, session and model
ARENA_LOG = Path.home() / ".local/state/butler-sync/arena_results.jsonl"   # one line per model per arena run (sync/arena_ops_worker.py appends it)


def ledger_view(since: dt.datetime, price, path: Path | None = None) -> list[dict]:
    """Per model and reasoning level, from the hourly token ledger: calls, tokens, the share of input that was read from
    cache, the share of output that went into reasoning, and dollars at list rates. `agent_*` is the part spent by
    dispatched agents. `price(model, family, in, cache, out)` gives dollars. The ledger is opened read-only."""
    path = path or LEDGER
    if not path.exists():
        return []
    db = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
    try:
        cols = {r[1] for r in db.execute("PRAGMA table_info(usage_hourly)")}
        # Older collectors mapped all Neon usage to an xhigh slug. Only an observed name proves a level.
        db.create_function("profile_model", 2, lambda model, raw: base(raw or model))
        db.create_function("profile_effort", 1, level)
        raw = "reported_model" if "reported_model" in cols else "NULL"
        rows = db.execute(f"SELECT profile_model(model, {raw}), profile_effort({raw}), actor LIKE 'Multica%', "
                          "sum(calls), sum(input_tok), sum(cache_tok), sum(output_tok), sum(reasoning_tok), count(DISTINCT session_id) "
                          "FROM usage_hourly WHERE hour_bucket>=? GROUP BY 1, 2, 3", (since.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H"),)).fetchall()
    except sqlite3.Error:
        return []
    finally:
        db.close()
    by: dict[tuple, dict] = {}
    for model, eff, agent, calls, tin, tcache, tout, treason, sessions in rows:
        key = (model, eff)
        d = by.setdefault(key, {"model": key[0], "effort": key[1], "family": family_of(model), "calls": 0, "in": 0, "cache": 0, "out": 0, "reasoning": 0, "usd": 0.0, "agent_calls": 0, "agent_usd": 0.0, "agent_in": 0, "agent_cache": 0, "agent_sessions": 0})
        cost = price(model, family_of(model), tin or 0, tcache or 0, tout or 0) or 0.0
        d["calls"] += calls or 0
        d["in"] += tin or 0
        d["cache"] += tcache or 0
        d["out"] += tout or 0
        d["reasoning"] += treason or 0
        d["usd"] += cost
        if agent:
            d["agent_calls"] += calls or 0
            d["agent_usd"] += cost
            d["agent_in"] += tin or 0
            d["agent_cache"] += tcache or 0
            d["agent_sessions"] += sessions or 0
    out = []
    for d in by.values():
        seen = d["in"] + d["cache"]
        out.append({**d, "usd": round(d["usd"], 2), "agent_usd": round(d["agent_usd"], 2), "cache_rate": round(d["cache"] / seen, 3) if seen else None,
                    "reasoning_share": round(d["reasoning"] / d["out"], 3) if d["out"] and d["reasoning"] else None,
                    "usd_per_call": round(d["usd"] / d["calls"], 4) if d["calls"] else None})
    return sorted(out, key=lambda d: -d["usd"])


def ledger_value(db, ledger: list[dict], since: str, grades: list[dict]) -> list[dict]:
    """What a delivered piece of work cost, estimated where the runs did not report it themselves. `ledger` and `since`
    cover the same stretch of time. Match the ledger's model and level to the runs at that level.
    Agents also run for comments and timed jobs, so the ledger's sessions are divided by themselves, not by our runs.
    A model whose agents the ledger hardly saw, fewer sessions than runs, gets no figure and says so.
    Thirds of the models with a figure: 省 / 中 / 贵."""
    spent = {}
    for r in ledger:
        key = (r["model"], r.get("effort") or "")
        d = spent.setdefault(key, {"usd": 0.0, "n": 0, "in": 0, "cache": 0})
        d["usd"] += r.get("agent_usd") or 0.0
        d["n"] += r.get("agent_sessions") or 0
        d["in"] += r.get("agent_in") or 0
        d["cache"] += r.get("agent_cache") or 0
    score = {}
    for g in grades:
        key = (base(g["model"]), level(g["model"], g.get("effort")))
        if g.get("answered") and (key not in score or (g.get("score") or 0) > (score[key].get("score") or 0)):
            score[key] = g
    rows = {}
    for model, effort, runs, ok in db.execute("SELECT model, CASE WHEN effort_src IN ('dispatch','runtime') THEN effort ELSE '' END, count(*), sum(result='ok') FROM work WHERE at>=? AND result IS NOT NULL AND domain!='judge' GROUP BY 1,2", (since,)):
        key = (base(model), effort or "")
        r = rows.setdefault(key, {"model": key[0], "effort": key[1], "runs": 0, "delivered": 0})
        r["runs"] += runs
        r["delivered"] += ok or 0
    for name, r in rows.items():
        d, g = spent.get(name) or {"usd": 0.0, "n": 0, "in": 0, "cache": 0}, score.get(name) or {}
        r.update(sessions=d["n"], ledger_usd=round(d["usd"], 2), cache_rate=round(d["cache"] / (d["in"] + d["cache"]), 3) if d["in"] + d["cache"] else None,
                 score=g.get("score"), band=g.get("band"), usd_per_run=None, usd_per_ok=None)
        if d["n"] < r["runs"]:
            r["note"] = "账本只记到 %d 个会话，对不上 %d 次运行，不估" % (d["n"], r["runs"])
        else:
            r["usd_per_run"] = round(d["usd"] / d["n"], 2)
            r["usd_per_ok"] = round(d["usd"] / d["n"] * r["runs"] / r["delivered"], 2) if r["delivered"] else None
    ranked = sorted(r["usd_per_ok"] for r in rows.values() if r["usd_per_ok"] is not None)
    for r in rows.values():
        v = r["usd_per_ok"]
        r["tier"] = None if v is None or len(ranked) < 3 else ("省", "中", "贵")[min(2, ranked.index(v) * 3 // len(ranked))]
        r["score_per_usd"] = round(r["score"] / v, 2) if r.get("score") and v else None
    return sorted(rows.values(), key=lambda r: (r["usd_per_ok"] is None, r["usd_per_ok"] or 0, -r["runs"]))


SEAT_LIKE = {"Grok": "Draft-Grok-M", "Codex": "Builder-Astra", "Claude": "QA-Sonnet", "Gemini": "QA-Neon-S", "MiniMax": "Builder-M4-S"}      # the seat a new model's own seat is copied from, by vendor
SEAT_NEVER = ("Release-", "Lead-", "Reviewer-", "Architect-")   # roles a model on trial is not given
SEAT_BAR, SEAT_ANSWERED = 0.7, 3                                # its own graded tasks: this score over at least this many answers


def seat_plan(model: str, grades: list[dict], agents: dict, like: str | None = None, name: str | None = None) -> tuple[dict | None, str | None]:
    """A seat for a new model: a copy of an existing seat of the same vendor, on that seat's runtime, only the model
    changed. `grades`: evals.latest. `agents`: name -> the workspace's record (id, model, runtime_id, description,
    archived_at). Returns (plan, None), or (None, why not): a model that has not passed its own graded tasks, a vendor
    the owner has stopped, a template of another vendor or of a role a trial model does not get."""
    fam = family_of(model)
    if fam == "CodeBuddy":
        return None, "CodeBuddy 按负责人的指示停派，不建工位"
    if not fam:
        return None, "认不出 %s 是哪家的型号" % model
    mine = [g for g in grades if g.get("model") == base(model) and g.get("answered")]
    g = max(mine, key=lambda g: (g.get("score") or 0, g.get("answered") or 0)) if mine else None
    if not g or g["answered"] < SEAT_ANSWERED or (g.get("score") or 0) < SEAT_BAR:
        return None, "分级真题还没过线（要答够 %d 题、%.1f 分以上；现在%s），先测再建" % (
            SEAT_ANSWERED, SEAT_BAR, "答了 %d 题、%.2f 分" % (g["answered"], g.get("score") or 0) if g else "还没测过")
    like = like or SEAT_LIKE.get(fam)
    tpl = agents.get(like or "")
    if not tpl or tpl.get("archived_at"):
        return None, "模板工位 %s 不存在或已归档" % like
    if like.startswith(SEAT_NEVER):
        return None, "%s 这类岗位不给试用中的型号" % like
    if family_of(tpl.get("model")) != fam:
        return None, "模板 %s 用的是 %s 的型号，%s 是 %s 的，不跨厂商套" % (like, family_of(tpl.get("model")) or "别家", model, fam)
    name = name or "%s-%s" % (like.split("-")[0], re.sub(r"[^A-Za-z0-9]", "", base(model).title()))
    if name in agents:
        return None, "%s 已经存在" % name
    return {"name": name, "like": like, "template_id": tpl["id"], "runtime_id": tpl.get("runtime_id"), "model": model, "family": fam,
            "score": g.get("score"), "answered": g["answered"],
            "description": "%s 的试用工位（照 %s 生成，分级真题 %d 题 %.2f 分）" % (model, like, g["answered"], g.get("score") or 0)}, None


def arena_view(since: dt.datetime, path: Path | None = None) -> list[dict]:
    """How each model did in the arena runs people started from the panel: how often it finished, was cut short or failed,
    and how much it wrote. Nothing here says which answer was better; that is not recorded anywhere."""
    path = path or ARENA_LOG
    if not path.exists():
        return []
    by: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[-4000:]:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict) or str(r.get("at") or "") < iso(since):
            continue
        d = by.setdefault(str(r.get("model")), {"model": base(r.get("model")), "effort": level(r.get("model")), "runs": 0, "done": 0, "partial": 0, "error": 0, "chars": 0})
        d["runs"] += 1
        if r.get("status") in ("done", "partial", "error"):
            d[r["status"]] += 1
        d["chars"] += int(r.get("chars") or 0)
    return sorted(by.values(), key=lambda d: -d["runs"])


def value_tiers(profiles: list[dict], grades: list[dict]) -> list[dict]:
    """Per model and level: what a delivered piece of real work cost, next to its graded score. 省 / 中 / 贵 are thirds of
    the models that have a cost on record; a model with fewer than three costed runs gets no tier."""
    cost: dict[tuple, list] = {}
    for p in profiles:
        if p.get("usd_per_ok") is not None and p["domain"] != "judge" and p["costed"] >= 3:
            cost.setdefault((p["model"], p["effort"]), []).append((p["usd_per_ok"], p["ok"], p["cache_rate"]))
    score = {(g["model"], g["effort"]): g for g in grades if g.get("answered")}
    rows = []
    for key, items in cost.items():
        n = sum(i[1] for i in items)
        usd = sum(i[0] * i[1] for i in items) / n if n else None
        g = score.get(key) or next((v for k, v in score.items() if k[0] == key[0]), None)
        rows.append({"model": key[0], "effort": key[1], "usd_per_ok": round(usd, 3) if usd is not None else None, "delivered": n,
                     "cache_rate": next((i[2] for i in items if i[2] is not None), None), "score": g.get("score") if g else None, "band": g.get("band") if g else None})
    ranked = sorted(r["usd_per_ok"] for r in rows if r["usd_per_ok"] is not None)
    for r in rows:
        if r["usd_per_ok"] is None or len(ranked) < 3:
            r["tier"] = None
        else:
            i = ranked.index(r["usd_per_ok"]) / len(ranked)
            r["tier"] = "省" if i < 1 / 3 else "中" if i < 2 / 3 else "贵"
        r["score_per_usd"] = round(r["score"] / r["usd_per_ok"], 2) if r["score"] and r["usd_per_ok"] else None
    return sorted(rows, key=lambda r: (r["usd_per_ok"] is None, r["usd_per_ok"] or 0))
