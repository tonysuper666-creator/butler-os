#!/usr/bin/env python3
"""The roadmap layer: which version a card serves, what the owner's one-sentence adjustments do, and how deadline risk is read from facts.
Run: python3 -m unittest discover -s fleet/tests   (no network, no Multica)"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("DISPATCH_SHADOW_STATE", tempfile.mkdtemp(prefix="road-test-"))
os.environ.setdefault("DISPATCH_SHADOW_OUT", os.environ["DISPATCH_SHADOW_STATE"])
os.environ.setdefault("MULTICA_WORKSPACE_ID", "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dispatch_shadow as core  # noqa: E402
import roadmap as rmap  # noqa: E402

T0 = dt.datetime(2026, 12, 6, 4, 0, tzinfo=dt.timezone.utc)          # 12:00 on 12-06 where the owner lives
MD = {"roadmap": json.dumps({"v": 1, "goal": "2.0 发出后可以放手", "milestones": [
          {"key": "1.5", "name": "1.5 四端对齐", "due": "2026-12-08", "gate": ["TON-2317"], "title_re": r"^1\.5\b"},
          {"key": "2.0", "name": "2.0 可以放手", "due": "2026-12-12", "gate": ["TON-2318"], "title_re": r"^2\.0\b", "cards": ["TON-2309"]},
          {"key": "LC", "name": "转向 StudyApp", "after": "2.0"}, {"name": "没有 key 的坏条目"}]}, ensure_ascii=False),
      "roadmap.c.2.0": json.dumps([{"id": "G1", "text": "装好到连上不超过 60 秒", "cards": ["TON-10"]}, {"id": "G2", "text": "一周没人管一切照常", "cards": []}], ensure_ascii=False),
      "roadmap.directives": "这不是 JSON"}
RM = rmap.parse(MD)


def c(cid, status="in_progress", **kw):
    d = {"id": cid, "title": "t", "status": status, "milestone": "2.0", "lane": "agent_build", "needs": "none", "idle_hours": 1.0, "running": False, "blocking": [], "closed_at": None}
    d.update(kw)
    return d


class Parsing(unittest.TestCase):
    def test_malformed_parts_are_dropped_not_guessed(self):
        self.assertEqual([m["key"] for m in RM["milestones"]], ["1.5", "2.0", "LC"])
        self.assertEqual(RM["directives"], [])
        self.assertEqual([x["id"] for x in RM["milestones"][1]["criteria"]], ["G1", "G2"])
        self.assertEqual(rmap.parse({})["milestones"], [])


class WhichMilestone(unittest.TestCase):
    def test_explicit_beats_structure_beats_title_beats_suggestion(self):
        parents = {"TON-30": "TON-2317", "TON-31": "TON-30"}
        self.assertEqual(rmap.milestone_of({"id": "TON-31", "title": "2.0 某事", "metadata": {"roadmap.milestone": "LC"}}, RM, parents)[0], "LC")
        self.assertEqual(rmap.milestone_of({"id": "TON-31", "title": "2.0 某事"}, RM, parents)[0], "1.5")          # under the 1.5 sign-off card
        self.assertEqual(rmap.milestone_of({"id": "TON-40", "title": "2.0 安卓隧道收口"}, RM, {})[0], "2.0")
        self.assertEqual(rmap.milestone_of({"id": "TON-41", "title": "修个小毛病", "label": {"serves": "1.5"}}, RM, {}), ("1.5", "小模型建议"))
        self.assertEqual(rmap.milestone_of({"id": "TON-42", "title": "修个小毛病", "label": {"serves": "9.9"}}, RM, {})[0], None)
        self.assertEqual(rmap.milestone_of({"id": "TON-2318", "title": "签发"}, RM, {})[0], "2.0")
        self.assertEqual(rmap.milestone_of({"id": "TON-2309", "title": "测量方法和首轮基线"}, RM, {}), ("2.0", "路线卡上列名"))


class OwnerDirectives(unittest.TestCase):
    def test_a_hold_must_say_what_it_covers(self):
        ds = []
        with self.assertRaises(ValueError):
            rmap.add_directive(ds, "先停一停", T0)                       # would stop everything
        with self.assertRaises(ValueError):
            rmap.add_directive(ds, "删库", T0, effect="delete", scope="x")
        d = rmap.add_directive(ds, "前端暂停迭代，其余照常", T0, scope="界面视觉、布局、设计语言的迭代")
        self.assertEqual((d["id"], d["effect"], rmap.next_id(ds)), ("D1", "hold", "D2"))

    def test_scope_holds_need_the_models_quote_and_structured_ones_are_rules(self):
        scoped = {"id": "D1", "effect": "hold", "text": "前端暂停", "scope": "界面视觉", "match": {}}
        card = {"id": "TON-1", "label": {"platform": "android", "held_by": "D1", "held_verbatim": True}}
        self.assertEqual(rmap.held_by(card, "2.0", [scoped])["id"], "D1")
        self.assertIsNone(rmap.held_by({"id": "TON-1", "label": {"held_by": "D1", "held_verbatim": False}}, "2.0", [scoped]))     # no quote, no hold
        self.assertIsNone(rmap.held_by({"id": "TON-1", "label": {}}, "2.0", [scoped]))
        by_platform = {"id": "D2", "effect": "hold", "text": "安卓先停", "scope": None, "match": {"platforms": ["android"]}}
        self.assertEqual(rmap.held_by(card, "2.0", [by_platform])["id"], "D2")
        self.assertIsNone(rmap.held_by({"id": "TON-2", "label": {"platform": "apple"}}, "2.0", [by_platform]))
        both = dict(scoped, id="D3", match={"platforms": ["apple"]})          # 「iOS 的界面先停」: scope and platform must both hold
        self.assertIsNone(rmap.held_by(dict(card, label=dict(card["label"], held_by="D3")), "2.0", [both]))
        excepted = dict(by_platform, match={"platforms": ["android"], "except": ["TON-1"]})
        self.assertIsNone(rmap.held_by(card, "2.0", [excepted]))

    def test_ended_and_expired_directives_stop_applying(self):
        ds = [{"id": "D1", "effect": "hold", "text": "a", "scope": "x", "until": "2026-12-05"}, {"id": "D2", "effect": "hold", "text": "b", "scope": "x", "ended": "2026-12-06T00:00:00Z"},
              {"id": "D3", "effect": "hold", "text": "c", "scope": "x", "until": "2026-12-06"}]
        rm = dict(RM, directives=ds)
        self.assertEqual([d["id"] for d in rmap.active_directives(rm, T0)], ["D3"])
        self.assertNotEqual(rmap.version(rm, T0), rmap.version(dict(RM, directives=[]), T0))      # cards are judged again when directives change
        self.assertTrue(rmap.end_directive(ds, "D3", T0))
        self.assertEqual(rmap.active_directives(rm, T0), [])

    def test_owner_sentence_is_recognised_on_the_roadmap_card(self):
        self.assertEqual(core.INTAKE.match("路线指示：前端目前不用再迭代，别的照常").group(1), "前端目前不用再迭代，别的照常")
        self.assertIsNone(core.INTAKE.match("我觉得路线指示：这种写法不算"))
        self.assertEqual(core.INTAKE_END.match("结束指示 D2").group(1), "D2")


class WhereMilestonesStand(unittest.TestCase):
    def by_key(self, cards, t=T0):
        return {m["key"]: m for m in rmap.assess(RM, cards, t)}

    def test_done_when_the_sign_off_card_is_done_and_later_ones_wait(self):
        a = self.by_key([c("TON-2317", "done", milestone="1.5"), c("TON-2318", "todo")])
        self.assertEqual((a["1.5"]["risk"], a["2.0"]["risk"], a["LC"]["risk"]), ("done", "at_risk", "later"))
        self.assertEqual(rmap.current(list(a.values()))["key"], "2.0")
        done = self.by_key([c("TON-2317", "done", milestone="1.5"), c("TON-2318", "done")])
        self.assertEqual(rmap.current(list(done.values()))["key"], "LC")       # 2.0 signed off: the mainline moves to StudyApp

    def test_deadline_risk_comes_from_real_closing_speed(self):
        closed = [c("TON-%d" % i, "done", closed_at=T0 - dt.timedelta(hours=10)) for i in range(100, 112)]      # 12 closed in two days = 6 a day
        few = self.by_key(closed + [c("TON-2318", "todo"), c("TON-1"), c("TON-2")])
        self.assertEqual(few["2.0"]["risk"], "at_risk")                         # G2 has no card behind it, whatever the speed
        self.assertIn("没有工单承接", few["2.0"]["why"])
        many = self.by_key(closed + [c("TON-%d" % i) for i in range(200, 260)])
        self.assertIn("还要", many["2.0"]["why"])                               # 60 open at 6 a day does not fit in 6.5 days
        late = self.by_key([c("TON-2317", "todo", milestone="1.5")], T0 + dt.timedelta(days=4))
        self.assertEqual(late["1.5"]["risk"], "late")

    def test_criteria_follow_their_cards_and_a_stalled_milestone_is_flagged(self):
        a = self.by_key([c("TON-10", "done"), c("TON-2318", "todo", lane="main_session", idle_hours=30)])["2.0"]
        self.assertEqual([x["state"] for x in a["criteria"]], ["工单做完了，还没有达标证据", "没有工单承接"])      # finished cards alone prove nothing
        self.assertEqual((a["criteria_met"], a["stalled"], a["stuck"]), (0, True, ["TON-2318"]))
        self.assertEqual((sorted(a["gaps"]), [len(v) for _, v in sorted(a["gaps"].items())]), (["evidence", "nocard"], [1, 1]))

    def test_a_criterion_says_whose_move_it_waits_for(self):
        card = lambda lane, **kw: dict({"lane": lane, "running": False}, **kw)
        self.assertEqual(rmap.waits_for("已达成", []), None)
        self.assertEqual(rmap.waits_for("在做", [card("owner"), card("agent_build")]), "agent")          # an agent still has work: that decides the pace
        self.assertEqual(rmap.waits_for("在做", [card("owner"), card("main_session"), card("wait_dep")]), "owner")
        self.assertEqual(rmap.waits_for("在做", [card("main_session"), card("parent")]), "main")
        self.assertEqual(rmap.waits_for("在做", [card("wait_dep"), card("parent")]), "dep")
        self.assertEqual(rmap.waits_for("在做", [card("owner", running=True)]), "agent")               # something of it is running right now
        self.assertEqual((rmap.waits_for("工单做完了，还没有达标证据", []), rmap.waits_for("没有工单承接", [])), ("evidence", "nocard"))
        proven = json.loads(MD["roadmap.c.2.0"])
        proven[0].update(met=True, met_evidence="四端真机 3 次计时，最长 41 秒")
        b = rmap.assess(rmap.parse(dict(MD, **{"roadmap.c.2.0": json.dumps(proven, ensure_ascii=False)})), [c("TON-10", "done"), c("TON-2318", "todo")], T0)[1]
        self.assertEqual((b["criteria"][0]["state"], b["criteria_met"]), ("已达成", 1))
        moving = self.by_key([c("TON-2318", "todo"), c("TON-1", running=True)])["2.0"]
        self.assertFalse(moving["stalled"])
        self.assertEqual(moving["critical"][0]["id"], "TON-2318")               # the sign-off card heads the critical path

    def test_mainline_and_unblocking_work_go_first(self):
        a = rmap.assess(RM, [c("TON-2317", "todo", milestone="1.5"), c("TON-2318", "todo")], T0)
        order = sorted([("lc", rmap.dispatch_rank("LC", a, 0, 1)), ("none", rmap.dispatch_rank(None, a, 5, 1)), ("2.0", rmap.dispatch_rank("2.0", a, 0, 1)),
                        ("1.5", rmap.dispatch_rank("1.5", a, 0, 1)), ("1.5 blocker", rmap.dispatch_rank("1.5", a, 3, 1)), ("owner focus", rmap.dispatch_rank(None, a, 0, 0))], key=lambda kv: kv[1])
        self.assertEqual([k for k, _ in order], ["owner focus", "1.5 blocker", "1.5", "2.0", "lc", "none"])


class PlannerNudge(unittest.TestCase):
    def setUp(self):
        self.store = core.core_store.Store(":memory:")
        self.roster = {"agents": {"Architect-Opus": {"id": "a1", "vendor": "claude", "machine": "winbox", "online": True, "max": 1, "model": "m", "busy": False}}}
        self.quota = {"fresh": True, "open": ["Claude"]}

    def gate(self, cid, **kw):
        return dict({"id": cid, "assignee": "Architect-Opus", "active": [], "proposal": None, "metadata": {}, "held": None}, **kw)

    def road(self, lanes, criteria=(), directives=()):
        return {"current": "1.3", "directives": list(directives),
                "milestones": [{"key": "1.3", "name": "1.3 收尾", "stalled": True, "open": 5, "gate": ["TON-1", "TON-2"], "lanes": lanes, "criteria": list(criteria)}]}

    def test_one_call_a_round_and_never_on_a_held_card(self):
        d1 = {"id": "D1", "effect": "hold", "text": "前端暂停", "scope": "界面迭代"}
        cards = [self.gate("TON-1", held=d1), self.gate("TON-2"), self.gate("TON-3")]
        core.nudge_planner(self.road({"agent_build": 1}, directives=[d1]), cards, self.roster, self.quota, {"agent": {}}, {}, self.store, T0)
        self.assertEqual([bool(c["proposal"]) for c in cards], [False, True, False])
        self.assertIn("负责人现行指示 D1：前端暂停", cards[1]["proposal"]["ask"])                 # the planner is told what not to plan

    def test_no_call_when_only_the_owner_or_the_main_session_can_move_it(self):
        cards = [self.gate("TON-1")]
        core.nudge_planner(self.road({"owner": 3, "main_session": 2}), cards, self.roster, self.quota, {"agent": {}}, {}, self.store, T0)
        self.assertIsNone(cards[0]["proposal"])
        core.nudge_planner(self.road({"owner": 3}, criteria=[{"id": "E8", "text": "升级回滚一次", "state": "没有工单承接"}]), cards, self.roster, self.quota, {"agent": {}}, {}, self.store, T0)
        self.assertIsNone(cards[0]["proposal"])                                                   # a criterion nobody carries is opened by the program (planner.py), nobody is called for it

    def test_any_agent_that_can_plan_is_called_when_the_architect_cannot(self):
        roster = {"agents": dict(self.roster["agents"], **{"Expert-Astra": {"id": "a2", "vendor": "codex", "machine": "winbox", "online": True, "max": 1, "model": "gpt-6.2-astra", "busy": False}})}
        roster["agents"]["Architect-Opus"] = dict(roster["agents"]["Architect-Opus"], online=False)
        cards = [self.gate("TON-1")]
        core.nudge_planner(self.road({"agent_build": 2}), cards, roster, {"fresh": True, "open": ["Claude", "Codex"]}, {"agent": {}}, {}, self.store, T0)
        self.assertEqual(cards[0]["proposal"]["agent"], "Expert-Astra")
        self.assertNotIn("建卡并挂到本卡下", cards[0]["proposal"]["ask"])


class NextProject(unittest.TestCase):
    RM = {"milestones": [{"key": "2.0", "gate": ["TON-2318"]}, {"key": "LC", "after": "2.0", "project": "学习软件", "gate": []}]}

    def test_the_next_project_joins_only_after_the_sign_off(self):
        self.assertEqual(core.next_projects(self.RM, {"road_done": ["1.5"], "project_ids": {"学习软件": "p-lc"}}), {})
        self.assertEqual(core.next_projects(self.RM, {"road_done": ["1.5", "2.0"], "project_ids": {"学习软件": "p-lc"}}), {"p-lc": "LC"})

    def test_what_stays_behind_shares_the_slots_the_roadmap_allows(self):
        road = {"current": "LC", "milestones": [{"key": "LC", "name": "转向 StudyApp", "keep": {"max": 2}}]}
        go = lambda cid, mk, active=(): {"id": cid, "milestone": mk, "active": list(active), "proposal": {"agent": "Builder-X", "kind": "继续做"}, "check": {"verdict": "go"}}
        cards = [go("TON-1", "2.0", ["Builder-Y"]), go("TON-2", None), go("TON-3", "2.0"), go("TON-4", "LC")]
        cards[0]["proposal"] = None
        core.maintenance_cap(road, cards)
        self.assertEqual([bool((c["proposal"] or {}).get("agent")) for c in cards], [False, True, False, True])     # one running + one handed out = 2; LC is not capped
        self.assertIn("只留 2 个并行", cards[2]["proposal"]["blocked"])
        road["milestones"][0]["keep"] = "少量维护力量，人数待定"                                                    # no number on the roadmap: no cap
        cards = [go("TON-%d" % i, "2.0") for i in range(5)]
        core.maintenance_cap(road, cards)
        self.assertTrue(all(c["proposal"].get("agent") for c in cards))

    def test_a_project_with_nothing_lined_up_gets_its_planner_called_on_the_roadmap_card(self):
        store = core.core_store.Store(":memory:")
        roster = {"agents": {"Architect-Opus": {"id": "a1", "vendor": "claude", "machine": "winbox", "online": True, "max": 1, "model": "m", "busy": False}}}
        road = {"current": "LC", "directives": [], "milestones": [{"key": "LC", "name": "转向 StudyApp", "project": "学习软件", "gate": [], "open": 0, "complete": False,
                                                                       "stalled": False, "lanes": {}, "criteria": []}]}
        root = {"id": "TON-2295", "assignee": "负责人", "active": [], "proposal": None, "metadata": {}, "held": None}
        core.nudge_planner(road, [root], roster, {"fresh": True, "open": ["Claude"]}, {"agent": {}}, {}, store, T0)
        self.assertEqual(root["proposal"]["agent"], "Architect-Opus")
        self.assertIn("主线按路线图转到「转向 StudyApp」", root["proposal"]["ask"])


class WhereTheDataLives(unittest.TestCase):
    def test_criteria_can_live_on_the_sign_off_card(self):
        md = {"roadmap": json.dumps({"milestones": [{"key": "2.0", "gate": ["TON-2318"], "criteria_on": "TON-2318"}, {"key": "1.3"}]}),
              "roadmap.c.2.0": json.dumps([{"id": "OLD", "text": "不该读到"}]), "roadmap.c.1.3": json.dumps([{"id": "A", "text": "四端收尾"}])}
        self.assertEqual(rmap.criteria_cards(md), ["TON-2318"])
        rm = rmap.parse(md, {"TON-2318": {"roadmap.criteria": json.dumps([{"id": "G1", "text": "装好到连上不超过 60 秒"}])}})
        self.assertEqual([[c["id"] for c in m["criteria"]] for m in rm["milestones"]], [["G1"], ["A"]])
        self.assertEqual(rmap.parse(md)["milestones"][0]["criteria"], [])            # the sign-off card could not be read: nothing is invented

    def test_only_recent_history_is_written_back(self):
        ds = []
        for i in range(6):
            rmap.add_directive(ds, "指示 %d" % i, T0, "focus", None, None, ["2.0"])
        for d in ds[:5]:
            rmap.end_directive(ds, d["id"], T0)
        kept = rmap.prune(ds)
        self.assertEqual([d["id"] for d in kept], ["D3", "D4", "D5", "D6"])            # the one in force and the last three ended
        self.assertEqual(rmap.next_id(kept), "D7")                                    # numbers are never reused


class MachineCapabilities(unittest.TestCase):
    def test_a_step_only_goes_where_the_machine_can_do_it(self):
        studio = {"platforms": ["apple", "any"], "caps": ["xcode", "tart-vm"]}
        newmbp = {"platforms": ["any"], "caps": []}
        self.assertTrue(core.machine_fits(studio, "any", False, ["tart-vm"]))
        self.assertFalse(core.machine_fits(newmbp, "any", False, ["tart-vm"]))      # reading code is fine anywhere, starting a VM is not
        self.assertTrue(core.machine_fits(newmbp, "apple", False, []))
        self.assertFalse(core.machine_fits(newmbp, "apple", True, []))
        self.assertFalse(core.machine_fits(studio, "apple", True, ["android-device"]))

    def test_two_macos_guests_fill_the_host(self):
        ci = "/usr/local/libexec/nbci/tart.app/Contents/MacOS/tart run --no-graphics --net-softnet nbci-macos-%s"
        linux = "/Users/studio/.local/opt/tart/tart.app/Contents/MacOS/tart run uk-node --no-graphics"
        self.assertEqual(core.busy_caps("studio", "\n".join([ci % "a", ci % "b", linux])), {"tart-vm"})
        self.assertEqual(core.busy_caps("studio", "\n".join([ci % "a", linux])), set())          # a Linux guest does not take a macOS slot
        self.assertEqual(core.busy_caps("oldmbp", "\n".join([ci % "a", ci % "b"])), set())        # only the machine this job runs on can be counted


if __name__ == "__main__":
    unittest.main()
