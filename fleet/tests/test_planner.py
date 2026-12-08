#!/usr/bin/env python3
"""Planning inside the core: what should exist and does not is found and opened by the program; the same finding never opens
a second card; no agent and no single model is needed; what a card serves is read from its metadata.
Run: python3 -m unittest discover -s fleet/tests   (no network, no Multica)"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("DISPATCH_SHADOW_STATE", tempfile.mkdtemp(prefix="plan-test-"))
os.environ.setdefault("DISPATCH_SHADOW_OUT", os.environ["DISPATCH_SHADOW_STATE"])
os.environ.setdefault("MULTICA_WORKSPACE_ID", "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ci_watch  # noqa: E402
import core_store  # noqa: E402
import dispatch_shadow as core  # noqa: E402
import planner  # noqa: E402
import roadmap as rmap  # noqa: E402

T0 = dt.datetime(2026, 12, 6, 12, 0, tzinfo=dt.timezone.utc)
RM = {"v": 1, "goal": "g", "source": "", "directives": [], "milestones": [
    {"key": "1.5", "name": "1.5 四端统一", "due": "2026-12-08", "gate": ["TON-2317"], "roots": [], "cards": [], "title_re": None, "after": None, "keep": None, "project": None,
     "criteria": [{"id": "1.5-E8", "text": "四端各做一次升级再回滚，数据不丢", "evidence": "四端的升级回滚记录"},
                  {"id": "1.5-E9", "text": "冻结提交上四端 pre_pr_check 全过", "evidence": "四端的运行记录"},
                  {"id": "1.5-E10", "text": "四端同一份配置导入后节点列表一致", "evidence": "四端截图"}]},
    {"key": "2.0", "name": "2.0 成熟完整", "due": "2026-12-12", "gate": ["TON-2318"], "roots": [], "cards": [], "title_re": None, "after": None, "keep": None, "project": None,
     "criteria": [{"id": "2.0-2", "text": "切门断声不超过 3 秒", "evidence": "实测记录"}, {"id": "2.0-2a", "text": "一周无人值守", "evidence": "演练记录"}]},
    {"key": "LC", "name": "StudyApp", "due": None, "gate": [], "roots": [], "cards": [], "title_re": None, "after": "2.0", "keep": None, "project": "StudyApp",
     "criteria": [{"id": "LC-1", "text": "第一版能跑", "evidence": "x"}]}]}
ROSTER = {"agents": {"QA-Neon-S": {"id": "q1", "vendor": "antigravity", "machine": "studio", "online": True, "max": 1, "model": "gemini-4-neon", "busy": False},
                     "Builder-Astra": {"id": "b1", "vendor": "codex", "machine": "winbox", "online": True, "max": 1, "model": "gpt-6.2-astra", "busy": False}}}
D1 = {"id": "D1", "effect": "hold", "text": "前端目前不用再迭代，别的照常", "scope": "界面视觉、布局、设计语言的迭代"}


def card(cid, title="t", milestone="1.5", actor="agent_build", **kw):
    c = {"id": cid, "uuid": "u-" + cid, "title": title, "status": "in_progress", "metadata": {}, "comments": [], "label": {"actor": actor}, "milestone": milestone, "parent_id": "TON-2317",
         "open_children": [], "runs": [], "active": [], "proposal": None}
    c.update(kw)
    return c


def road(cards, directives=()):
    uni = [{"id": c["id"], "title": c["title"], "status": c["status"], "milestone": c["milestone"], "lane": c["label"]["actor"], "needs": "none", "idle_hours": 1.0,
            "running": False, "blocking": [], "closed_at": None, "serves": rmap.serves(c["metadata"])} for c in cards]
    uni += [{"id": g, "title": g, "status": "in_progress", "milestone": k, "lane": "parent", "needs": "none", "idle_hours": 1.0, "running": False, "blocking": [], "closed_at": None, "serves": []}
            for g, k in (("TON-2317", "1.5"), ("TON-2318", "2.0")) if g not in {c["id"] for c in cards}]
    ms = rmap.assess(RM, uni, T0)
    return {"goal": "g", "milestones": ms, "directives": list(directives), "current": (rmap.current(ms) or {}).get("key"), "orphans": [], "support": []}


def ticket(**kw):
    t = {"title": "四端各做一次升级再回滚并留记录", "milestone": "1.5", "criteria": ["1.5-E10"], "end": "other", "platform": "any", "deliverable": "四端升级回滚记录贴在卡上",
         "accept": ["四端各有一条升级后回滚成功的记录，含版本号和数据校验结果"], "deps": [], "parent": "", "work": "verify", "difficulty": "normal", "caps": [], "exits": ["agent"],
         "risk": "normal", "covered_by": "", "quote": "现在没有任何工单承接"}
    t.update(kw)
    return t


def answer(*tickets, none_reason=""):
    return json.dumps({"tickets": list(tickets), "none_reason": none_reason}, ensure_ascii=False)


class FakeApi:
    """The platform and the models, in memory. Counts what was asked of it."""

    def __init__(self, answers=()):
        self.answers, self.cards, self.asked, self.comments, self.n, self.meta_down = list(answers), {}, [], [], 9000, False

    def model(self, prompt):
        self.asked.append(prompt)
        a = self.answers.pop(0) if self.answers else ""
        return (a, "fake-model") if a else ("", "")

    def search(self, word):
        return [i for i, c in self.cards.items() if word in c["desc"]]

    def create(self, tk, desc):
        self.n += 1
        self.cards["TON-%d" % self.n] = {"title": tk["title"], "desc": desc, "parent": tk["parent"], "deps": tk["deps"], "metadata": {}}
        return "TON-%d" % self.n

    def set_meta(self, cid, k, v):
        if self.meta_down:
            return False
        self.cards.setdefault(cid, {"metadata": {}, "parent": None, "desc": ""})["metadata"][k] = v
        return True

    def set_parent(self, cid, parent):
        self.cards[cid]["parent"] = parent
        return True

    def get(self, cid):
        c = self.cards.get(cid)
        return {"id": cid, "status": "todo", "metadata": dict(c["metadata"]), "parent": c["parent"]} if c else {}

    def comment(self, cid, body, key):
        self.comments.append((cid, body))
        return True


def cfg(**kw):
    d = {"core_tag": core.CORE_TAG, "root": rmap.ROOT, "dry": False, "live": True, "caps": core.CAPS, "ends": core.ENDS, "platforms": core.PLATFORMS, "works": list(core.WORK_ROLE),
         "standing": core.STANDING_RULES, "parse": core.parse_obj, "squash": core.squash, "stages": lambda caps: [], "models": ["fake-model"], "since": None}
    d.update(kw)
    return d


def run(api, cards, store, t=T0, gone=(), ci=None, directives=(), **kw):
    return planner.plan_round(api, RM, road(cards, directives), cards, list(gone), ci or {}, ROSTER, store, t, cfg(**kw))


def carried():
    """E8 and E9 have their cards (named loosely, linked by metadata); E10 has none."""
    return [card("TON-2546", "1.5 E8a Mac 和 iOS：升级再回滚", metadata={"roadmap.serves": '["1.5-E8"]'}),
            card("TON-2548", "1.5 E9 四端在冻结提交上完整跑 pre_pr_check", metadata={"roadmap.serves": '["1.5-E9"]'})]


class LinksAreStructured(unittest.TestCase):
    def test_a_loosely_written_title_is_read_once_to_fill_in_the_metadata(self):
        self.assertEqual(planner.loose_ids("1.5 E8a Mac 和 iOS：升级再回滚", RM), ["1.5-E8"])
        self.assertEqual(planner.loose_ids("1.5 E9 四端在冻结提交上完整跑 pre_pr_check", RM), ["1.5-E9"])
        self.assertEqual(planner.loose_ids("1.5-E10 配置导入一致", RM), ["1.5-E10"])                  # E1 does not swallow E10
        self.assertEqual(planner.loose_ids("2.0-2a 一周无人值守演练", RM), ["2.0-2a"])                # and 2.0-2 does not shadow 2.0-2a
        self.assertEqual(planner.loose_ids("把上周的排查结论整理成文档，顺带核对一下 1.5-E9 的证据", RM), [])   # a mention further on is not a link

    def test_backfill_leaves_a_card_that_already_says_what_it_serves(self):
        rows = [{"id": "TON-2546", "title": "1.5 E8a Mac 和 iOS", "metadata": {}}, {"id": "TON-1", "title": "1.5 E9 另一件事", "metadata": {"roadmap.serves": "[]"}}]
        self.assertEqual(planner.backfill_links(RM, rows), [("TON-2546", ["1.5-E8"])])
        self.assertEqual(rmap.serves(rows[0]["metadata"]), ["1.5-E8"])

    def test_the_roadmap_counts_a_criterion_from_metadata_and_a_cancelled_card_carries_nothing(self):
        cards = carried() + [card("TON-9", "配置导入", status="cancelled", metadata={"roadmap.serves": '["1.5-E10"]'})]
        crit = {x["id"]: x for x in road(cards)["milestones"][0]["criteria"]}
        self.assertEqual((crit["1.5-E8"]["state"], crit["1.5-E8"]["cards"]), ("在做", ["TON-2546"]))
        self.assertEqual(crit["1.5-E10"]["state"], "没有工单承接")

    def test_a_card_belongs_where_its_criterion_does_and_supporting_work_is_not_an_orphan(self):
        self.assertEqual(rmap.milestone_of({"id": "X", "title": "t", "metadata": {"roadmap.serves": '["2.0-2a"]'}}, RM, {}), ("2.0", "承接的验收指标"))
        self.assertEqual(rmap.milestone_of({"id": "X", "title": "t", "metadata": {"roadmap.support": "infra"}}, RM, {}), (None, "支持性工作"))
        self.assertEqual(rmap.support_of({"metadata": {}, "label": {"serves": "support:ops"}}), "ops")
        state = {"roadmap_tree": {"key": ",".join([rmap.ROOT, "TON-2317", "TON-2318"]), "at": core.stamp(T0), "rows": []}}
        cs = [dict(card("TON-2505", "自托管 CI 机器池", metadata={"roadmap.support": "infra"}), idle_hours=1.0, blocked_by=[], label={"actor": "agent_build"}),
              dict(card("TON-7", "没人知道是干什么的"), idle_hours=1.0, blocked_by=[], label={"actor": "agent_build"})]
        out = core.roadmap_round(RM, cs, state, T0)
        self.assertEqual(([x["id"] for x in out["support"]], [x["id"] for x in out["orphans"]]), (["TON-2505"], []))   # TON-7 hangs under the 1.5 sign-off card
        self.assertEqual(cs[0]["support"], "infra")


class WhatNeedsACard(unittest.TestCase):
    def setUp(self):
        self.s = core_store.Store(":memory:")

    def found(self, cards, **kw):
        return planner.findings(road(cards, kw.pop("directives", ())), RM, cards, kw.pop("gone", []), kw.pop("ci", {}), ROSTER, self.s, T0, core.CORE_TAG, rmap.ROOT, kw.pop("since", None))

    def test_a_criterion_nobody_carries_is_found_and_a_later_version_is_not_opened_early(self):
        f = self.found(carried())
        self.assertEqual([x["key"] for x in f], ["gap:1.5-E10", "gap:2.0-2", "gap:2.0-2a"])            # the next version is prepared; LC waits for 2.0
        self.assertEqual((f[0]["milestone"], f[0]["criteria"], f[0]["parent"]), ("1.5", ["1.5-E10"], "TON-2317"))

    def test_a_criterion_that_qa_found_short_is_found_again_with_what_is_missing(self):
        cards = [card("TON-2546", status="done", metadata={"roadmap.serves": '["1.5-E8"]'})]
        self.assertNotIn("1.5-E8", " ".join(x["key"] for x in self.found(cards)))                       # closed, not yet checked: QA is asked first (verify_criteria)
        self.s.put("critgap:1.5-E8", "Windows 端没有回滚记录")
        f = [x for x in self.found(cards) if x["key"].startswith("gap:1.5-E8:")]
        self.assertIn("Windows 端没有回滚记录", f[0]["text"])

    def test_fixed_lines_from_agents_and_the_owner_are_findings_and_the_instruction_itself_is_not(self):
        c = card("TON-50", "安卓地图渲染减负", comments=[
            {"by": "QA-Neon-S", "at": "2026-12-06T11:00", "text": "验收未通过。【缺陷】平板上缩放到 18 级时闪退｜证据：logcat 里 SIGSEGV，附件 crash.txt"},
            {"by": "Builder-Astra", "at": "2026-12-06T11:10", "text": "…", "marks": ["【后续】iOS 端同一处瓦片缓存也要加上限｜依据：iOS 用的是同一份缓存代码 MapTileCache.swift"]},
            {"by": "负责人账号", "at": "2026-12-06T11:20", "text": core.CORE_TAG + "请接着做。范围之外的缺陷或后续工作不要自己开卡，另起一行写「【缺陷】现象｜证据：…」或「【后续】事项｜依据：…」"},
            {"by": "路人", "at": "2026-12-06T11:30", "text": "【缺陷】不是团队成员写的这一行不算数｜证据：随便写的"}])
        f = [x for x in self.found(carried() + [c]) if x["source"] in ("defect", "follow")]
        self.assertEqual([(x["source"], x["card"], x["parent"]) for x in f], [("defect", "TON-50", "TON-2317"), ("follow", "TON-50", "TON-2317")])
        self.assertEqual(self.found(carried() + [c], since="2026-12-06T11:05:00Z")[0]["source"], "follow")       # written before planning went live: history, not a request

    def test_defect_dedup_key_omits_source_card_id_and_merges_same_fingerprint(self):
        line = "【缺陷】deploy/prod/test_admin.py 不兼容 Python 3.9｜证据：CI 在 Python 3.9 上报 TypeError"
        follow = "【后续】补齐 Python 3.9 兼容回归测试｜依据：同一处兼容问题"
        other_defect = "【缺陷】deploy/prod/test_admin.py 缺少超时设置｜证据：请求偶发卡住"
        c1 = card("TON-2734", "来源卡 A", comments=[{"by": "QA-Neon-S", "at": "2026-12-06T11:00", "text": line + "\n" + follow}])
        c2 = card("TON-2741", "来源卡 B", comments=[{"by": "Builder-Astra", "at": "2026-12-06T11:10", "text": line + "  \n" + follow + "\n" + other_defect}])
        f1 = [x for x in self.found([c1]) if x["source"] == "defect"]
        f2 = [x for x in self.found([c2]) if x["source"] == "defect"]
        expected_fp = planner.h8("deploy/prod/test_admin.py 不兼容 Python 3.9" + "CI 在 Python 3.9 上报 TypeError")
        self.assertEqual(f1[0]["key"], "defect:" + expected_fp)
        self.assertEqual(f2[0]["key"], f1[0]["key"])
        self.assertNotIn("TON-2734", f1[0]["key"])
        self.assertNotIn("TON-2741", f2[0]["key"])
        self.assertNotEqual(f2[1]["key"], f2[0]["key"])
        follows = [x for x in self.found([c1, c2]) if x["source"] == "follow"]
        self.assertEqual(len(follows), 2)
        self.assertNotEqual(follows[0]["key"], follows[1]["key"])
        self.assertIn("TON-2734", follows[0]["key"])
        self.assertIn("TON-2741", follows[1]["key"])

    def test_the_owners_sentence_on_the_roadmap_card_is_a_requirement(self):
        root = card(rmap.ROOT, "路线图", actor="parent", comments=[{"by": "负责人账号", "at": "2026-12-06T11:00", "text": "新需求：Windows 端加一个一键导出诊断包的入口"},
                                                                 {"by": "QA-Neon-S", "at": "2026-12-06T11:01", "text": "新需求：agent 不能替负责人提需求"}])
        f = [x for x in self.found(carried() + [root]) if x["source"] == "req"]
        self.assertEqual((len(f), f[0]["milestone"]), (1, "1.5"))

    def test_a_closed_card_is_only_looked_at_when_it_names_something_left(self):
        gone = [{"id": "TON-60", "title": "总控升级脚本", "desc": "", "comments": [{"by": "QA-Neon-S", "at": "x", "text": "验收通过，PR 已合并。"}], "milestone": "1.5", "parent": "TON-2317"},
                {"id": "TON-61", "title": "节点探活", "desc": "", "comments": [{"by": "Builder-Astra", "at": "x", "text": "已合并。还需补一条 Windows 端的回归用例，这张卡没做。"}], "milestone": "1.5", "parent": "TON-2317"}]
        self.assertEqual([x["key"] for x in self.found(carried(), gone=gone) if x["source"] == "follow"], ["follow:done:TON-61"])

    def test_defect_first_seen_at_closure_of_an_auto_follow_card(self):
        defect = "【缺陷】重启后设置项丢失｜证据：本地离线检查"
        follow = "【后续】补充离线场景验证｜依据：本地离线检查"
        comment = {"by": "QA-Neon-S", "at": "2026-12-06T11:10", "text": "验收记录", "marks": [follow, defect]}
        md = {"plan": '{"source":"follow"}', "roadmap.serves": '["1.5-E8"]'}
        c = card("TON-50", metadata=md, comments=[comment])
        opened = [f for f in self.found([c]) if f["card"] == c["id"]]
        closed = {"id": c["id"], "title": c["title"], "metadata": md, "parent": c["parent_id"],
                  "milestone": c["milestone"], "comments": [comment]}
        found = [f for f in self.found([], gone=[closed]) if f["card"] == c["id"]]
        self.assertEqual([f["source"] for f in found], ["defect"])
        self.assertEqual(found, opened)
        self.assertFalse(any(f["card"] == c["id"] for f in self.found([], gone=[closed], since="2026-12-06T12:00")))

    def test_late_defect_on_cached_closed_follow_card_survives_newer_replies(self):
        state = {"cards": {"TON-50": {"parent_id": "TON-2317"}}}
        roster = dict(ROSTER, by_id={"qa": "QA-Neon-S"})
        issue = {"title": "离线检查", "status": "done", "metadata": {"plan": {"source": "follow"}}}
        with patch.object(core, "mq", side_effect=[issue, []]):
            gone = core.gone_cards([], roster, state, T0)
        self.assertEqual(gone[0]["comments"], [])
        comments = [{"author_id": "qa", "content": line, "created_at": core.stamp(T0 + dt.timedelta(minutes=i))}
                    for i, line in enumerate(["【缺陷】重启后设置项丢失｜证据：本地离线检查", "收到", "已记录", "已核对"], 1)]
        with patch.object(core, "mq", return_value=comments) as read:
            gone = core.gone_cards([], roster, state, T0 + dt.timedelta(minutes=11))
            read.assert_called_once_with("issue", "comment", "list", "TON-50")
        self.assertEqual([(f["source"], f["parent"]) for f in self.found([], gone=gone) if f["card"] == "TON-50"],
                         [("defect", "TON-2317")])

    def test_two_failures_in_a_row_on_the_default_branch_are_a_regression_and_one_is_not(self):
        r = lambda name, concl, at, sha="a" * 40: {"name": name, "status": "completed", "conclusion": concl, "event": "push", "created_at": at, "head_sha": sha, "id": int(at[-3:-1])}
        runs = [r("ci", "failure", "2026-12-06T10:00:10Z", "b" * 40), r("ci", "failure", "2026-12-06T11:00:11Z"), r("ci", "success", "2026-12-06T09:00:09Z"),
                r("lint", "failure", "2026-12-06T11:00:12Z"), r("lint", "success", "2026-12-06T10:00:13Z"), r("pr", "failure", "2026-12-06T11:00:14Z") | {"event": "pull_request"}]
        regs = ci_watch.regressions(runs)
        self.assertEqual([(x["workflow"], x["fails"], x["sha"][:1]) for x in regs], [("ci", 2, "b")])
        f = [x for x in self.found(carried(), ci={"regressions": regs}) if x["source"] == "reg"]
        self.assertEqual((f[0]["support"], f[0]["milestone"]), ("infra", None))


class OpeningCards(unittest.TestCase):
    def setUp(self):
        self.s = core_store.Store(":memory:")

    def kinds(self, out):
        return [e["kind"] for e in out["events"]]

    def test_a_missing_criterion_becomes_one_card_with_its_structure_and_is_never_opened_twice(self):
        api = FakeApi([answer(ticket()), answer(ticket(title="四端切门断声实测并留记录")), answer(ticket(title="一周无人值守演练并留记录"))])
        out = run(api, carried(), self.s)
        self.assertEqual(self.kinds(out), ["ticket_created", "ticket_created"])
        new = api.cards["TON-9001"]
        self.assertEqual((new["parent"], json.loads(new["metadata"]["roadmap.serves"]), new["metadata"]["roadmap.milestone"]), ("TON-2317", ["1.5-E10"], "1.5"))
        plan = json.loads(new["metadata"]["plan"])
        self.assertEqual((plan["key"], plan["source"], plan["work"], plan["risk"], plan["exits"]), ("gap:1.5-E10#1", "gap", "verify", "normal", ["agent"]))
        self.assertTrue(plan["accept"] and plan["evidence"] and plan["deliverable"])
        self.assertIn(planner.marker("gap:1.5-E10#1"), new["desc"])
        self.assertEqual(json.loads(api.cards["TON-9002"]["metadata"]["roadmap.serves"]), ["2.0-2"])     # the model said 1.5; the finding says where it belongs
        self.assertEqual(api.cards["TON-9002"]["metadata"]["roadmap.milestone"], "2.0")
        asked = len(api.asked)
        again = run(api, carried(), self.s, t=T0 + dt.timedelta(minutes=5))                               # the platform has not listed the new cards yet: same findings again
        self.assertEqual((len(api.cards), [e["kind"] for e in again["events"] if e["kind"] == "ticket_created"]), (3, ["ticket_created"]))   # only the third finding, 2.0-2a
        self.assertEqual(len(api.asked), asked + 1)

    def test_an_open_card_that_already_is_this_work_gets_the_link_instead_of_a_twin(self):
        cards = carried() + [card("TON-70", "四端各做一次升级再回滚并留下记录")]
        api = FakeApi([answer(ticket()), answer(ticket(title="切门断声的实测记录", milestone="2.0", covered_by="TON-70"))])
        out = run(api, cards, self.s)
        self.assertEqual((self.kinds(out), api.cards.get("TON-9001")), (["ticket_linked", "ticket_linked"], None))
        self.assertEqual(json.loads(api.cards["TON-70"]["metadata"]["roadmap.serves"]), ["1.5-E10", "2.0-2"])
        self.assertEqual(len(api.comments), 2)
        self.assertEqual(self.s.get("plan:gap:1.5-E10")["state"], "done")

    def test_planning_needs_no_agent_and_no_single_model(self):
        offline = {"agents": {n: dict(a, online=False) for n, a in ROSTER["agents"].items()}}
        api = FakeApi(["", "", answer(ticket())])                                                         # the first round no model answers
        out = planner.plan_round(api, RM, road(carried()), carried(), [], {}, offline, self.s, T0, cfg())
        self.assertEqual((self.kinds(out), api.cards), (["plan_failed", "plan_failed"], {}))
        self.assertEqual(self.s.get("plan:gap:1.5-E10")["state"], "retry")
        out = planner.plan_round(api, RM, road(carried()), carried(), [], {}, offline, self.s, T0 + dt.timedelta(minutes=5), cfg())
        self.assertIn("ticket_created", self.kinds(out))                                                  # every agent is offline and a card is still opened
        none = run(FakeApi(), carried(), core_store.Store(":memory:"), models=[])                         # quota record stale: no model is called, and it is said
        self.assertEqual((none["events"], len(none["problems"])), ([], 1))

    def test_a_round_that_dies_after_creating_is_finished_by_the_next_without_a_second_card_or_a_second_model_call(self):
        api = FakeApi([answer(ticket())])
        api.meta_down = True                                                                               # the card is created, its structure cannot be written
        out = run(api, carried(), self.s)
        self.assertEqual((self.kinds(out)[0], len(api.cards), self.s.get("ticket:gap:1.5-E10#1")["state"]), ("ticket_failed", 1, "created"))
        api.meta_down = False
        api.answers = []
        out = run(api, carried(), self.s, t=T0 + dt.timedelta(minutes=5))
        e = out["events"][0]
        self.assertEqual((e["kind"], e["card"], e.get("recovered"), len(api.cards)), ("ticket_created", "TON-9001", True, 1))
        self.assertEqual((self.s.get("ticket:gap:1.5-E10#1")["state"], self.s.get("plan:gap:1.5-E10")["state"]), ("verified", "done"))
        self.assertEqual(api.cards["TON-9001"]["metadata"]["roadmap.milestone"], "1.5")

    def test_a_card_created_but_never_written_down_is_found_by_its_marker(self):
        api = FakeApi()
        tk, _ = planner.check(ticket(), {"key": "gap:1.5-E10", "source": "gap", "milestone": "1.5", "criteria": ["1.5-E10"], "text": "现在没有任何工单承接", "parent": "TON-2317"},
                              RM, carried(), [], core.CAPS, core.ENDS, core.PLATFORMS, list(core.WORK_ROLE), core.squash)
        f = {"key": "gap:1.5-E10", "source": "gap", "evidence": "x", "card": None}
        api.create(tk, planner.describe(tk, f, "gap:1.5-E10#1", []))                                       # the process died right here last time
        self.s.put("ticket:gap:1.5-E10#1", {"state": "creating", "at": core.stamp(T0), "tk": tk, "f": f, "stages": [], "model": "m"})
        out = planner.repair(api, self.s, T0 + dt.timedelta(minutes=1))
        self.assertEqual((out[0]["card"], len(api.cards)), ("TON-9001", 1))

    def test_what_is_not_grounded_or_not_allowed_is_refused(self):
        f = {"key": "defect:TON-50:x", "source": "defect", "milestone": "1.5", "criteria": [], "text": "平板上缩放到 18 级时闪退。依据：logcat 里 SIGSEGV", "card": "TON-50", "parent": "TON-2317"}
        chk = lambda tk, holds=(): planner.check(tk, f, RM, carried(), list(holds), core.CAPS, core.ENDS, core.PLATFORMS, list(core.WORK_ROLE), core.squash)
        good = ticket(quote="缩放到 18 级时闪退", criteria=[])
        self.assertEqual(chk(good)[1], "")
        self.assertIn("依据核不上", chk(ticket(quote="模型自己编的一句话"))[1])
        self.assertIn("攻击", chk(dict(good, title="复现并利用漏洞绕过登录认证"))[1])
        self.assertIn("缺标题", chk(dict(good, accept=[]))[1])
        self.assertEqual(chk(dict(good, work="frontend"), [D1])[1], "")                                   # a defect in the interface is still fixed under the hold
        f_req = dict(f, source="req", key="req:x")
        held = planner.check(dict(good, work="frontend"), f_req, RM, carried(), [D1], core.CAPS, core.ENDS, core.PLATFORMS, list(core.WORK_ROLE), core.squash)
        self.assertIn("D1", held[1])                                                                      # new front-end work waits for the owner to lift it
        self.assertIn("D1", chk(dict(good, held_by="D1"), [D1])[1])                                       # and so does anything the model itself places under the hold
        self.assertEqual(chk(dict(good, work="frontend"))[1], "")
        self.assertEqual(chk(dict(good, exits=["agent", "prod"], risk="low"))[0]["risk"], "high")         # production is high risk whatever the model says
        self.assertEqual(chk(dict(good, milestone="support:infra"))[0]["support"], "infra")
        self.assertEqual(chk(dict(good, milestone="不存在"))[0]["milestone"], "1.5")                       # falls back to where the finding came from
        self.assertEqual(chk(dict(good, deps=["TON-2546", "TON-404"], parent="TON-404"))[0]["deps"], ["TON-2546"])
        two = lambda caps: "没有一台机器同时具备 " + "、".join(caps) if len(caps) > 1 else None             # x64 and ARM64 real machines are two machines
        both = planner.check(dict(good, caps=["windows-real-machine", "windows-arm64-real-machine"]), f, RM, carried(), [], core.CAPS, core.ENDS, core.PLATFORMS, list(core.WORK_ROLE), core.squash, two)
        self.assertIn("要按机器拆开", both[1])
        his = planner.check(dict(good, caps=["windows-real-machine", "windows-arm64-real-machine"], exits=["owner"]), f, RM, carried(), [], core.CAPS, core.ENDS, core.PLATFORMS, list(core.WORK_ROLE), core.squash, two)
        self.assertEqual((his[0]["exits"], his[0]["risk"]), (["owner"], "high"))                          # what the proposal gives to the owner alone needs no machine of the fleet
        none = lambda caps: "没有哪台机器具备：desktop-ui" if "desktop-ui" in caps else None                # nobody lets an agent work a real desktop
        gui = planner.check(dict(good, caps=["windows-real-machine", "desktop-ui"], exits=["agent"], risk="low"), f, RM, carried(), [], core.CAPS, core.ENDS, core.PLATFORMS, list(core.WORK_ROLE), core.squash, none)
        self.assertEqual((gui[0]["exits"], gui[0]["risk"], gui[0]["caps"]), (["owner"], "high", ["windows-real-machine", "desktop-ui"]))   # opened, in the owner's lane, not handed to an agent to bounce

    def test_the_daily_cap_stops_a_flood_and_says_so(self):
        for i in range(planner.PER_DAY):
            self.s.audit("ticket_created", T0 - dt.timedelta(hours=1), "TON-%d" % i)
        only_20 = carried() + [card("TON-2549", "1.5 E10 配置导入一致", metadata={"roadmap.serves": '["1.5-E10"]'})]
        api = FakeApi([answer(ticket())])
        out = run(api, only_20, self.s)                                                                   # 2.0 gaps stop at 60/24h
        self.assertEqual((api.cards, len(out["problems"]), api.asked), ({}, 1, []))
        s_hard = core_store.Store(":memory:")
        for i in range(planner.MAINLINE_PER_DAY):
            s_hard.audit("ticket_created", T0 - dt.timedelta(hours=1), "TON-%d" % i)
        api_hard = FakeApi([answer(ticket())])
        out_hard = run(api_hard, carried(), s_hard)                                                       # even mainline stops at 180/24h
        self.assertEqual((api_hard.cards, len(out_hard["problems"]), api_hard.asked), ({}, 1, []))

    def test_cards_nobody_has_started_hold_new_ones_back_and_cost_the_finding_nothing(self):
        mine = {"plan": json.dumps({"at": "2026-12-06T08:00:00Z"})}
        lying = [card("TON-%d" % (800 + i), "程序开的第 %d 张" % i, status="todo", metadata=dict(mine)) for i in range(planner.BACKLOG)]
        api = FakeApi([answer(ticket())])
        out = run(api, carried() + lying, self.s)
        self.assertEqual((api.cards, api.asked, out["problems"]), ({}, [], []))                           # nothing asked, nothing opened, and no alarm: it is the brake working
        self.assertTrue(all(f["state"] == "new" for f in out["waiting"]))
        lying[0]["runs"] = [{"id": "r1"}]                                                                # one of them was started: there is room for one more
        api = FakeApi([answer(ticket()), answer(ticket(title="四端切门断声实测并留记录", criteria=["2.0-2"], milestone="2.0"))])
        out = run(api, carried() + lying, self.s)
        self.assertEqual((len(api.cards), self.kinds(out)), (1, ["ticket_created"]))
        self.assertFalse([k for k, v in self.s.items("plan:") if (v or {}).get("state") in ("retry", "failed")])   # the one held back lost no try

    def test_cards_that_wait_for_the_owner_the_main_session_or_another_card_hold_nothing_back(self):
        mine = {"plan": json.dumps({"at": "2026-12-06T08:00:00Z"})}
        lanes = ("owner", "wait_dep", "main_session", "parent", "close")
        waiting = [card("TON-%d" % (800 + i), "程序开的第 %d 张" % i, actor=lanes[i % len(lanes)], status="todo", metadata=dict(mine)) for i in range(planner.BACKLOG * 2)]
        api = FakeApi([answer(ticket())])
        out = run(api, carried() + waiting, self.s)                                                      # no seat can start any of them: the fleet is not behind
        self.assertEqual((len(api.cards), self.kinds(out)), (1, ["ticket_created"]))
        for lane in planner.SEAT_LANES:                                                                  # the same number waiting for a seat is the brake, as before
            s, api = core_store.Store(":memory:"), FakeApi([answer(ticket())])
            out = run(api, carried() + [dict(c, label={"actor": lane}) for c in waiting[:planner.BACKLOG]], s)
            self.assertEqual((api.cards, api.asked, out["problems"]), ({}, [], []))
        s, api = core_store.Store(":memory:"), FakeApi([answer(ticket())])                               # opened a moment ago, not judged yet: it counts
        out = run(api, carried() + [dict(c, label={"actor": None}) for c in waiting[:planner.BACKLOG]], s)
        self.assertEqual((api.cards, api.asked), ({}, []))

    def test_a_proposal_no_single_machine_can_do_is_sent_back_once_with_the_reason(self):
        two = lambda caps: "没有一台机器同时具备 " + "、".join(caps) if len(caps) > 1 else None
        both = ticket(caps=["windows-real-machine", "windows-arm64-real-machine"])
        api = FakeApi([answer(both), answer(ticket(title="x64 真机上做升级再回滚", caps=["windows-real-machine"]), ticket(title="骁龙本上做升级再回滚", caps=["windows-arm64-real-machine"]))])
        out = run(api, carried(), self.s, doable=two)
        self.assertEqual(self.kinds(out)[:4], ["ticket_rejected", "plan_again", "ticket_created", "ticket_created"])
        self.assertIn("要按机器拆开", api.asked[1])                                                      # the second asking carries why the first was refused
        self.assertEqual(len(api.cards), 2)

    def test_what_still_fits_no_machine_after_the_second_asking_is_kept_for_later_and_said(self):
        two = lambda caps: "没有一台机器同时具备 " + "、".join(caps) if len(caps) > 1 else None
        both = ticket(caps=["windows-real-machine", "windows-arm64-real-machine"])
        for second in (answer(both), ""):                                                                # refused again, or no answer at all the second time
            s = core_store.Store(":memory:")
            api = FakeApi([answer(both), second])
            out = run(api, carried(), s, doable=two)
            state = [v["state"] for _, v in s.items("plan:")]
            self.assertEqual((api.cards, state[:1], len(api.asked) >= 2), ({}, ["failed"], True))
            self.assertIn("没有一台机器全有", out["problems"][0])

    def test_a_split_the_core_asked_for_is_not_held_by_the_daily_cap(self):
        for i in range(planner.MAINLINE_PER_DAY):
            self.s.audit("ticket_created", T0 - dt.timedelta(hours=1), "TON-%d" % i)
        line = {"by": "Builder-Astra", "at": "2026-12-06T11:10", "text": "…", "marks": ["【后续】在骁龙本上装好工具并实测后台交互｜依据：只有骁龙本的工位在桌面会话里"]}
        cut, other = card("TON-70", "桌面工具复测", comments=[line]), card("TON-71", "别的卡", comments=[dict(line, marks=["【后续】另一件不相干的事也要做｜依据：顺手看到的"])])
        self.s.put("struct:TON-70", "2026-12-06T11:00:00Z")                                              # the core asked for this card to be cut by machine
        api = FakeApi([answer(ticket(title="骁龙本上实测后台交互", quote="在骁龙本上装好工具并实测后台交互"))])
        out = run(api, carried() + [cut, other], self.s)
        made = [e for e in out["events"] if e["kind"] == "ticket_created"]
        self.assertEqual((len(api.cards), len(api.asked), [(e.get("key") or (e.get("detail") or {}).get("key") or "").split(":")[1] for e in made]), (1, 1, ["TON-70"]))
        self.assertIn("到了上限", out["problems"][0])                                                    # the rest still waits and the page still says so

    def test_dry_or_switched_off_plans_nothing_but_still_lists_what_waits(self):
        api = FakeApi([answer(ticket())])
        out = run(api, carried(), self.s, live=False)
        self.assertEqual((api.asked, [f["key"] for f in out["waiting"]][:1]), ([], ["gap:1.5-E10"]))

    def test_a_requirement_is_answered_on_the_roadmap_card_and_a_done_card_only_opens_what_it_names(self):
        root = card(rmap.ROOT, "路线图", actor="parent", comments=[{"by": "负责人账号", "at": "2026-12-06T11:00", "text": "新需求：Windows 端加一个一键导出诊断包的入口"}])
        gone = [{"id": "TON-61", "title": "节点探活", "desc": "", "comments": [{"by": "Builder-Astra", "at": "x", "text": "已合并。还需补一条 Windows 端的回归用例，这张卡没做。"}], "milestone": "1.5", "parent": "TON-2317"}]
        api = FakeApi([answer(ticket(title="Windows 端一键导出诊断包", criteria=[], end="windows", platform="windows", work="engineering", quote="一键导出诊断包的入口")),
                       answer(none_reason="卡上说的回归用例已经在 TON-2548 里")])
        cards = [card("TON-a", metadata={"roadmap.serves": '["1.5-E10", "2.0-2", "2.0-2a"]'})] + carried() + [root]
        out = run(api, cards, self.s, gone=gone)
        self.assertEqual(self.kinds(out), ["ticket_created", "ticket_none"])
        self.assertIn("TON-9001", [b for c, b in api.comments if c == rmap.ROOT][0])
        self.assertEqual(self.s.get("plan:follow:done:TON-61")["state"], "none")

    def test_same_defect_fingerprint_across_two_source_cards_opens_only_one_ticket(self):
        defect_line = "【缺陷】deploy/prod/test_admin.py 不兼容 Python 3.9｜证据：CI 在 Python 3.9 上报 TypeError"
        fp = planner.h8("deploy/prod/test_admin.py 不兼容 Python 3.9" + "CI 在 Python 3.9 上报 TypeError")
        all_covered = carried() + [card("TON-2549", metadata={"roadmap.serves": '["1.5-E10", "2.0-2", "2.0-2a"]'})]
        c1 = card("TON-2734", "来源卡 A", comments=[{"by": "QA-Neon-S", "at": "2026-12-06T11:00", "text": defect_line}])
        c2 = card("TON-2741", "来源卡 B", comments=[{"by": "Builder-Astra", "at": "2026-12-06T11:10", "text": defect_line}])
        tk = ticket(title="修复 deploy/prod/test_admin.py 的 Python 3.9 兼容", criteria=[], work="engineering", quote="deploy/prod/test_admin.py 不兼容 Python 3.9")
        # 1. Both source cards report the same defect in the same round -> only 1 ticket created and 1 model call
        api = FakeApi([answer(tk), answer(dict(tk, title="不应开出的第二张重复缺陷卡"))])
        out = run(api, all_covered + [c1, c2], self.s)
        self.assertEqual((len(api.cards), len(api.asked), self.kinds(out)), (1, 1, ["ticket_created"]))
        plan = json.loads(api.cards["TON-9001"]["metadata"]["plan"])
        self.assertEqual(plan["key"], "defect:%s#1" % fp)
        self.assertEqual(out["waiting"], [])
        # 2. A later round where only the second source card remains (or arrives later) -> still 0 new tickets
        out2 = run(api, all_covered + [c2], self.s, t=T0 + dt.timedelta(minutes=5))
        self.assertEqual((len(api.cards), len(api.asked), out2["events"]), (1, 1, []))

    def test_cross_round_and_legacy_defect_keys_suppress_duplicate_tickets(self):
        defect_line = "【缺陷】deploy/prod/test_admin.py 不兼容 Python 3.9｜证据：CI 在 Python 3.9 上报 TypeError"
        other_line = "【缺陷】deploy/prod/test_admin.py 缺少超时设置｜证据：请求偶发卡住"
        fp = planner.h8("deploy/prod/test_admin.py 不兼容 Python 3.9" + "CI 在 Python 3.9 上报 TypeError")
        all_covered = carried() + [card("TON-2549", metadata={"roadmap.serves": '["1.5-E10", "2.0-2", "2.0-2a"]'})]
        c1 = card("TON-2734", "来源卡 A", comments=[{"by": "QA-Neon-S", "at": "2026-12-06T11:00", "text": defect_line}])
        c2 = card("TON-2741", "来源卡 B", comments=[{"by": "Builder-Astra", "at": "2026-12-06T11:10", "text": defect_line}])
        tk = ticket(title="修复 deploy/prod/test_admin.py 的 Python 3.9 兼容", criteria=[], work="engineering", quote="deploy/prod/test_admin.py 不兼容 Python 3.9")
        # 1. Cross-round: card A in round 1, card B in round 2 -> only 1 ticket total
        s1 = core_store.Store(":memory:")
        api1 = FakeApi([answer(tk), answer(dict(tk, title="不应开出的第二张重复缺陷卡"))])
        r1 = run(api1, all_covered + [c1], s1)
        r2 = run(api1, all_covered + [c2], s1, t=T0 + dt.timedelta(minutes=5))
        self.assertEqual((len(api1.cards), len(api1.asked), self.kinds(r1), r2["events"]), (1, 1, ["ticket_created"], []))
        # 2. Legacy store record `plan:defect:TON-2734:<fp>` suppresses duplicate from TON-2741, while distinct defect still opens
        s2 = core_store.Store(":memory:")
        s2.put("plan:defect:TON-2734:" + fp, {"state": "done", "at": core.stamp(T0), "cards": ["TON-2846"]})
        c2_both = card("TON-2741", "来源卡 B", comments=[{"by": "Builder-Astra", "at": "2026-12-06T11:10", "text": defect_line + "\n" + other_line}])
        tk_other = ticket(title="补充 deploy/prod/test_admin.py 请求超时设置", criteria=[], work="engineering", quote="deploy/prod/test_admin.py 缺少超时设置")
        api2 = FakeApi([answer(tk_other), answer(tk)])
        r_legacy = run(api2, all_covered + [c2_both], s2)
        self.assertEqual((len(api2.cards), len(api2.asked), self.kinds(r_legacy)), (1, 1, ["ticket_created"]))
        self.assertEqual(api2.cards["TON-9001"]["title"], "补充 deploy/prod/test_admin.py 请求超时设置")
        # 3. Legacy open card carrying `defect:TON-2734:<fp>#1` in metadata also suppresses duplicate even with empty store
        s3 = core_store.Store(":memory:")
        legacy_open = card("TON-2846", "历史缺陷卡", metadata={"plan": json.dumps({"key": "defect:TON-2734:%s#1" % fp, "source": "defect"})})
        api3 = FakeApi([answer(tk)])
        r_open = run(api3, all_covered + [legacy_open, c2], s3)
        self.assertEqual((len(api3.cards), len(api3.asked), r_open["events"]), (0, 0, []))


class HandingOutWhatWasOpened(unittest.TestCase):
    def test_a_card_the_program_opened_is_picked_up_at_once_and_qa_avoids_whoever_built_it(self):
        import test_exits as x
        c = x.card(assignee="无", assignee_vendor=None, idle_hours=0.1, metadata={"plan": json.dumps({"key": "gap:1.5-E10#1", "at": "2026-12-06T11:00:00Z"})})
        c["label"].update(caps=[], platform="any", must_run=False)
        self.assertTrue(core.propose(c, x.ROSTER, x.fleet(), x.QUOTA, x.load()).get("agent"))
        plain = x.card(assignee="无", assignee_vendor=None, idle_hours=0.1, idle_min=6)
        plain["label"].update(caps=[], platform="any", must_run=False)
        self.assertIn("闲置满", core.propose(plain, x.ROSTER, x.fleet(), x.QUOTA, x.load())["blocked"])
        qa = x.card(actor="agent_qa", assignee="无", assignee_vendor=None, built_vendor="antigravity")
        qa["label"].update(caps=[], platform="any", must_run=False)
        self.assertEqual(core.propose(qa, x.ROSTER, x.fleet(), x.QUOTA, x.load())["agent"], "QA-Sonnet")   # QA-Neon-S is of the vendor that built it

    def test_a_card_that_went_nowhere_is_reported_and_one_that_waits_for_a_reason_is_not(self):
        s = core_store.Store(":memory:")
        md = {"plan": json.dumps({"key": "k", "at": "2026-12-06T11:00:00Z"})}
        cards = [card("TON-1", metadata=md, proposal={"blocked": "机器不具备该平台或能力"}), card("TON-2", metadata=md, proposal={"blocked": "前置卡还没完成：TON-1", "dep": True}),
                 card("TON-3", metadata=md, proposal={"agent": "Builder-Astra"}), card("TON-4", metadata=md, actor="unclear")]
        cards.append(card("TON-5", metadata=md, proposal={"blocked": "没有合格的验收 agent（机器上的安卓平板锁着屏，要负责人解锁×2）"}))   # it waits for the owner, and says so
        self.assertEqual([x["card"] for x in planner.landed(cards, s, T0)], ["TON-1", "TON-4"])
        self.assertEqual(planner.landed(cards, s, dt.datetime(2026, 12, 6, 11, 10, tzinfo=dt.timezone.utc)), [])     # ten minutes old: give it time

    def test_fixed_lines_survive_a_long_comment(self):
        long = "排查过程：" + "很长的日志。" * 200 + "\n【缺陷】平板上缩放到 18 级时闪退｜证据：logcat 里 SIGSEGV\n" + "收尾说明。" * 200
        row = core.comment_row({"author_id": "q1", "created_at": "2026-12-06T11:00:00Z", "content": long}, {"by_id": {"q1": "QA-Neon-S"}})
        self.assertNotIn("【缺陷】", row["text"])
        self.assertEqual(row["marks"], ["【缺陷】平板上缩放到 18 级时闪退｜证据：logcat 里 SIGSEGV"])

    def test_the_trail_of_one_card_reads_from_opening_to_close(self):
        s = core_store.Store(":memory:")
        s.audit("ticket_created", T0, "TON-9001", source="gap", key="gap:1.5-E10#1", note="验收指标没有工单承接")
        lid = s.issue("TON-9001", "Builder-Astra", "winbox", "继续做", "fp", T0)
        s.mark(lid, "done", T0, secs=600)
        s.audit("close", T0 + dt.timedelta(hours=1), "TON-9001", evidence="验收通过")
        self.assertEqual(([e["kind"] for e in s.trail("TON-9001")], [l["state"] for l in s.leases_of("TON-9001")]), (["ticket_created", "close"], ["done"]))


class TieredDailyQuota(unittest.TestCase):
    def setUp(self):
        self.s = core_store.Store(":memory:")
        for i in range(66):                                                                               # live incident: 66 cards in 24h (> PER_DAY=60, < MAINLINE_PER_DAY=180)
            self.s.audit("ticket_created", T0 - dt.timedelta(hours=2), "TON-%d" % (1000 + i))

    def test_mainline_1_5_and_1_3_proceed_past_60_while_2_0_waits(self):
        api = FakeApi([answer(ticket()), answer(ticket(title="不应该被问到的 2.0 卡"))])
        out = run(api, carried(), self.s)
        created = [e for e in out["events"] if e["kind"] == "ticket_created"]
        self.assertEqual((len(created), len(api.asked)), (1, 1))                                          # 1.5-E10 opens; 2.0-2 and 2.0-2a are held at 60
        self.assertEqual(api.cards["TON-9001"]["metadata"]["roadmap.milestone"], "1.5")
        self.assertEqual(len(out["problems"]), 1)
        self.assertIn("非主线到了上限 60", out["problems"][0])
        rm13 = dict(RM, milestones=[{"key": "1.3", "name": "1.3 收尾", "due": "2026-12-07", "gate": ["TON-2300"], "roots": [], "cards": [], "title_re": None,
                                     "after": None, "keep": None, "project": None, "criteria": [{"id": "1.3-E1", "text": "安装回滚通过", "evidence": "回滚日志"}]}] + RM["milestones"])
        cs13 = carried() + [card("TON-2549", metadata={"roadmap.serves": '["1.5-E10"]'})]
        uni = [{"id": c["id"], "title": c["title"], "status": c["status"], "milestone": c["milestone"], "lane": "agent_build", "needs": "none", "idle_hours": 1.0,
                "running": False, "blocking": [], "closed_at": None, "serves": rmap.serves(c["metadata"])} for c in cs13] + [
               {"id": g, "title": g, "status": "in_progress", "milestone": k, "lane": "parent", "needs": "none", "idle_hours": 1.0, "running": False, "blocking": [], "closed_at": None, "serves": []}
               for g, k in (("TON-2300", "1.3"), ("TON-2317", "1.5"), ("TON-2318", "2.0"))]
        rd13 = {"goal": "g", "milestones": rmap.assess(rm13, uni, T0), "directives": [], "current": "1.3", "orphans": [], "support": []}
        s66 = core_store.Store(":memory:")
        for i in range(66):
            s66.audit("ticket_created", T0 - dt.timedelta(hours=1), "TON-%d" % i)
        api13 = FakeApi([answer(ticket(title="1.3 安装回滚验证记录", milestone="1.3", criteria=["1.3-E1"], quote="现在没有任何工单承接"))])
        out13 = planner.plan_round(api13, rm13, rd13, cs13, [], {}, ROSTER, s66, T0, cfg())
        self.assertEqual(([e["kind"] for e in out13["events"]], len(api13.asked)), (["ticket_created"], 1))   # 1.3-E1 opens; 2.0-2 & 2.0-2a held at 60
        self.assertEqual(api13.cards["TON-9001"]["metadata"]["roadmap.milestone"], "1.3")

    def test_support_infra_and_ops_bypass_60_cap_while_special_and_2_0_proposals_hold(self):
        ops_card = card("TON-88", "生产节点证书轮换", milestone=None, support="ops", comments=[
            {"by": "Builder-Astra", "at": "2026-12-06T11:10", "text": "…", "marks": ["【后续】补齐备用节点健康探针告警｜依据：切换演练时探针未上报"]}])
        covered = carried() + [card("TON-2549", metadata={"roadmap.serves": '["1.5-E10", "2.0-2", "2.0-2a"]'}), ops_card]
        ci = {"regressions": [{"workflow": "pre-pr", "fails": 2, "sha": "deadbeef1234", "runs": [1, 2]}]}
        self.s.db.execute("CREATE TABLE IF NOT EXISTS asset(key TEXT, kind TEXT, name TEXT, state TEXT, licence TEXT, latest TEXT, note TEXT, checked_at TEXT)")
        self.s.db.execute("INSERT INTO asset VALUES('repo:trycua/cua','开源项目','trycua/cua','待评估','MIT','0.1','试用','')")
        api = FakeApi([
            answer(ticket(title="修复主干 pre-pr 连续失败", milestone="support:infra", criteria=[], quote="连续 2 次失败")),
            answer(ticket(title="补齐备用节点健康探针告警", milestone="support:ops", criteria=[], quote="补齐备用节点健康探针告警")),
        ])
        out = run(api, covered, self.s, ci=ci)
        self.assertEqual([e["kind"] for e in out["events"]], ["ticket_created", "ticket_created"])
        self.assertEqual(api.cards["TON-9001"]["metadata"]["roadmap.support"], "infra")
        self.assertEqual(api.cards["TON-9002"]["metadata"]["roadmap.support"], "ops")
        # Next round: only tech (support:special) remains, which must stay throttled by the 60/24h non-mainline cap
        api2 = FakeApi([answer(ticket(title="开源项目试用", milestone="support:special", criteria=[], quote="还没有在我们的机器上试过"))])
        out2 = run(api2, covered, self.s, ci=ci, t=T0 + dt.timedelta(minutes=5))
        self.assertEqual((api2.cards, api2.asked), ({}, []))
        self.assertIn("非主线到了上限 60", out2["problems"][0])

    def test_soak_garbage_rejected_and_mainline_backlog_defers_secondary_findings(self):
        # 1. Any 8-hour soak or 30-min call ticket proposal is rejected at check()
        f_gap = {"key": "gap:1.5-E10", "source": "gap", "milestone": "1.5", "criteria": ["1.5-E10"], "text": "现在没有任何工单承接"}
        bad_tk, why = planner.check(
            ticket(title="补充 Mac 端 30 分钟通话与 8 小时连线实测", deliverable="8 小时连续连接日志"),
            f_gap, RM, carried(), [], core.CAPS, core.ENDS, core.PLATFORMS, list(core.WORK_ROLE), core.squash,
        )
        self.assertIsNone(bad_tk)
        self.assertIn("禁开数小时干挂长测", why)

        # 2. Legacy open soak card is blocked at dispatch propose()
        import test_core as tc
        soak_card = dict(card("TON-9999", title="在平板跑 30 分钟通话与 8 小时连接实测"), label={"actor": "agent_build", "caps": [], "platform": "any", "must_run": False, "work": "verify", "difficulty": "normal"})
        self.assertIn("禁派", core.propose(soak_card, ROSTER, tc.FLEET, tc.QUOTA, tc.NO_LOAD)["blocked"])

        # 3. When >= 10 mainline 1.5 cards remain open, secondary 2.0 gap openings are deferred while 1.5 mainline opens
        s_busy = core_store.Store(":memory:")
        busy_cards = carried() + [card("TON-%d" % (3000 + i), "1.5 主线阻塞项 %d" % i, milestone="1.5") for i in range(10)]
        api_busy = FakeApi([answer(ticket()), answer(ticket(title="不应在主线繁忙时新开的 2.0 卡"))])
        out_busy = run(api_busy, busy_cards, s_busy)
        self.assertEqual(len(api_busy.asked), 1)
        self.assertEqual(api_busy.cards["TON-9001"]["metadata"]["roadmap.milestone"], "1.5")


if __name__ == "__main__":
    unittest.main()
