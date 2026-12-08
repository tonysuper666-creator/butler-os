#!/usr/bin/env python3
"""What keeps a team busy when the work does not fit one machine or one pair of hands: a step is cut into a packaging and a
run segment across machines, a locked device is named instead of silently blocking, cards nobody holds are picked up, the
agent is chosen by how hard the step is, parents and multi-exit cards go back to the planner, criteria are proven by a QA
answer, and the report counts real starts and deliveries.
Run: python3 -m unittest discover -s fleet/tests   (no network, no Multica)"""
import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="exits-test-")
os.environ.setdefault("DISPATCH_SHADOW_STATE", TMP)
os.environ.setdefault("DISPATCH_SHADOW_OUT", TMP)
os.environ.setdefault("MULTICA_WORKSPACE_ID", "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import core_store  # noqa: E402
import dispatch_shadow as core  # noqa: E402
import roadmap as rmap  # noqa: E402

T0 = dt.datetime(2026, 12, 6, 12, 0, tzinfo=dt.timezone.utc)
iso = core_store.iso
SHA = "ab" * 32


def agent(vendor, machine, model="gpt-6.2-sol", online=True, mx=1):
    return {"id": "id-%s-%s-%s" % (vendor, machine, model), "vendor": vendor, "machine": machine, "online": online, "max": mx, "model": model, "busy": False}


def fleet(studio_busy=()):
    return {"machines": {
        "studio": {"name": "Studio", "platforms": ["apple", "any"], "wip": 6, "caps": ["android-device", "xcode"], "busy": list(studio_busy), "squad": {"name": "Studio小队"}},
        "winbox": {"name": "WinBox", "platforms": ["windows", "android", "any"], "wip": 8, "caps": ["android-build", "android-emulator", "dotnet"], "busy": [], "squad": {"name": "WinBox小队"}}}}


ROSTER = {"agents": {
    "Builder-Sol-W": agent("codex", "winbox"), "Builder-Terra": agent("codex", "winbox", "gpt-6.1-terra"), "Builder-Astra": agent("codex", "winbox", "gpt-6.2-astra"),
    "Builder-Astra-S": agent("codex", "studio", "gpt-6.2-astra"), "QA-Neon-S": agent("antigravity", "studio", "gemini-4-neon"),
    "QA-Sonnet": agent("claude", "winbox", "claude-sonnet-5-5"), "Architect-Opus": agent("claude", "winbox", "claude-opus-5-5")}}
ROSTER["by_id"] = {v["id"]: k for k, v in ROSTER["agents"].items()}
QUOTA = {"fresh": True, "age_min": 5, "open": ["Claude", "Codex", "Gemini", "Grok"], "families": {}, "picks": {}, "order": ["Codex", "Gemini", "Claude"]}


def load():
    return {"agent": {}, "machine": {}}


def card(cid="TON-1", actor="agent_build", assignee="Builder-Sol-W", **kw):
    c = {"id": cid, "title": "安卓地图渲染减负", "status": "in_progress", "assignee": assignee, "assignee_vendor": (ROSTER["agents"].get(assignee) or {}).get("vendor"),
         "comments": [{"by": assignee, "at": "2026-12-06T08:00", "text": "草稿 PR 已开"}], "n_comments": 1, "active": [], "open_children": [], "runs": [], "tries": [],
         "facts": "PR #9：未合并，草稿", "idle_hours": 8.0, "idle_min": 480, "fp": "fp1", "desc": "", "metadata": {},
         "label": {"actor": actor, "verbatim": True, "evidence": "草稿 PR 已开", "next_action": "修掉卡顿并在平板上量帧时", "platform": "android", "must_run": True,
                   "needs": "none", "caps": ["android-build", "android-device"], "difficulty": "normal", "work": "engineering", "exits": ["agent"]}}
    c.update(kw)
    return c


def lease(work, agent_name, state="done", reason=None, at="2026-12-06T09:00:00Z"):
    return {"work": work, "agent": agent_name, "state": state, "reason": reason, "issued_at": at}


class SegmentsAcrossMachines(unittest.TestCase):
    def test_no_machine_has_it_all_so_the_step_is_cut_in_two(self):
        self.assertIsNone(core.stage_plan(["android-build"], fleet()))
        self.assertEqual(core.stage_plan(["android-device", "android-build"], fleet()), [["android-build"], ["android-device"]])
        self.assertIn("没有哪台机器具备", core.stage_plan(["gpu-rtx5090"], fleet()))
        self.assertIn("分不成", core.stage_plan(["android-build", "dotnet", "xcode"], fleet()))

    def test_a_capability_the_owner_keeps_back_is_not_handed_out_and_says_why(self):
        f = fleet()
        why = "WinBox 这项暂时不派，等负责人放行"
        f["machines"]["winbox"].update(reserved={"android-build": why}, busy=["android-build"])
        c = card()
        c["label"].update(caps=["android-build"])
        self.assertIn(why, core.propose(c, ROSTER, f, QUOTA, load())["blocked"])
        import json, tempfile, pathlib
        with tempfile.TemporaryDirectory() as d:
            old, core.MACHINES_FILE = core.MACHINES_FILE, pathlib.Path(d) / "m.json"
            try:
                core.MACHINES_FILE.write_text(json.dumps({"machines": {"tonii": {"caps": ["dotnet", "windows-real-machine"], "reserved": {"windows-real-machine": why, "xcode": "不是它的能力"}}}}))
                m = core.load_fleet()["machines"]["tonii"]
            finally:
                core.MACHINES_FILE = old
        self.assertEqual((m["busy"], m["reserved"]), (["windows-real-machine"], {"windows-real-machine": why}))

    def test_packaging_goes_to_the_build_machine_first(self):
        p = core.propose(card(), ROSTER, fleet(), QUOTA, load())
        self.assertEqual((p["agent"], p["machine"], p["kind"], p["stage"]["i"]), ("Builder-Sol-W", "winbox", core.STAGE_BUILD, 0))
        self.assertIn("--attachment", p["ask"])
        self.assertIn("SHA-256", p["ask"])

    def test_the_run_segment_needs_a_finished_packaging_lease_and_a_hash_on_the_card(self):
        c = card(tries=[lease(core.STAGE_BUILD, "Builder-Sol-W")])
        self.assertEqual(core.propose(c, ROSTER, fleet(), QUOTA, load())["kind"], core.STAGE_BUILD)          # ran, but left no package
        c["comments"].append({"by": "Builder-Sol-W", "at": "2026-12-06T09:30", "text": "产物：app.apk｜提交：1e45658｜SHA-256：%s" % SHA})
        p = core.propose(c, ROSTER, fleet(), QUOTA, load())
        self.assertEqual((p["agent"], p["machine"], p["kind"]), ("QA-Neon-S", "studio", core.STAGE_RUN))     # the machine with the tablet, another vendor first
        self.assertIn(SHA[:12], p["ask"])
        self.assertIn("Builder-Sol-W", p["ask"])
        for bad in (lease(core.STAGE_BUILD, "Builder-Sol-W", reason="空跑（12 秒就结束）"), lease(core.STAGE_BUILD, "Builder-Sol-W", state="failed"),
                    lease(core.STAGE_RUN, "QA-Neon-S"), lease(core.STAGE_BUILD, "Builder-Astra")):                 # empty, failed, already measured, or somebody else's hash
            c["tries"] = [bad]
            self.assertEqual(core.propose(c, ROSTER, fleet(), QUOTA, load())["kind"], core.STAGE_BUILD, bad)
        c["tries"] = [lease(core.STAGE_BUILD, "Builder-Sol-W", at="2026-12-06T10:00:00Z")]                         # the hash is older than this packaging run
        self.assertEqual(core.propose(c, ROSTER, fleet(), QUOTA, load())["kind"], core.STAGE_BUILD)

    def test_a_locked_tablet_is_named_and_never_worked_around(self):
        c = card(tries=[lease(core.STAGE_BUILD, "Builder-Sol-W")])
        c["comments"].append({"by": "Builder-Sol-W", "at": "2026-12-06T09:30", "text": "SHA-256：%s" % SHA})
        p = core.propose(c, ROSTER, fleet(studio_busy=["android-device"]), QUOTA, load())
        self.assertNotIn("agent", p)
        self.assertIn("安卓平板锁着屏，要负责人解锁", p["blocked"])
        self.assertEqual(core.idle_reasons([dict(c, proposal=p, check=None)])[0]["why"], "要负责人解锁安卓平板")
        self.assertTrue(core.device_locked("  isKeyguardShowing=true\n"))
        self.assertTrue(core.device_locked("mShowingDream=false mDreamingLockscreen=true"))
        self.assertFalse(core.device_locked("isKeyguardShowing=false mDreamingLockscreen=false"))

    def test_a_step_that_names_capabilities_goes_where_they_are_whatever_the_platform_word_says(self):
        c = card(actor="agent_qa")
        c["label"].update(caps=["android-device"], next_action="在平板上复看")
        self.assertEqual(core.propose(c, ROSTER, fleet(), QUOTA, load())["agent"], "QA-Neon-S")      # the tablet hangs on a Mac


class WhoTakesIt(unittest.TestCase):
    def test_a_card_nobody_holds_is_picked_up_after_six_hours(self):
        c = card(assignee="负责人", idle_hours=2.0, idle_min=120)
        c["label"].update(caps=[], platform="server", must_run=False)
        self.assertIn("闲置满 6 小时", core.propose(c, ROSTER, fleet(), QUOTA, load())["blocked"])
        free = card(assignee="无", idle_hours=0.2, idle_min=12)                                    # in nobody's name: ten minutes, in case whoever opened it is still writing
        free["label"].update(caps=[], platform="server", must_run=False)
        self.assertTrue(core.propose(free, ROSTER, fleet(), QUOTA, load())["agent"].startswith("Builder-"))
        self.assertIn("闲置满 10 分钟", core.propose(dict(free, idle_hours=0.1, idle_min=6), ROSTER, fleet(), QUOTA, load())["blocked"])
        c["idle_hours"], c["idle_min"] = 55.0, 3300
        p = core.propose(c, ROSTER, fleet(), QUOTA, load())
        self.assertTrue(p["agent"].startswith("Builder-"))
        self.assertIn("卡没有指派给 agent", p["reroute"])

    def test_the_agent_is_chosen_by_how_hard_the_step_is(self):
        c = card(assignee="无", idle_hours=10.0)
        c["label"].update(caps=[], platform="server", must_run=False)
        for difficulty, who in (("light", "Builder-Terra"), ("normal", "Builder-Sol-W"), ("hard", "Builder-Astra")):
            c["label"]["difficulty"] = difficulty
            self.assertEqual(core.propose(c, ROSTER, fleet(), QUOTA, load())["agent"], who, difficulty)
        c["label"]["difficulty"] = "light"                                         # the cheap model already failed here: one step up
        self.assertEqual(core.propose(c, ROSTER, fleet(), QUOTA, load(), frozenset({"Builder-Terra"}))["agent"], "Builder-Sol-W")
        c["label"]["difficulty"] = "hard"                                          # nobody that strong is free: a weaker one rather than nobody
        self.assertEqual(core.propose(c, ROSTER, fleet(), QUOTA, {"agent": {"Builder-Astra": 1, "Builder-Astra-S": 1}, "machine": {}})["agent"], "Builder-Sol-W")

    def test_an_assignee_that_can_work_keeps_its_card(self):
        c = card(assignee="Builder-Terra")
        c["label"].update(caps=[], difficulty="hard")
        self.assertEqual(core.propose(c, ROSTER, fleet(), QUOTA, load())["agent"], "Builder-Terra")


class CloseAndStructure(unittest.TestCase):
    def test_a_pr_closed_unmerged_next_to_a_merged_one_does_not_block_closing(self):
        c = card(actor="close", status="in_review", comments=[{"by": "QA-Neon-S", "at": "x", "text": "验收通过"}], facts="PR #469：已关闭未合并；PR #468：已合并（12-06 05:04）")
        self.assertIsNone(core.closable(c))
        c["facts"] = "PR #469：未合并，检查已过；PR #468：已合并（12-06 05:04）"
        self.assertIsNotNone(core.closable(c))

    def setUp(self):
        self.s = core_store.Store(Path(tempfile.mkdtemp(prefix="struct-")) / "core.db")

    def test_a_parent_with_no_open_children_goes_back_to_the_planner_once_a_day(self):
        c = card(actor="parent", assignee="Architect-Opus", idle_hours=9.0)
        core.nudge_structure([c], ROSTER, QUOTA, load(), {}, self.s, T0)
        self.assertEqual((c["proposal"]["agent"], c["proposal"]["mark"]), ("Builder-Astra", "struct:TON-1"))
        self.s.put("struct:TON-1", iso(T0))
        again = card(actor="parent", assignee="Architect-Opus", idle_hours=9.0)
        core.nudge_structure([again], ROSTER, QUOTA, load(), {}, self.s, T0 + dt.timedelta(hours=2))
        self.assertIsNone(again.get("proposal"))
        busy = card("TON-2", actor="parent", assignee="Architect-Opus", open_children=["TON-3"])
        core.nudge_structure([busy], ROSTER, QUOTA, load(), {}, self.s, T0)
        self.assertIsNone(busy.get("proposal"))

    def test_a_card_no_single_machine_can_do_is_sent_to_be_cut_by_machine(self):
        c = card(actor="agent_qa", assignee="无", idle_hours=1.0, proposal={"blocked": "没有一台机器同时具备 windows-arm64-real-machine、windows-real-machine，也分不成出包和实测两段"})
        core.nudge_structure([c], ROSTER, QUOTA, load(), {}, self.s, T0)
        self.assertEqual((c["proposal"]["agent"], c["proposal"]["kind"]), ("Builder-Astra", "规划"))
        self.assertIn("【后续】", c["proposal"]["ask"])
        gui = card("TON-7", actor="agent_qa", assignee="无", idle_hours=1.0, proposal={"blocked": core.NO_MACHINE + "：desktop-ui"})
        core.nudge_structure([gui], ROSTER, QUOTA, load(), {}, self.s, T0)
        self.assertEqual(gui["proposal"], {"blocked": core.NO_MACHINE + "：desktop-ui"})                    # nothing to cut: no machine offers it, so it is shown to the owner instead
        self.assertIn(core.NO_MACHINE, core.stage_plan(["desktop-ui"], fleet()))

    def test_a_card_that_needs_two_exits_is_sent_to_be_cut_and_one_exit_is_left_alone(self):
        c = card(actor="main_session", assignee="Builder-Sol-W", idle_hours=10.0)
        c["label"]["exits"] = ["prod", "release", "owner"]
        core.nudge_structure([c], ROSTER, QUOTA, load(), {}, self.s, T0)
        self.assertEqual(c["proposal"]["agent"], "Builder-Astra")
        self.assertIn("生产窗口", c["proposal"]["ask"])
        one = card("TON-5", actor="main_session", idle_hours=10.0)
        one["label"]["exits"] = ["prod"]
        held = card("TON-6", actor="owner", idle_hours=10.0, metadata={"core.hold": "1"})
        held["label"]["exits"] = ["prod", "owner"]
        core.nudge_structure([one, held], ROSTER, QUOTA, load(), {}, self.s, T0)
        self.assertIsNone(one.get("proposal"))
        self.assertIsNone(held.get("proposal"))

    def test_mixed_agent_and_one_gate_can_be_split_without_waiting_six_hours(self):
        for i, (actor, exit_kind) in enumerate((("owner", "owner"), ("main_session", "prod"), ("main_session", "release"))):
            with self.subTest(exit=exit_kind):
                c = card(f"TON-{70+i}", actor=actor, idle_hours=0.3, idle_min=18)
                c["label"]["exits"] = [exit_kind, "agent"]
                core.nudge_structure([c], ROSTER, QUOTA, load(), {}, self.s, T0)
                self.assertEqual(c["proposal"]["kind"], "规划")
                self.assertIn("保留真实依赖与门禁", c["proposal"]["ask"])
                self.assertIn("不重复索要已给的批准", c["proposal"]["ask"])
        for i, extra in enumerate(({"idle_hours": 0.1, "idle_min": 6}, {"open_children": ["TON-9"]}, {"metadata": {"core.hold": "1"}}, {"active": ["run"]})):
            c = card(f"TON-{80+i}", actor="owner", **extra)
            c["label"]["exits"] = ["owner", "agent"]
            core.nudge_structure([c], ROSTER, QUOTA, load(), {}, self.s, T0)
            self.assertIsNone(c.get("proposal"))


    def test_a_card_judged_finished_with_no_pass_on_it_gets_a_final_look_from_another_vendor(self):
        c = card(actor="close", status="in_review", assignee="Builder-Sol-W", comments=[{"by": "Builder-Sol-W", "at": "x", "text": "PR 已开，等复测"}],
                 facts="PR #468：已合并（12-06 05:04）", held=None)
        self.assertEqual(core.closable(c), core.LAST_WORD)
        core.nudge_close([c], ROSTER, QUOTA, load(), {}, self.s, T0)
        p = c["proposal"]
        self.assertTrue(p["agent"].startswith("QA-"))
        self.assertNotEqual(p["vendor"], "codex")                      # not the vendor that built it
        self.assertIn("验收通过", p["ask"])
        self.s.put(p["mark"], iso(T0))
        again = card(actor="close", status="in_review", comments=[{"by": "Builder-Sol-W", "at": "x", "text": "PR 已开，等复测"}], facts="PR #468：已合并（12-06 05:04）")
        core.nudge_close([again], ROSTER, QUOTA, load(), {}, self.s, T0 + dt.timedelta(hours=5))
        self.assertIsNone(again.get("proposal"))                       # once a day, not every round
        open_pr = card(actor="close", status="in_review", facts="PR #9：未合并，草稿")
        core.nudge_close([open_pr], ROSTER, QUOTA, load(), {}, self.s, T0)
        self.assertIsNone(open_pr.get("proposal"))                     # an open PR is not a missing verdict


class CriteriaAreProven(unittest.TestCase):
    def setUp(self):
        self.s = core_store.Store(Path(tempfile.mkdtemp(prefix="crit-")) / "core.db")
        self.rm = {"milestones": [{"key": "1.5", "criteria_on": "TON-2317", "criteria": [{"id": "1.5-E4", "text": "走公网入口登录", "cards": ["TON-2299"], "evidence": "总控日志"}]}]}
        self.road = {"milestones": [{"key": "1.5", "complete": False, "criteria": [{"id": "1.5-E4", "text": "走公网入口登录", "cards": ["TON-2299"], "evidence": "总控日志",
                                                                                 "state": "工单做完了，还没有达标证据"}]}]}
        self.written = []
        self.keep = core.mq
        core.mq = lambda *a, **k: (self.written.append(a) or {})
        os.environ.pop("DISPATCH_DRY", None)

    def tearDown(self):
        core.mq = self.keep

    def test_a_criterion_with_closed_cards_and_no_evidence_is_sent_to_qa_once_a_day(self):
        home = card("TON-2317", actor="main_session", assignee="Architect-Opus")
        core.verify_criteria(self.road, self.rm, [home], ROSTER, QUOTA, load(), {}, self.s, T0)
        self.assertEqual((home["proposal"]["agent"], home["proposal"]["kind"], home["proposal"]["mark"]), ("QA-Neon-S", core.CRIT_WORK, "crit:1.5-E4"))
        self.assertIn("【指标核对】1.5-E4：达标｜证据：", home["proposal"]["ask"])
        self.s.put("crit:1.5-E4", iso(T0))
        again = card("TON-2317", actor="main_session", assignee="Architect-Opus")
        core.verify_criteria(self.road, self.rm, [again], ROSTER, QUOTA, load(), {}, self.s, T0 + dt.timedelta(hours=3))
        self.assertIsNone(again.get("proposal"))

    def test_only_a_qa_agents_fixed_line_marks_a_criterion_met(self):
        say = lambda by, text: card("TON-2317", comments=[{"by": by, "at": "2026-12-06T11:00", "text": text}])
        self.assertEqual(core.intake_criteria([say("Builder-Sol-W", "【指标核对】1.5-E4：达标｜证据：TON-2299")], self.rm, ROSTER, self.s, T0), [])
        self.assertEqual(core.intake_criteria([say("QA-Neon-S", "我看差不多达标了")], self.rm, ROSTER, self.s, T0), [])
        out = core.intake_criteria([say("QA-Neon-S", "【指标核对】1.5-E4：未达标｜缺：tonii 上的 app_version 日志")], self.rm, ROSTER, self.s, T0)
        self.assertEqual(out[0]["kind"], "criterion_gap")
        self.assertIn("app_version", self.s.get("critgap:1.5-E4"))
        self.assertFalse(self.rm["milestones"][0]["criteria"][0].get("met"))
        out = core.intake_criteria([say("QA-Neon-S", "【指标核对】1.5-E4：达标｜证据：TON-2299 评论里的 app_version 日志，PR #264")], self.rm, ROSTER, self.s, T0)
        c = self.rm["milestones"][0]["criteria"][0]
        self.assertEqual((out[0]["kind"], c["met"], c["met_by"]), ("criterion_met", True, "QA-Neon-S"))
        self.assertEqual(self.written[-1][:6], ("issue", "metadata", "set", "TON-2317", "--key", "roadmap.criteria"))
        self.assertEqual(core.intake_criteria([say("QA-Neon-S", "【指标核对】1.5-E4：达标｜证据：TON-2299 评论里的 app_version 日志，PR #264")], self.rm, ROSTER, self.s, T0), [])   # read once


class RoadmapTellsTheTruth(unittest.TestCase):
    RM = {"goal": "g", "directives": [], "milestones": [
        {"key": "1.3", "name": "1.3", "due": "2026-12-05", "gate": ["G13"], "roots": [], "cards": [], "after": None, "keep": None, "criteria": []},
        {"key": "2.0", "name": "2.0", "due": "2026-12-12", "gate": ["G20"], "roots": [], "cards": [], "after": None, "keep": None,
         "criteria": [{"id": "2.0-1", "text": "x", "cards": ["A"]}, {"id": "2.0-9", "text": "y", "cards": []}]}]}

    def cards(self, up_status="in_progress"):
        mk = lambda cid, ms, status="in_progress", **kw: dict({"id": cid, "title": cid, "status": status, "milestone": ms, "lane": "agent_build", "needs": "none", "idle_hours": 1.0,
                                                           "running": True, "blocking": [], "closed_at": None}, **kw)
        closed = [mk("D%d" % i, "2.0", "done", closed_at=T0 - dt.timedelta(hours=3)) for i in range(8)]
        return [mk("G13", "1.3", up_status), mk("G20", "2.0"), mk("A", "2.0", "done", closed_at=T0 - dt.timedelta(hours=2)),
                mk("B", "2.0", title="一周无人值守演练", serves=["2.0-9"]), mk("C", "2.0", title="2.0-1 只是标题里提到")] + closed

    def test_a_version_is_not_fine_while_the_one_before_it_is_unsigned(self):
        out = {m["key"]: m for m in rmap.assess(self.RM, self.cards(), T0)}
        self.assertEqual(out["1.3"]["risk"], "late")
        self.assertEqual(out["2.0"]["risk"], "at_risk")
        self.assertIn("前面的 1.3（已超期", out["2.0"]["why"])
        self.assertEqual(out["2.0"]["upstream"][0]["key"], "1.3")

    def test_missing_evidence_is_a_risk_and_a_card_carries_a_criterion_by_its_metadata_not_its_title(self):
        out = {m["key"]: m for m in rmap.assess(self.RM, self.cards(up_status="done"), T0)}
        self.assertEqual(out["1.3"]["risk"], "done")
        crit = {x["id"]: x for x in out["2.0"]["criteria"]}
        self.assertEqual(crit["2.0-9"]["cards"], ["B"])                                  # linked by `roadmap.serves`
        self.assertEqual(crit["2.0-1"]["cards"], ["A"])                                  # C only has the id in its title: that links nothing
        self.assertEqual(crit["2.0-9"]["state"], "在做")
        self.assertEqual(crit["2.0-1"]["state"], "工单做完了，还没有达标证据")
        self.assertEqual((out["2.0"]["risk"], out["2.0"]["unproven"]), ("at_risk", ["2.0-1"]))


class RealOutput(unittest.TestCase):
    def test_counts_come_from_the_audit_trail_and_the_run_records(self):
        s = core_store.Store(Path(tempfile.mkdtemp(prefix="out-")) / "core.db")
        s.audit("dispatch", T0 - dt.timedelta(hours=2), "TON-1", "QA-Neon-S")
        s.audit("started", T0 - dt.timedelta(hours=2), "TON-1", "QA-Neon-S")
        s.audit("finished", T0 - dt.timedelta(minutes=30), "TON-1", "QA-Neon-S", secs=600)
        s.audit("finished", T0 - dt.timedelta(minutes=20), "TON-2", "QA-Sonnet", secs=10, note="空跑（10 秒就结束）")
        s.audit("dispatch", T0 - dt.timedelta(hours=30), "TON-9", "QA-Sonnet")
        c = card(runs=[{"id": "r1", "agent": "QA-Neon-S", "created": iso(T0 - dt.timedelta(hours=2)), "started": iso(T0 - dt.timedelta(hours=2)), "status": "completed", "secs": 600},
                       {"id": "r2", "agent": "Builder-Sol-W", "created": iso(T0 - dt.timedelta(minutes=5)), "started": iso(T0 - dt.timedelta(minutes=4)), "status": "running", "secs": None}])
        o = core.real_output(s, [c], ROSTER, {"merged": {"at": iso(T0), "rows": [iso(T0 - dt.timedelta(hours=3)), iso(T0 - dt.timedelta(minutes=10))]}}, T0)
        self.assertEqual((o["h24"]["dispatched"], o["h24"]["started"], o["h24"]["finished"], o["h24"]["empty_or_failed"], o["h24"]["pr_merged"]), (1, 1, 1, 1, 2))
        self.assertEqual((o["h1"]["dispatched"], o["h1"]["finished"], o["h1"]["pr_merged"], o["h1"]["runs_started_on_open_cards"]), (0, 1, 1, 1))
        self.assertEqual((o["working_now"], o["hours_since_start"], o["h24"]["work_minutes"]), (["Builder-Sol-W"], 0.1, 10))

    def test_idle_cards_are_grouped_by_the_reason_a_person_can_act_on(self):
        a = card("TON-1", actor="main_session"); a["label"]["needs"] = "prod"
        b = card("TON-2", actor="main_session"); b["label"]["needs"] = "prod"
        c = card("TON-3", actor="owner")
        d = card("TON-4", proposal={"agent": "Builder-Sol-W"}, check={"verdict": "go"})
        e = card("TON-5", runs=[{"status": "running", "agent": "x"}])
        g = core.idle_reasons([a, b, c, d, e])
        self.assertEqual([(x["why"], x["n"]) for x in g], [("等主会话的生产窗口", 2), ("等负责人本人（设备、账号、拍板）", 1), ("程序这一轮就派出去", 1)])
        self.assertTrue(core.exit_ready(dict(a, facts="PR #9：已合并（12-06 09:00）")))
        self.assertFalse(core.exit_ready(dict(a, facts="PR #9：已合并；PR #10：未合并，检查已过")))


if __name__ == "__main__":
    unittest.main()
