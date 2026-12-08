#!/usr/bin/env python3
"""Rules of the dispatch core that must never break: no double dispatch, no wrong close, no pass on unknown quota,
a start is only what the run records prove, failures are retried elsewhere and then set aside, and a restart loses nothing.
Run: python3 -m unittest discover -s fleet/tests   (no network, no Multica)"""
import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TMP = tempfile.mkdtemp(prefix="core-test-")
os.environ["DISPATCH_SHADOW_STATE"] = TMP
os.environ["DISPATCH_SHADOW_OUT"] = TMP
os.environ.setdefault("MULTICA_WORKSPACE_ID", "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import core_store  # noqa: E402
import dispatch_shadow as core  # noqa: E402

T0 = dt.datetime(2026, 12, 6, 12, 0, tzinfo=dt.timezone.utc)
iso = core_store.iso


def mins(n):
    return T0 + dt.timedelta(minutes=n)


def agent(vendor, machine, online=True, mx=1, busy=False):
    return {"id": "id-" + vendor + machine, "vendor": vendor, "machine": machine, "online": online, "max": mx, "model": "m", "busy": busy}


FLEET = {"machines": {
    "studio": {"name": "Studio", "platforms": ["apple", "any"], "wip": 2, "squad": {"name": "Studio小队"}},
    "winbox": {"name": "WinBox", "platforms": ["windows", "android", "any"], "wip": 8, "squad": {"name": "WinBox小队"}},
    "tonii": {"name": "5090", "platforms": ["windows", "any"], "wip": 4, "squad": {"name": "5090小队"}}}}
ROSTER = {"agents": {
    "Builder-Sol-W": agent("codex", "winbox"), "Builder-Neon-W": agent("antigravity", "winbox"), "Compute-Astra-T": agent("codex", "tonii"),
    "QA-Neon-S": agent("antigravity", "studio"), "QA-Sol-S": agent("codex", "studio"), "QA-Sonnet": agent("claude", "winbox"),
    "Coder-DeepSeek": agent("codebuddy", "winbox"), "Reviewer-Kimi": agent("codebuddy", "winbox"), "QA-Mystery": agent("newvendor", "winbox")}}
ROSTER["by_id"] = {v["id"]: k for k, v in ROSTER["agents"].items()}
QUOTA = {"fresh": True, "age_min": 5, "open": ["Claude", "Codex", "Gemini", "Grok"], "families": {}, "picks": {"reviewer": "Gemini>Codex>Claude"}, "order": ["Codex", "Gemini", "Claude"]}
NO_LOAD = {"agent": {}, "machine": {}}


def card(cid="TON-1", actor="agent_qa", assignee="Builder-Sol-W", **kw):
    c = {"id": cid, "title": "t", "status": "in_review", "assignee": assignee, "assignee_vendor": (ROSTER["agents"].get(assignee) or {}).get("vendor"),
         "comments": [{"by": assignee, "at": "2026-12-06T10:00", "text": "已提交，PR #9 请验收"}], "n_comments": 1, "active": [], "open_children": [], "runs": [],
         "facts": "PR #9：已合并（12-06 09:00）", "idle_hours": 2.0, "idle_min": 120, "fp": "fp1", "desc": "",
         "label": {"actor": actor, "verbatim": True, "evidence": "PR #9 请验收", "next_action": "独立验收 PR #9", "platform": "any", "must_run": False, "needs": "none"}}
    c.update(kw)
    return c


def run(agent_name, created, status, secs=None, trigger=None, why=""):
    return {"id": "run-%s-%s" % (agent_name, status), "agent": agent_name, "created": iso(created), "status": status, "started": iso(created), "secs": secs, "trigger": trigger, "why": why}


class StoreRules(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp(prefix="store-")) / "core.db"
        self.s = core_store.Store(self.path)

    def test_one_live_lease_per_card_even_after_restart(self):
        first = self.s.issue("TON-1", "QA-Neon-S", "studio", "验收", "fp", T0)
        self.assertIsNotNone(first)
        self.assertIsNone(self.s.issue("TON-1", "QA-Sol-S", "studio", "验收", "fp", mins(1)))
        again = core_store.Store(self.path)                     # the job was restarted
        self.assertIsNone(again.issue("TON-1", "QA-Sonnet", "winbox", "验收", "fp", mins(2)))
        self.assertEqual([l["id"] for l in again.live()], [first])
        again.mark(first, "done", mins(3))
        self.assertIsNotNone(again.issue("TON-1", "QA-Sol-S", "studio", "验收", "fp2", mins(4)))

    def test_second_failure_puts_the_agent_on_hold_and_a_start_clears_it(self):
        self.assertIsNone(self.s.agent_failed("QA-Neon-S", "没接单", T0))
        self.assertIsNotNone(self.s.agent_failed("QA-Neon-S", "没接单", mins(5)))
        self.assertIn("QA-Neon-S", self.s.agents_on_hold(mins(10)))
        self.assertNotIn("QA-Neon-S", self.s.agents_on_hold(mins(50)))      # 30 minutes, then it may try again
        self.s.agent_ok("QA-Neon-S")
        self.assertEqual(self.s.agents_on_hold(mins(6)), {})

    def test_audit_trail_survives_restart(self):
        self.s.audit("dispatch", T0, "TON-1", "QA-Neon-S", "studio", lease=1)
        got = core_store.Store(self.path).actions(mins(-1))
        self.assertEqual((got[0]["kind"], got[0]["card"], got[0]["lease"]), ("dispatch", "TON-1", 1))


class StartIsProvenByRuns(unittest.TestCase):
    def lease(self, state="pending", comment_id=None):
        return {"id": 7, "card": "TON-1", "agent": "QA-Neon-S", "machine": "studio", "state": state, "issued_at": iso(T0), "comment_id": comment_id}

    def test_no_run_yet_is_not_a_start(self):
        self.assertIsNone(core.settle_lease(self.lease(), card(), True, mins(2)))
        self.assertEqual(core.settle_lease(self.lease(), card(), True, mins(4))["state"], "no_start")

    def test_offline_runtime_fails_at_once(self):
        self.assertEqual(core.settle_lease(self.lease(), card(), False, mins(1))["state"], "no_start")

    def test_an_older_run_of_the_same_agent_does_not_count(self):
        c = card(runs=[run("QA-Neon-S", mins(-30), "completed", 600)])
        self.assertEqual(core.settle_lease(self.lease(), c, True, mins(4))["state"], "no_start")

    def test_running_run_is_a_start(self):
        c = card(runs=[run("QA-Neon-S", mins(1), "running")])
        self.assertEqual(core.settle_lease(self.lease(), c, True, mins(2))["state"], "running")

    def test_run_matched_by_trigger_comment(self):
        c = card(runs=[run("QA-Neon-S", mins(-5), "running", trigger="c-1")])
        self.assertEqual(core.settle_lease(self.lease(comment_id="c-1"), c, True, mins(2))["state"], "running")

    def test_queued_too_long_is_cancelled_and_counts_as_no_start(self):
        c = card(runs=[run("QA-Neon-S", mins(1), "queued")])
        self.assertIsNone(core.settle_lease(self.lease(), c, True, mins(10)))
        v = core.settle_lease(self.lease(), c, True, mins(25))
        self.assertEqual((v["state"], v["cancel"]), ("no_start", "run-QA-Neon-S-queued"))

    def test_finished_failed_and_empty_runs(self):
        done = core.settle_lease(self.lease("running"), card(runs=[run("QA-Neon-S", mins(1), "completed", 900)]), True, mins(20))
        self.assertEqual((done["state"], done["reason"]), ("done", None))
        empty = core.settle_lease(self.lease("running"), card(runs=[run("QA-Neon-S", mins(1), "completed", 12)]), True, mins(3))
        self.assertTrue(empty["reason"].startswith("空跑"))
        bad = core.settle_lease(self.lease("running"), card(runs=[run("QA-Neon-S", mins(1), "failed", 20, why="agent_error.provider_quota_limit")]), True, mins(3))
        self.assertEqual((bad["state"], bad["reason"]), ("failed", "agent_error.provider_quota_limit"))

    def test_a_quick_answer_is_an_answer_and_a_short_wake_up_after_a_long_run_is_not_empty(self):
        at = iso(mins(2))[:16]
        quick = card(runs=[run("QA-Neon-S", mins(1), "completed", 35)], comments=[{"by": "QA-Neon-S", "at": at, "text": "验收通过。依据：PR #9 已合并，三项条件齐。"}])
        v = core.settle_lease(dict(self.lease("running"), work="验收"), quick, True, mins(3))
        self.assertEqual((v["state"], v["reason"]), ("done", None))
        woke = card(runs=[run("QA-Neon-S", mins(1), "completed", 600), dict(run("QA-Neon-S", mins(12), "completed", 39), id="run-wake")])
        v = core.settle_lease(self.lease("running"), woke, True, mins(14))
        self.assertEqual((v["reason"], v["secs"]), (None, 639))
        silent = core.settle_lease(self.lease("running"), card(runs=[run("QA-Neon-S", mins(1), "completed", 35)]), True, mins(3))
        self.assertTrue(silent["reason"].startswith("空跑"))

    def test_a_plan_or_a_verdict_that_mentions_what_cannot_be_done_is_not_a_hand_back(self):
        self.assertFalse(core.handed_back("规划", "规划结果：核心一步是在前台重跑，只能由主会话做，agent 做不了。脚本准备 agent 可以先做"))
        self.assertTrue(core.handed_back("规划", "【L12】做不了：这台机器读不到仓库，请改派"))
        self.assertFalse(core.handed_back("验收", "**部分通过，正式核心路径仍阻塞，不签发。** 真机部分无法完成"))
        self.assertFalse(core.handed_back("验收", "退回（第 1 次）：目标 1 没达标，8443 未实测"))
        self.assertTrue(core.handed_back("验收", "做不了：按跨厂验收规则不得验收同属 Antigravity 的 Builder-Neon-W 所提 PR，请改派"))
        self.assertTrue(core.handed_back("验收", "真机复跑阻塞：系统 VPN 尚未授权，按规则止步，无法继续"))
        self.assertTrue(core.handed_back("继续做", "L313：代码已交付 PR #564；真机部分请改派"))
        self.assertFalse(core.handed_back("继续做", "结果：达到本机验收，退出码 0"))
        # TON-2743: sent to the same machine six times, each answer asked the program for another machine in words it did not read
        for said in ("结果：未达到（升级对照 0/1）。在 WinBox 执行 `computer.py route --target android`，退出码 0，返回 `refuse: 没有接着的安卓设备或模拟器`；按派单止步，请程序改派可用模拟器机位。",
                     "结果：未达到。本轮仍落在 WinBox，模拟器不在；请程序重新调度可用模拟器机位。",
                     "结果：未达到。`computer.py route --target android` 返回 `refuse: 没有接着的安卓设备或模拟器`，升级对照未验证。",
                     "按要求止步，请调度程序改派至实际有可用安卓模拟器的机位。"):
            self.assertTrue(core.handed_back("继续做", said), said)
        self.assertFalse(core.handed_back("继续做", "结果：达到。前台路由先返回 `refuse: 有人正在用这台机器`，改走后台方式做完，四项全过，退出码 0。"))
        self.assertFalse(core.refused("请调度核心关单：PR 已合并，验收已过。"))
        # a pass that also says another card of the batch belongs on another machine is a pass (checker's input, TON-2798)
        aside = "结果：达到，四项全过。顺带：同批的 TON-2801 需要安卓真机，请程序重新调度到 Studio。"
        self.assertFalse(core.handed_back("继续做", aside))
        self.assertFalse(core.handed_back("验收", aside))
        self.assertTrue(core.handed_back("继续做", "结果：部分达到，两项过了。第三项需要安卓真机，请程序重新调度到 Studio。"))
        # ... and asking the main session or the owner for another machine is a hand-back like asking the program
        for said in ("这台机器上没有接着的安卓设备或模拟器，请主会话改派到有模拟器的机位。", "这台机器没有 Xcode，请负责人改派。", "请主会话重新调度到 Studio。"):
            self.assertTrue(core.handed_back("继续做", said), said)
        self.assertFalse(core.handed_back("验收", "结果：未达到。第 2 项在真机上复现了闪退，本机无法继续往下测"))      # a verdict, not a hand-back
        # agents name the card they are on as well (second check, TON-2798): asking for that one to go elsewhere is a hand-back
        own = "结果：达到，四项全过。剩下 TON-2743 的安卓真机部分在这台机器上做不了，请程序改派到 Studio。"
        self.assertTrue(core.handed_back("继续做", own))
        self.assertTrue(core.handed_back("继续做", own, "TON-2743"))
        named = "结果：达到，四项全过。TON-2743 还需要安卓真机，请程序改派到 Studio。"
        self.assertTrue(core.handed_back("继续做", named, "TON-2743"))
        self.assertFalse(core.handed_back("继续做", named, "TON-2801"))
        self.assertTrue(core.handed_back("继续做", "结果：达到，四项全过。TON-2743 和同批的 TON-2801 都还需要安卓真机，请程序改派到 Studio。", "TON-2743"))
        self.assertFalse(core.handed_back("继续做", aside, "TON-2743"))
        # third check (TON-2798): the other card named one sentence earlier; another card named only to compare this one with
        self.assertFalse(core.handed_back("继续做", "结果：达到，四项全过。下一张 TON-2800 需要安卓真机。请程序改派到 Studio。", "TON-2743"))
        self.assertTrue(core.handed_back("继续做", "结果：达到，四项全过。本卡的实测部分和 TON-2800 一样需要安卓真机，请程序改派到 Studio。", "TON-2743"))
        self.assertTrue(core.handed_back("继续做", "结果：达到，四项全过。TON-2743 的安卓部分还没测。请程序改派到 Studio。", "TON-2743"))
        self.assertTrue(core.handed_back("继续做", "结果：达到，四项全过。TON-2800 已经做完。\n请程序改派到 Studio。", "TON-2743"))      # a new paragraph: not about that card
        self.assertTrue(core.handed_back("继续做", "结果：达到，四项全过。请程序改派到 Studio。", "TON-2743"))

    def test_a_checker_that_said_same_vendor_keeps_its_whole_vendor_off_the_card(self):
        c = card(comments=[{"by": "Builder-Sol-W", "at": "2026-12-06T10:00", "text": "截图已补，PR #9 请验收"},
                           {"by": "QA-Neon-S", "at": "2026-12-06T10:05", "text": "做不了：PR #9 由同属 Antigravity 的 Builder-Neon-W 提交，按跨厂验收规则请改派"}])
        self.assertEqual(core.qa_author_vendors(c, ROSTER), {"codex", "antigravity"})
        ok = card(comments=[{"by": "Builder-Sol-W", "at": "2026-12-06T10:00", "text": "PR #9 请验收"},
                            {"by": "QA-Neon-S", "at": "2026-12-06T10:05", "text": "验收通过：异厂复核，与作者不同厂"}])
        self.assertEqual(core.qa_author_vendors(ok, ROSTER), {"codex"})

    def test_closed_card_ends_the_lease(self):
        self.assertEqual(core.settle_lease(self.lease(), None, True, mins(1))["state"], "done")


class MatcherRules(unittest.TestCase):
    def test_stale_or_unknown_quota_passes_nothing(self):
        stale = core.read_allocation({"as_of": iso(mins(-31)), "agents": [{"id": "Codex", "assign_now": True}]}, T0)
        self.assertEqual((stale["fresh"], stale["open"]), (False, []))
        p = core.propose(card(), ROSTER, FLEET, stale, NO_LOAD)
        self.assertIn("额度记录不是最新的", p["blocked"])
        fresh = core.read_allocation({"as_of": iso(mins(-5)), "agents": [{"id": "Codex", "assign_now": True}, {"id": "Gemini", "assign_now": False}]}, T0)
        self.assertEqual(fresh["open"], ["Codex"])

    def test_codebuddy_and_unknown_vendors_are_never_picked(self):
        for q in (QUOTA, dict(QUOTA, open=QUOTA["open"] + ["CodeBuddy"])):
            roster = {"agents": {k: v for k, v in ROSTER["agents"].items() if k in ("Builder-Sol-W", "Coder-DeepSeek", "Reviewer-Kimi", "QA-Mystery")}}
            roster["agents"]["QA-Hunyuan"] = agent("codebuddy", "winbox")
            p = core.propose(card(), roster, FLEET, q, NO_LOAD)
            self.assertNotIn("agent", p)

    def test_qa_goes_to_another_vendor(self):
        p = core.propose(card(assignee="Builder-Sol-W"), ROSTER, FLEET, QUOTA, NO_LOAD)
        self.assertEqual(p["agent"], "QA-Neon-S")                   # not QA-Sol-S: same vendor as the author
        self.assertNotEqual(p["vendor"], "codex")

    def test_seats_whose_client_waits_for_a_quiet_moment_get_no_new_work_and_the_others_do(self):
        core.CLIENT_YIELDS.update({"studio:agy": "2026-12-06T10:25:00Z"})
        try:
            self.assertEqual(core.propose(card(assignee="Builder-Sol-W"), ROSTER, FLEET, QUOTA, NO_LOAD)["agent"], "QA-Sonnet")   # not QA-Neon-S: its client is due an update
        finally:
            core.CLIENT_YIELDS.clear()
        self.assertEqual(core.propose(card(assignee="Builder-Sol-W"), ROSTER, FLEET, QUOTA, NO_LOAD)["agent"], "QA-Neon-S")

    def test_machine_cap_and_agent_cap_hold(self):
        load = {"agent": {}, "machine": {"studio": 2}}
        self.assertEqual(core.propose(card(), ROSTER, FLEET, QUOTA, load)["agent"], "QA-Sonnet")
        load = {"agent": {"QA-Neon-S": 1, "QA-Sonnet": 1}, "machine": {}}
        self.assertIn("blocked", core.propose(card(), ROSTER, FLEET, QUOTA, load))

    def test_failed_agents_are_avoided_and_held_agents_skipped(self):
        p = core.propose(card(), ROSTER, FLEET, QUOTA, NO_LOAD, frozenset({"QA-Neon-S"}))
        self.assertEqual(p["agent"], "QA-Sonnet")
        p = core.propose(card(), ROSTER, FLEET, QUOTA, NO_LOAD, frozenset(), {"QA-Neon-S": {"hold_until": iso(mins(30))}, "QA-Sonnet": {"hold_until": iso(mins(30))}})
        self.assertIn("blocked", p)

    def test_build_card_is_rerouted_when_its_agent_cannot_work(self):
        roster = {"agents": dict(ROSTER["agents"], **{"Builder-Sol-W": agent("codex", "winbox", online=False)})}
        c = card(actor="agent_build", status="in_progress")
        p = core.propose(c, roster, FLEET, QUOTA, NO_LOAD)
        self.assertEqual((p["agent"], bool(p["reroute"])), ("Compute-Astra-T", True))      # same vendor first
        full = core.propose(c, ROSTER, FLEET, QUOTA, {"agent": {"Builder-Sol-W": 1}, "machine": {}})
        self.assertIn("agent 已满", full["blocked"])                                       # busy is not a reason to move the work
        roster["agents"]["Architect-Opus"] = agent("claude", "winbox", online=False)
        plan = core.propose(card(actor="agent_build", assignee="Architect-Opus"), roster, FLEET, QUOTA, NO_LOAD)
        self.assertIn("Architect-Opus", plan["blocked"])                                   # planning is not handed to a builder
        gate = core.propose(card(actor="agent_build", assignee="Release-Opus"), dict(roster, agents=dict(roster["agents"], **{"Release-Opus": agent("claude", "studio")})), FLEET, QUOTA, NO_LOAD)
        self.assertIn("职能角色", gate["blocked"])                                         # the release gate is never started by the core

    def test_a_step_a_function_roles_machine_can_never_run_goes_to_a_builder_that_can(self):
        fleet = {"machines": dict(FLEET["machines"], studio=dict(FLEET["machines"]["studio"], caps=["xcode", "tart-vm"]))}
        roster = {"agents": dict(ROSTER["agents"], **{"Architect-Opus": agent("claude", "winbox"), "Builder-Opus": agent("claude", "studio")})}
        c = card(actor="agent_build", assignee="Architect-Opus", status="in_progress")
        c["assignee_vendor"] = "claude"
        c["label"].update(platform="apple", must_run=True, caps=["xcode", "tart-vm"], next_action="补齐 Mac 端并用虚拟机验证登录")
        p = core.propose(c, roster, fleet, QUOTA, NO_LOAD)
        self.assertEqual(p.get("agent"), "Builder-Opus")                                   # the architect's Windows machine has no Xcode and never will
        self.assertIn("机器不具备该平台或能力", p["reroute"])


    def test_a_full_machine_is_skipped_and_another_one_with_a_free_slot_takes_the_step(self):
        fleet = {"machines": {"studio": {"name": "Studio", "platforms": ["apple", "any"], "wip": 6, "caps": ["tart-vm", "xcode"], "busy": ["tart-vm"], "squad": {"name": "Studio小队"}},
                              "oldmbp": {"name": "旧MBP", "platforms": ["apple", "any"], "wip": 6, "caps": ["tart-vm", "xcode"], "busy": [], "squad": {"name": "旧MBP小队"}}}}
        roster = {"agents": {"Builder-Astra-S": agent("codex", "studio"), "Builder-Astra-M": agent("codex", "oldmbp")}}
        c = card(actor="agent_build", assignee="Builder-Astra-S", assignee_vendor="codex")
        c["label"].update(platform="apple", must_run=True, caps=["tart-vm"], next_action="在干净虚拟机里补截图")
        p = core.propose(c, roster, fleet, QUOTA, {"agent": {}, "machine": {}})
        self.assertEqual((p["agent"], p["reroute"]), ("Builder-Astra-M", "Builder-Astra-S：机器上的虚拟机机位全占着"))
        del roster["agents"]["Builder-Astra-M"]
        self.assertEqual(core.propose(c, roster, fleet, QUOTA, {"agent": {}, "machine": {}})["blocked"], "Builder-Astra-S：机器上的虚拟机机位全占着")
        c["label"]["caps"] = ["xcode"]                                                   # a step that needs no VM is not affected
        self.assertEqual(core.propose(c, roster, fleet, QUOTA, {"agent": {}, "machine": {}})["agent"], "Builder-Astra-S")


class StandbyTier(unittest.TestCase):
    """Claude, Codex and Gemini closed together used to stop every engineering card: no Grok seat was a builder."""
    def setUp(self):
        self.roster = {"agents": dict(ROSTER["agents"], **{"Draft-Grok": dict(agent("grok", "winbox"), model="grok-4.7"),
                                                             "Draft-Grok-T": dict(agent("grok", "tonii"), model="grok-9")})}
        self.closed = dict(QUOTA, open=["Grok"])
        core.PASSED.clear()
        core.PASSED.add("grok-4.7")

    def tearDown(self):
        core.PASSED.clear()

    def build(self, **label):
        c = card(actor="agent_build", status="in_progress")
        c["label"].update({"work": "engineering", "difficulty": "normal"}, **label)
        return c

    def test_a_routine_card_goes_to_a_standby_seat_that_passed_its_own_tasks(self):
        p = core.propose(self.build(), self.roster, FLEET, self.closed, NO_LOAD)
        self.assertEqual((p.get("agent"), p.get("standby")), ("Draft-Grok", True))       # grok-9 never passed anything: not that seat

    def test_not_while_any_main_vendor_is_open_and_not_on_a_stale_record(self):
        p = core.propose(self.build(), self.roster, FLEET, dict(QUOTA, open=["Gemini", "Grok"]), NO_LOAD)
        self.assertEqual(p.get("agent"), "Builder-Neon-W")
        p = core.propose(self.build(), self.roster, FLEET, dict(self.closed, fresh=False, open=[]), NO_LOAD)
        self.assertIsNone(p.get("agent"))

    def test_hard_security_interface_and_failed_cards_stay_put(self):
        for label in ({"difficulty": "hard"}, {"work": "security"}, {"work": "frontend"}, {"caps": ["desktop-ui"]}):
            self.assertIsNone(core.propose(self.build(**label), self.roster, FLEET, self.closed, NO_LOAD).get("agent"), label)
        self.assertIsNone(core.propose(self.build(), self.roster, FLEET, self.closed, NO_LOAD, avoid=frozenset({"Builder-Neon-W"})).get("agent"))

    def test_codebuddy_stays_stopped_even_then(self):
        core.PASSED.clear()
        p = core.propose(self.build(), self.roster, FLEET, dict(self.closed, open=["Grok", "CodeBuddy"]), NO_LOAD)
        self.assertIsNone(p.get("agent"))
        self.assertIn("备用工位的型号没过分级真题", p["blocked"])

    def test_what_it_built_is_verified_by_another_vendor_and_not_closed_before(self):
        c = card(metadata={"core.standby": "x"}, assignee="Draft-Grok", assignee_vendor="grok", built_vendor="grok")
        p = core.propose(c, self.roster, FLEET, QUOTA, NO_LOAD)
        self.assertNotEqual(self.roster["agents"][p["agent"]]["vendor"], "grok")
        self.assertEqual(p["want_tier"], 3)
        done = card(metadata={"core.standby": "x"}, built_vendor="grok", idle_min=45,
                    comments=[{"by": "QA-Sonnet", "at": "2026-12-06T11:00", "text": "验收通过"}])
        done["label"]["actor"] = "close"
        self.assertEqual(core.closable(done), "降级派工做的卡，要别家厂商验收过才关")
        done["runs"] = [run("Draft-Grok", mins(-90), "completed", 300), run("QA-Sonnet", mins(-60), "completed", 200)]
        done["cross_checked"] = core.cross_checked(done, self.roster)
        self.assertIsNone(core.closable(done))
        done["runs"] = [run("Draft-Grok", mins(-90), "completed", 300), run("Draft-Grok-T", mins(-60), "completed", 200)]
        self.assertFalse(core.cross_checked(done, self.roster))



class SpareTier(unittest.TestCase):
    """Quota first (owner 12-07, "别额度都消耗不掉"): Grok sat at 21% of its week while Codex was at 96% and Claude at 89%,
    because its seats only built once all three main vendors had stopped. While a standby family has more room left than
    every open main family, its passed seats take new small ordinary cards first, under the standby rules."""
    def setUp(self):
        self.roster = {"agents": dict(ROSTER["agents"], **{"Draft-Grok": dict(agent("grok", "winbox"), model="grok-4.7"),
                                                             "Draft-Grok-T": dict(agent("grok", "tonii"), model="grok-9")})}
        core.PASSED.clear()
        core.PASSED.add("grok-4.7")

    def tearDown(self):
        core.PASSED.clear()

    @staticmethod
    def quota(grok=21.0, codex=96.0, claude=89.0, gemini=62.2):
        fams = {k: {"assign_now": True, "used_pct": v} for k, v in (("Grok", grok), ("Codex", codex), ("Claude", claude), ("Gemini", gemini)) if v is not None}
        return dict(QUOTA, families=fams)

    def new(self, **label):
        c = card(actor="agent_build", status="todo", comments=[], n_comments=0)
        c["label"].update({"work": "engineering", "difficulty": "normal"}, **label)
        return c

    def test_a_new_routine_card_goes_to_the_family_with_room_to_spare(self):
        p = core.propose(self.new(), self.roster, FLEET, self.quota(), NO_LOAD)
        self.assertEqual((p.get("agent"), p.get("standby"), p.get("spare")), ("Draft-Grok", True, ["Grok"]))   # grok-9 never passed: not that seat
        self.assertIn(core.SPARE_WHY, p["reroute"])
        for work in ("docs", "verify"):
            self.assertEqual(core.propose(self.new(work=work), self.roster, FLEET, self.quota(), NO_LOAD).get("agent"), "Draft-Grok", work)

    def test_only_while_it_has_more_room_than_every_main_vendor_and_the_numbers_are_known(self):
        for q in (self.quota(grok=70.0), self.quota(grok=86.0, codex=99.0, claude=99.0, gemini=99.0), self.quota(gemini=None),
                  dict(self.quota(), fresh=False, open=[])):
            p = core.propose(self.new(), self.roster, FLEET, q, NO_LOAD)
            self.assertNotEqual(p.get("agent"), "Draft-Grok", q)
            self.assertFalse(p.get("spare"), q)

    def test_hard_security_interface_desktop_and_failed_cards_stay_with_their_builder(self):
        for label in ({"difficulty": "hard"}, {"work": "security"}, {"work": "frontend"}, {"caps": ["desktop-ui"]}):
            p = core.propose(self.new(**label), self.roster, FLEET, self.quota(), NO_LOAD)
            self.assertNotEqual(p.get("agent"), "Draft-Grok", label)       # desktop work: no fixture machine has the desk, so nobody
            self.assertFalse(p.get("spare"), label)
        p = core.propose(self.new(), self.roster, FLEET, self.quota(), NO_LOAD, avoid=frozenset({"Draft-Grok"}))
        self.assertEqual(p.get("agent"), "Builder-Sol-W")

    def test_work_already_under_way_and_pinned_cards_stay_put(self):
        going = self.new()
        going.update(status="in_progress", runs=[run("Builder-Sol-W", mins(-30), "completed", 300)])
        self.assertEqual(core.propose(going, self.roster, FLEET, self.quota(), NO_LOAD).get("agent"), "Builder-Sol-W")
        pinned = self.new()
        pinned["metadata"] = {"core.pin_agent": "Builder-Sol-W"}
        named = self.new(next_action="Builder-Sol-W 接着补测试")
        built = self.new()
        built["built_by"] = "Builder-Sol-W"
        for c in (pinned, named, built):
            p = core.propose(c, self.roster, FLEET, self.quota(), NO_LOAD)
            self.assertNotEqual(p.get("agent"), "Draft-Grok")
            self.assertFalse(p.get("spare"))

    def test_what_it_builds_is_still_verified_by_another_vendor(self):
        c = card(metadata={"core.standby": "x"}, assignee="Draft-Grok", assignee_vendor="grok", built_vendor="grok")
        p = core.propose(c, self.roster, FLEET, self.quota(), NO_LOAD)
        self.assertNotEqual(self.roster["agents"][p["agent"]]["vendor"], "grok")

    def test_an_ordinary_check_goes_to_the_spare_familys_verifier_first(self):
        roster = {"agents": dict(self.roster["agents"], **{"QA-Grok-W": dict(agent("grok", "winbox"), model="grok-4.7")})}
        self.assertEqual(core.propose(card(), roster, FLEET, self.quota(), NO_LOAD)["agent"], "QA-Grok-W")
        self.assertNotEqual(core.propose(card(), roster, FLEET, self.quota(grok=70.0), NO_LOAD)["agent"], "QA-Grok-W")
        hard = card()
        hard["label"]["difficulty"] = "hard"
        sec = card()
        sec["label"]["work"] = "security"
        for c in (hard, sec):
            self.assertNotEqual(core.propose(c, roster, FLEET, self.quota(), NO_LOAD)["agent"], "QA-Grok-W")
        own = card(assignee="Draft-Grok", assignee_vendor="grok", built_vendor="grok")
        self.assertNotEqual(roster["agents"][core.propose(own, roster, FLEET, self.quota(), NO_LOAD)["agent"]]["vendor"], "grok")

    def test_a_check_only_goes_ahead_to_a_passed_verifier_and_not_on_interface_work_or_after_a_failure(self):
        unpassed = {"agents": dict(self.roster["agents"], **{"QA-Grok-W": dict(agent("grok", "winbox"), model="grok-9")})}
        self.assertNotEqual(core.propose(card(), unpassed, FLEET, self.quota(), NO_LOAD)["agent"], "QA-Grok-W")
        roster = {"agents": dict(self.roster["agents"], **{"QA-Grok-W": dict(agent("grok", "winbox"), model="grok-4.7")})}
        front = card()
        front["label"]["work"] = "frontend"
        self.assertNotEqual(core.propose(front, roster, FLEET, self.quota(), NO_LOAD)["agent"], "QA-Grok-W")
        # someone already failed on it: no spare jump (the Gemini verifier at 62% stays first; the older headroom rule only
        # acts when the first verifier's family is past 75%)
        self.assertEqual(core.propose(card(), roster, FLEET, self.quota(), NO_LOAD)["agent"], "QA-Grok-W")
        self.assertEqual(core.propose(card(), roster, FLEET, self.quota(), NO_LOAD, avoid=frozenset({"QA-Mystery"}))["agent"], "QA-Neon-S")

    def test_the_ceiling_is_exclusive(self):
        p = core.propose(self.new(), self.roster, FLEET, self.quota(grok=85.0, codex=99.0, claude=99.0, gemini=99.0), NO_LOAD)
        self.assertFalse(p.get("spare"))

    def with_minimax(self, minimax=1.0, **kw):
        q = self.quota(**kw)
        q["families"]["MiniMax"] = {"assign_now": True, "used_pct": minimax}
        return dict(q, open=QUOTA["open"] + ["MiniMax"])

    def test_a_cheaper_main_family_with_more_room_does_not_take_grok_out_of_spare_work(self):
        # 12-07 16:4xZ: MiniMax joined the main families at 1% and Grok, at 23%, no longer had "more room than every main vendor"
        p = core.propose(self.new(), self.roster, FLEET, self.with_minimax(), NO_LOAD)
        self.assertEqual((p.get("agent"), p.get("spare")), ("Draft-Grok", ["Grok", "MiniMax"]))
        self.assertEqual(core.spare_families(self.with_minimax(minimax=90.0)), {"Grok"})
        self.assertEqual(core.spare_families(dict(self.with_minimax(), open=QUOTA["open"] + ["MiniMax", "CodeBuddy"],
                                                  families=dict(self.with_minimax()["families"], CodeBuddy={"assign_now": True, "used_pct": 1.0}))),
                         {"Grok", "MiniMax"})

    def test_a_passed_builder_of_the_cheaper_family_takes_routine_new_cards_first_under_the_spare_rules(self):
        roster = {"agents": dict(self.roster["agents"], **{"Builder-M4-W": dict(agent("minimax", "winbox"), model="MiniMax-M4")})}
        core.PASSED.clear()                                        # Grok's seats not passed here: only the MiniMax builder can jump
        self.assertNotEqual(core.propose(self.new(), roster, FLEET, self.with_minimax(), NO_LOAD).get("agent"), "Builder-M4-W")
        core.PASSED.add("minimax-m4")
        p = core.propose(self.new(), roster, FLEET, self.with_minimax(), NO_LOAD)
        self.assertEqual((p.get("agent"), p.get("standby"), p.get("spare")), ("Builder-M4-W", True, ["Grok", "MiniMax"]))
        self.assertIn(core.SPARE_WHY, p["reroute"])
        for label in ({"difficulty": "hard"}, {"work": "security"}, {"work": "frontend"}):
            q = core.propose(self.new(**label), roster, FLEET, self.with_minimax(), NO_LOAD)
            self.assertFalse(q.get("spare"), label)

    def test_with_the_strong_three_stopped_grok_is_measured_against_the_cheaper_main_family(self):
        q = dict(self.with_minimax(minimax=50.0, grok=23.0), open=["Grok", "MiniMax"])
        p = core.propose(self.new(), self.roster, FLEET, q, NO_LOAD)
        self.assertEqual((p.get("agent"), p.get("standby"), p.get("spare")), ("Draft-Grok", True, ["Grok"]))
        self.assertEqual(core.spare_families(dict(q, families=dict(q["families"], Grok={"assign_now": True, "used_pct": 60.0}))), set())

    def test_work_built_under_the_spare_rules_is_not_verified_by_the_other_cheap_family_ahead_of_a_strong_one(self):
        core.PASSED.add("minimax-m4")
        roster = {"agents": dict(self.roster["agents"], **{"QA-M4-S": dict(agent("minimax", "studio"), model="MiniMax-M4"),
                                                             "QA-Grok-W": dict(agent("grok", "winbox"), model="grok-4.7")})}
        roster["by_id"] = {v["id"]: k for k, v in roster["agents"].items()}
        own = card(metadata={"core.standby": "x"}, assignee="Draft-Grok", assignee_vendor="grok", built_vendor="grok")
        p = core.propose(own, roster, FLEET, self.with_minimax(), NO_LOAD)
        self.assertIn(roster["agents"][p["agent"]]["vendor"], ("antigravity", "codex", "claude"))
        plain = core.propose(card(), roster, FLEET, self.with_minimax(), NO_LOAD)            # an ordinary check by a strong builder: the spare jump still applies
        self.assertIn(plain["agent"], ("QA-M4-S", "QA-Grok-W"))

    def test_an_unpassed_cheap_builder_is_never_marked_as_spare_work(self):
        roster = {"agents": dict(self.roster["agents"], **{"Builder-M4-W": dict(agent("minimax", "winbox"), model="MiniMax-M4")})}
        core.PASSED.clear()
        p = core.propose(self.new(), roster, FLEET, self.with_minimax(), NO_LOAD)
        self.assertFalse(p.get("agent") == "Builder-M4-W" and p.get("spare"))
        core.PASSED.add("minimax-m4")
        for label in ({"difficulty": "hard"}, {"work": "security"}, {"work": "frontend"}):
            q = core.propose(self.new(**label), roster, FLEET, self.with_minimax(), NO_LOAD)
            self.assertFalse(q.get("agent") == "Builder-M4-W" and q.get("spare"), label)

    def night(self, minimax=70.0, night=("MiniMax",), **kw):
        q = self.with_minimax(minimax=minimax, grok=None, **kw)
        return dict(q, night=list(night))

    def night_roster(self):
        core.PASSED.add("minimax-m4")
        return {"agents": dict(self.roster["agents"], **{
            "Builder-MC-S": dict(agent("minimax", "studio"), model="MiniMax-M4", offpeak=True),     # MiniMax Code signed in: half price at night
            "Builder-M4-W": dict(agent("minimax", "winbox"), model="MiniMax-M4")})}                 # MiniMax key through Claude Code: full price

    def test_the_off_peak_window_is_beijing_night_and_needs_a_half_price_seat_online(self):
        at = lambda h, m=0: dt.datetime(2026, 12, 7, h, m, tzinfo=dt.timezone.utc)
        self.assertEqual([core.offpeak(at(h, m)) for h, m in ((14, 59), (15, 0), (23, 30), (0, 59), (1, 0), (8, 0))],
                         [False, True, True, True, False, False])
        roster = self.night_roster()
        self.assertEqual(core.night_families(roster, at(17)), ["MiniMax"])
        self.assertEqual(core.night_families(roster, at(12)), [])
        roster["agents"]["Builder-MC-S"]["online"] = False
        self.assertEqual(core.night_families(roster, at(17)), [])

    def test_at_night_routine_new_cards_go_to_the_half_price_seat_even_when_minimax_is_not_the_emptiest(self):
        roster = self.night_roster()
        self.assertEqual(core.spare_families(self.night(night=())), set())        # 70% is past Gemini's 62%: no spare work by day
        p = core.propose(self.new(), roster, FLEET, self.night(), NO_LOAD)
        self.assertEqual((p.get("agent"), p.get("standby"), p.get("spare"), p.get("offpeak")), ("Builder-MC-S", True, ["MiniMax"], True))
        self.assertIn(core.NIGHT_WHY, p["reroute"])
        day = core.propose(self.new(), roster, FLEET, self.night(night=()), NO_LOAD)
        self.assertNotIn(day.get("agent"), ("Builder-MC-S", "Builder-M4-W"))
        self.assertFalse(day.get("spare"))

    def test_full_price_seats_of_that_family_never_take_night_only_work(self):
        roster = self.night_roster()
        roster["agents"].pop("Builder-MC-S")                 # the half-price seat is elsewhere or full: the full-price one stays out
        p = core.propose(self.new(), roster, FLEET, self.night(), NO_LOAD)
        self.assertNotEqual(p.get("agent"), "Builder-M4-W")
        self.assertFalse(p.get("spare"))

    def test_half_price_seats_go_first_when_minimax_has_room_by_day_rules_too(self):
        roster = self.night_roster()
        p = core.propose(self.new(), roster, FLEET, self.night(minimax=1.0), NO_LOAD)
        self.assertEqual((p.get("agent"), p.get("offpeak")), ("Builder-MC-S", True))

    def test_at_night_hard_security_interface_work_and_the_ceiling_still_hold(self):
        roster = self.night_roster()
        for label in ({"difficulty": "hard"}, {"work": "security"}, {"work": "frontend"}):
            p = core.propose(self.new(**label), roster, FLEET, self.night(), NO_LOAD)
            self.assertFalse(p.get("spare"), label)
        p = core.propose(self.new(), roster, FLEET, self.night(minimax=85.0), NO_LOAD)
        self.assertFalse(p.get("spare"))
        self.assertEqual(core.spare_families(dict(self.night(), fresh=False)), set())

    def test_at_night_an_ordinary_check_goes_to_the_half_price_verifier_not_the_full_price_one(self):
        core.PASSED.add("minimax-m4")
        roster = {"agents": dict(self.roster["agents"], **{"QA-MC-S": dict(agent("minimax", "studio"), model="MiniMax-M4", offpeak=True),
                                                             "QA-M4-S": dict(agent("minimax", "studio"), model="MiniMax-M4")})}
        self.assertEqual(core.propose(card(), roster, FLEET, self.night(), NO_LOAD)["agent"], "QA-MC-S")
        roster["agents"].pop("QA-MC-S")
        self.assertNotEqual(core.propose(card(), roster, FLEET, self.night(), NO_LOAD)["agent"], "QA-M4-S")

    def test_a_seats_vendor_is_minimax_only_on_claude_with_minimax_settings_or_on_minimax_code(self):
        self.assertEqual([core.seat_vendor(m, p) for m, p in (("MiniMax-M4", "claude"), ("", "mcode"), ("MiniMax-M4", "mcode"),
                                                                 ("minimax-m4", "codebuddy"), ("gpt-6.2-sol", "codex"), ("claude-opus-5-5", "claude"))],
                         ["minimax", "minimax", "minimax", "codebuddy", "codex", "claude"])

    def test_at_night_minimax_work_is_still_verified_by_another_vendor(self):
        core.PASSED.add("minimax-m4")
        roster = {"agents": dict(self.roster["agents"], **{"QA-MC-S": dict(agent("minimax", "studio"), model="MiniMax-M4", offpeak=True),
                                                             "Builder-M4-W": dict(agent("minimax", "winbox"), model="MiniMax-M4")})}
        roster["by_id"] = {v["id"]: k for k, v in roster["agents"].items()}
        own = card(assignee="Builder-M4-W", assignee_vendor="minimax", built_vendor="minimax")
        self.assertNotEqual(roster["agents"][core.propose(own, roster, FLEET, self.night(), NO_LOAD)["agent"]]["vendor"], "minimax")
        told = card(assignee="QA-Neon-S", assignee_vendor="antigravity",
                    comments=[{"by": "外部账号", "at": "x", "text": "MiniMax M4 已提交 PR #88，补了单测"}])
        self.assertNotEqual(roster["agents"][core.propose(told, roster, FLEET, self.night(), NO_LOAD)["agent"]]["vendor"], "minimax")
        plain = core.propose(card(), roster, FLEET, self.night(), NO_LOAD)
        self.assertEqual((plain["agent"], plain.get("offpeak")), ("QA-MC-S", True))
        self.assertFalse(core.propose(card(), roster, FLEET, self.night(night=()), NO_LOAD).get("offpeak"))

    def test_a_started_card_whose_builder_went_offline_is_not_a_new_small_card(self):
        roster = {"agents": dict(self.roster["agents"], **{"Builder-Sol-W": agent("codex", "winbox", online=False)})}
        c = self.new()
        c["status"] = "in_progress"
        p = core.propose(c, roster, FLEET, self.quota(), NO_LOAD)
        self.assertNotEqual(p.get("agent"), "Draft-Grok")
        self.assertFalse(p.get("spare"))


class Drill(unittest.TestCase):
    def tearDown(self):
        core.DRILL_FILE.unlink(missing_ok=True)

    def test_an_empty_file_is_one_round_and_a_time_is_a_window_of_at_most_half_an_hour(self):
        self.assertFalse(core.drill_due(T0))
        core.DRILL_FILE.write_text("")
        self.assertEqual((core.drill_due(T0), core.drill_due(T0)), (True, False))
        core.DRILL_FILE.write_text(iso(mins(10)))
        self.assertEqual((core.drill_due(T0), core.drill_due(mins(9)), core.drill_due(mins(10)), core.DRILL_FILE.exists()), (True, True, False, False))
        core.DRILL_FILE.write_text(iso(mins(600)))
        self.assertEqual((core.drill_due(T0), core.DRILL_FILE.exists()), (False, False))
        core.DRILL_FILE.write_text("not a time")
        self.assertEqual((core.drill_due(T0), core.DRILL_FILE.exists()), (True, False))


class ATrialModelAnswersAFew(unittest.TestCase):
    def test_a_model_on_trial_is_asked_three_times_a_round_and_the_usual_one_the_rest(self):
        import subprocess
        orig, core.JUDGE_TRIAL[:], core.TRIAL_ASKED[:] = subprocess.run, ["gemini-slow-medium"], []
        asked = []

        def run(cmd, **kw):
            asked.append(next(x for x in cmd if x.startswith(("gemini-", "grok"))))
            return subprocess.CompletedProcess(cmd, 0, '{"ok":1}', "")
        subprocess.run = run
        try:
            for _ in range(5):
                core.call_model("x", order=["gemini-slow-medium", "gemini-4-hydrogen-medium"])
        finally:
            subprocess.run = orig
            core.JUDGE_TRIAL[:], core.TRIAL_ASKED[:] = [], []
            core.CALLS.clear()
        self.assertEqual(asked, ["gemini-slow-medium"] * 3 + ["gemini-4-hydrogen-medium"] * 2)


class SaidItCannotHere(unittest.TestCase):
    def test_a_reply_that_this_machine_lacks_something_sends_the_card_to_another_machine(self):
        """TON-2617, 22:21Z: the seat on WinBox wrote that the full test set needs fcntl and this machine has no WSL; the card went to WinBox again."""
        said = "结果：部分达到，新增 6 项单测通过；完整测试集未通过。Windows 原生 Python 无 fcntl。本机无 WSL/Docker/MSYS2 Python。"
        self.assertTrue(core.REFUSED.search(said))
        self.assertFalse(core.REFUSED.search("结果：通过。新增 6 项单测，全量 180 项，退出码 0。PR 已提，未合并。"))
        self.assertTrue(core.refused(said))                                         # a partial result that names what this machine lacks is still a hand-back
        self.assertFalse(core.refused("L176 验收通过。PR 两项退回缺陷均已修复，46 项：44 通过，2 项因本机无 wix 既有跳过，退出码 0。"))      # a pass with a side note is a pass
        self.assertTrue(core.refused("验收通过了一半；本机无 Go，请改派装有 Go 的机器复跑。"))
        self.assertTrue(core.refused("本机无 Go（go version 退出 1），待 CI 验证。"))


class TheRoundKeepsItsState(unittest.TestCase):
    def test_no_loop_in_a_round_reuses_the_name_of_the_rounds_state(self):
        """22:16Z on 12-06: the first model that changed state was looped over as `state`, and the round died saving its state."""
        import ast
        import inspect
        tree = ast.parse(inspect.getsource(core.round_once))
        bound = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.For, ast.comprehension)):
                bound |= {n.id for n in ast.walk(node.target) if isinstance(n, ast.Name)}
            elif isinstance(node, ast.With):
                bound |= {n.id for it in node.items if it.optional_vars is not None for n in ast.walk(it.optional_vars) if isinstance(n, ast.Name)}
        kept = {"state", "store", "cards", "report", "quota", "roster", "fleet", "problems", "settled"}
        self.assertEqual(bound & kept, set())


class TheProgramsOwnMovesAreNoNews(unittest.TestCase):
    """12-07: 3,275 judgments in a day for about 140 open cards; 2,678 of them were a card being judged once more. The
    program's own hand-out comment and the start of the task it had just handed out each changed what a judgment was
    remembered by, so every hand-out was followed by two or three judgments of a card nobody had said anything new on."""
    GOOD = '{"next_actor":"agent_qa","next_action":"独立验收 PR #9","evidence":"PR #9 请验收"}'
    REPLY = {"id": "c-reply", "author_id": "id-codexwinbox", "created_at": "2026-12-06T10:00:00Z", "content": "已提交，PR #9 请验收"}

    def setUp(self):
        self.orig = core.call_model, core.label_prompt
        core.label_prompt = lambda c, rm, directives: c["id"]
        self.asked = []

        def call(prompt, **kw):
            self.asked.append(prompt)
            return self.GOOD, "m"
        core.call_model = call

    def tearDown(self):
        core.call_model, core.label_prompt = self.orig

    def handout(self, n, to="QA-Sol-S", i=None):
        return {"id": i or "c-ask-%d" % n, "author_type": "member", "created_at": "2026-12-06T10:%02d:00Z" % n,
                "content": "%s请 [@%s](mention://agent/x) 验收：独立验收 PR #9\n这是程序派单（机器：Studio）。做不了请回一句原因，程序会改派。（派单号 L%d）" % (core.CORE_TAG, to, n)}

    def said(self, **kw):
        return dict({"id": "c-x", "created_at": "2026-12-06T10:30:00Z"}, **kw)

    def gathered(self, cs, lease_comments=("c-ask-5", "c-ask-15", "c-ask-25"), **kw):
        """A card as gather_cards hands it on: the last three comments, and what was said apart from the recorded hand-outs."""
        n_asks, said = core.said_on(cs, frozenset(lease_comments))
        c = card(comments=[core.comment_row(x, ROSTER) for x in cs[-3:]], n_comments=len(cs), n_asks=n_asks, said=said, **kw)
        return dict(c, n_ended=sum(1 for r in c["runs"] if r["status"] not in core.ACTIVE_RUN))

    def round(self, cards, state):
        self.asked.clear()
        n = core.label_cards(cards, state)
        state["cards"] = {c["id"]: {"fp": core.kept_fp(c), "label": c["label"]} for c in cards}
        return n

    def test_a_hand_out_is_not_a_reason_to_judge_the_card_again(self):
        before = core.fingerprint(self.gathered([self.REPLY]))
        self.assertEqual(core.fingerprint(self.gathered([self.REPLY, self.handout(5)])), before)
        # three hand-outs in a row whose tasks said nothing: the reply has left the last three comments, nothing new was said
        cs = [self.REPLY, self.handout(5), self.handout(15, "QA-Neon-S"), self.handout(25)]
        self.assertNotIn(self.REPLY, cs[-3:])
        self.assertEqual(core.fingerprint(self.gathered(cs)), before)

    def test_a_hand_out_is_known_by_its_record_not_by_how_it_reads(self):
        # checker's input (TON-2837): the program posts under the owner's account; the owner writes a line that reads like one
        before = core.fingerprint(self.gathered([self.REPLY, self.handout(5)]))
        owner = self.said(author_type="member", content=core.CORE_TAG + "请 [@QA-Sol-S](mention://agent/x) 停止派单，等我确认")
        self.assertNotEqual(core.fingerprint(self.gathered([self.REPLY, self.handout(5), owner])), before)
        looks_alike = self.handout(15, i="c-typed-by-hand")                   # word for word a hand-out, but no lease carries its id
        self.assertNotEqual(core.fingerprint(self.gathered([self.REPLY, self.handout(5), looks_alike])), before)
        self.assertNotEqual(core.fingerprint(self.gathered([self.REPLY, self.handout(5)], lease_comments=())), core.fingerprint(self.gathered([self.REPLY], lease_comments=())))
        # a card put together without the record (an older state, a test): nothing counts as a hand-out
        rows = [core.comment_row(x, ROSTER) for x in (self.REPLY, self.handout(5))]
        self.assertNotEqual(core.fingerprint(card(comments=rows, n_comments=2)), core.fingerprint(card(comments=rows[:1], n_comments=1)))

    def test_whatever_anyone_else_says_still_is(self):
        before = core.fingerprint(self.gathered([self.REPLY, self.handout(5)]))
        for row in (self.said(author_id="id-codexstudio", content="通过：真机实测三轮"),
                    self.said(author_type="member", content="先别验，等我换个包"),
                    self.said(author_type="member", content=core.CORE_TAG + "更正机器：这张卡说的 x64 真机是 WinBox"),      # the program's other notes carry news
                    self.said(author_type="member", content=core.CORE_TAG + "这张卡同时承接：补一张截图"),
                    self.said(author_id="id-codexstudio", content=core.CORE_TAG + "请 [@QA-Neon-S](mention://agent/x) 验收")):
            self.assertNotEqual(core.fingerprint(self.gathered([self.REPLY, self.handout(5), row])), before, row["content"])
        for change in ({"status": "blocked"}, {"assignee": "QA-Sol-S"}, {"open_children": ["TON-9"]}, {"facts": "PR #9：已关闭未合并"}):
            self.assertNotEqual(core.fingerprint(self.gathered([self.REPLY, self.handout(5)], **change)), before, change)

    def test_an_edit_anywhere_in_a_comment_is_a_change(self):
        # checker's input (TON-2837): the same comment, the same first eighty characters, the end rewritten
        head = "请先核对以下交付：" + "甲" * 80
        a = self.gathered([self.REPLY, self.said(author_type="member", content=head + "可以继续派单")])
        b = self.gathered([self.REPLY, self.said(author_type="member", content=head + "不要派单，先等我确认")])
        self.assertNotEqual(core.fingerprint(a), core.fingerprint(b))
        long_a, long_b = "头" * 300 + "同意" + "尾" * 500, "头" * 300 + "不同意" + "尾" * 500         # beyond what the judge is shown of it
        self.assertNotEqual(core.fingerprint(self.gathered([self.said(content=long_a)])), core.fingerprint(self.gathered([self.said(content=long_b)])))
        # checker's second input: four comments by people, the first of them rewritten, the last three as they were
        later = [self.said(id="c-%d" % n, created_at="2026-12-06T11:%02d:00Z" % n, author_type="member", content="第 %d 条" % n) for n in (1, 2, 3)]
        first = lambda text: self.said(id="c-0", created_at="2026-12-06T09:00:00Z", author_type="member", content=text)
        self.assertNotEqual(core.fingerprint(self.gathered([first("可以继续派单")] + later)), core.fingerprint(self.gathered([first("不要派单，先等我确认")] + later)))
        rows = lambda text: [dict(core.comment_row(self.REPLY, ROSTER), text=text)]                  # ... and for a card without the record
        self.assertNotEqual(core.fingerprint(card(comments=rows(head + "可以继续派单"))), core.fingerprint(card(comments=rows(head + "不要派单"))))

    def test_a_task_that_starts_is_told_to_the_judge_but_is_no_reason_to_ask_it(self):
        idle, busy = card(desc="", blocked_by=[]), card(desc="", blocked_by=[], active=["QA-Sol-S"], runs=[run("QA-Sol-S", mins(5), "running")])
        with mock.patch.object(core, "repo_slug", return_value=""), mock.patch.object(core, "mq", return_value={}), \
                mock.patch.object(core, "studio_android_status", return_value={}):
            core.attach_facts([idle, busy], {})
        self.assertIn(core.RUNNING_FACT + "QA-Sol-S", busy["facts"])                 # the judge still reads it
        self.assertNotIn(core.RUNNING_FACT, idle["facts"])
        self.assertEqual(core.fingerprint(busy), core.fingerprint(idle))

    def test_a_device_line_makes_the_card_due_once_not_every_round(self):
        # 12-08, TON-2550: the judge was told the Fold8 is attached and unlocked and still said it waits on the owner
        # (a permission dialog); the judgment was wiped each round because it named the Fold8, so it was asked every round
        lab = {"actor": "wait_dep", "next_action": "在 Fold8 真机上为 .lab 授予系统 VPN 权限", "evidence": "x"}
        chk = {"verdict": "hold", "reason": "not_agent_work", "evidence": "要负责人解锁 Fold8"}
        mk = lambda: card("TON-2550", title="Fold8 真机首连", desc="", blocked_by=[], label=dict(lab))
        facts = lambda c, st, on: [mock.patch.object(core, "repo_slug", return_value="").start(), mock.patch.object(core, "mq", return_value={}).start(),
                                   mock.patch.object(core, "studio_android_status", return_value={"fold8_unlocked": on, "fold8_sim": on}).start(),
                                   mock.patch.dict(os.environ, {"DISPATCH_NO_DEVICES": ""}).start(), core.attach_facts([c], st), mock.patch.stopall()]
        before, after = mk(), mk()
        facts(before, {}, False)
        state = {"cards": {"TON-2550": {"fp": core.fingerprint(before), "label": dict(lab), "check": dict(chk)}}}
        facts(after, state, True)
        self.assertIn("Fold8", after["facts"])
        self.assertNotEqual(core.fingerprint(after), state["cards"]["TON-2550"]["fp"])          # the line is new: judged again, and the check with it
        state["cards"]["TON-2550"]["fp"] = core.fingerprint(after)                               # ... and the judge, told so, still says it waits
        again = mk()
        facts(again, state, True)
        self.assertEqual((state["cards"]["TON-2550"]["fp"], state["cards"]["TON-2550"]["check"]), (core.fingerprint(again), chk))
        self.assertEqual(self.round([again], state), 0)

    def test_handed_out_and_started_costs_no_judgment_and_its_end_costs_one(self):
        state, cs = {}, [self.REPLY, self.handout(5)]
        going, over = [run("QA-Sol-S", mins(5), "running")], [run("QA-Sol-S", mins(5), "completed", 60)]
        self.assertEqual(self.round([self.gathered([self.REPLY])], state), 1)
        self.assertEqual(self.round([self.gathered(cs)], state), 0)                                            # handed out
        self.assertEqual(self.round([self.gathered(cs, active=["QA-Sol-S"], runs=going)], state), 0)           # its task runs
        self.assertEqual(self.round([self.gathered(cs, runs=over)], state), 1)                                 # ... and ends without a word: asked once
        self.assertEqual(self.round([self.gathered(cs, runs=over)], state), 0)
        verdict = {"id": "c-v", "author_id": "id-codexstudio", "created_at": "2026-12-06T10:40:00Z", "content": "通过"}
        self.assertEqual(self.round([self.gathered(cs + [verdict], runs=over)], state), 1)                     # an answer after that is news

    def test_each_of_two_tasks_ending_is_an_end(self):
        # checker's second input: A was started first and is still running when B, started after it, is already over;
        # then A ends without a word. The run started last is not the run that ended last.
        state, cs = {}, [self.REPLY, self.handout(5), self.handout(15, "QA-Neon-S")]
        a = lambda status: dict(run("QA-Sol-S", mins(0), status), id="run-A")
        b = dict(run("QA-Neon-S", mins(1), "completed", 30), id="run-B")
        self.assertEqual(self.round([self.gathered(cs, active=["QA-Sol-S"], runs=[a("running"), b])], state), 1)
        self.assertEqual(self.round([self.gathered(cs, runs=[a("completed"), b])], state), 1)                  # A is over: asked
        self.assertEqual(self.round([self.gathered(cs, runs=[a("completed"), b])], state), 0)
        more = [a("completed"), b, dict(run("QA-Sonnet", mins(9), "running"), id="run-C")]
        self.assertEqual(self.round([self.gathered(cs, active=["QA-Sonnet"], runs=more)], state), 0)           # a third one starting is not an end
        # more runs than the card keeps (the last thirty): a start pushes an old one out of sight; the count is of all of them
        many = [dict(run("QA-Sol-S", mins(i), "completed", 30), id="run-%d" % i) for i in range(40)]
        seen = self.gathered(cs, runs=many[-30:])
        started = self.gathered(cs, active=["QA-Sonnet"], runs=(many + [dict(run("QA-Sonnet", mins(50), "running"), id="run-new")])[-30:])
        self.assertEqual(core.fingerprint(dict(seen, n_ended=40)), core.fingerprint(dict(started, n_ended=40)))

    def test_a_judgment_made_while_a_task_ran_is_asked_again_when_the_task_is_over(self):
        # the reply is read a few seconds before the task is marked finished: that judgment was told "a task is running"
        state, cs = {}, [self.REPLY, self.handout(5), {"id": "c-v", "author_id": "id-codexstudio", "created_at": "2026-12-06T10:40:00Z", "content": "通过"}]
        going, over = [run("QA-Sol-S", mins(5), "running")], [run("QA-Sol-S", mins(5), "completed", 60)]
        self.assertEqual(self.round([self.gathered(cs, active=["QA-Sol-S"], runs=going)], state), 1)
        self.assertEqual(self.round([self.gathered(cs, active=["QA-Sol-S"], runs=going)], state), 0)           # still running: nothing new
        self.assertEqual(self.round([self.gathered(cs, runs=over)], state), 1)                                 # over: asked once, on the card as it now is
        self.assertEqual(self.round([self.gathered(cs, runs=over)], state), 0)

    def test_the_count_is_read_from_all_comments_and_kept_between_rounds(self):
        row = {"id": "u1", "identifier": "TON-1", "title": "t", "status": "in_review", "assignee_id": "id-codexwinbox", "last_activity_at": "2026-12-06T10:26:00Z", "description": ""}
        cs = [self.REPLY] + [self.handout(n) for n in (5, 15, 25)]
        asked = []

        def mq(*a):
            asked.append(a[:3])
            if a[:2] == ("issue", "list"):
                return {"issues": [row] if a[a.index("--status") + 1] == "in_review" else []}
            return {"comments": cs} if a[:3] == ("issue", "comment", "list") else []

        def gather(state, recorded=frozenset(("c-ask-5", "c-ask-15", "c-ask-25"))):
            asked.clear()
            with mock.patch.object(core, "mq", side_effect=mq), mock.patch.object(core, "project_id", return_value="p"):
                c = core.gather_cards(ROSTER, state, None, recorded)[0]
            return c, sum(1 for a in asked if a == ("issue", "comment", "list"))

        c, read = gather({})
        self.assertEqual((read, c["n_comments"], c["n_asks"], c["said"]), (1, 4, 3, core.said_digest([(self.REPLY["created_at"], self.REPLY["content"])])))
        self.assertEqual(gather({}, frozenset())[0]["n_asks"], 0)                                  # no record of them: all four count as said
        kept = {"last_activity": c["last_activity"], "comments": c["comments"], "skill_comments": c["skill_comments"], "receipt_rows": c["receipt_rows"], "n_comments": c["n_comments"]}
        again, read = gather({"cards": {"TON-1": dict(kept, n_asks=c["n_asks"], said=c["said"])}})
        self.assertEqual((read, again["n_asks"], again["said"]), (0, 3, c["said"]))               # nothing moved on the card: not read again
        self.assertEqual(gather({"cards": {"TON-1": kept}})[1], 1)                                # a state written before this: read once to count

    def test_the_store_knows_the_comments_it_handed_out_with(self):
        s = core_store.Store(Path(tempfile.mkdtemp(prefix="store-")) / "core.db")
        lid = s.issue("TON-1", "QA-Sol-S", "studio", "验收", "fp", T0)
        self.assertEqual(s.handouts(), frozenset())
        s.mark(lid, "pending", T0, comment_id="c-ask-5")
        self.assertEqual(s.handouts(), frozenset({"c-ask-5"}))


class JudgingAgain(unittest.TestCase):
    """A judgment that failed is not a judgment, and a slow judge does not hold a round up."""
    GOOD = '{"next_actor":"agent_build","next_action":"接着做","evidence":"x"}'

    def setUp(self):
        self.orig = core.call_model, core.label_prompt
        core.label_prompt = lambda c, rm, directives: c["id"]
        self.asked = []

    def tearDown(self):
        core.call_model, core.label_prompt = self.orig

    def answers(self, fn):
        def call(prompt, **kw):
            self.asked.append(prompt)
            return fn(prompt), "m"
        core.call_model = call

    def round(self, cards, state, **kw):
        self.asked.clear()
        n = core.label_cards(cards, state, **kw)
        state["cards"] = {c["id"]: {"fp": core.kept_fp(c), "label": c["label"]} for c in cards}
        return n

    def test_no_answer_keeps_the_earlier_judgment_and_asks_again(self):
        state, c = {}, card("TON-1")
        self.answers(lambda p: self.GOOD)
        self.assertEqual((self.round([c], state), c["label"]["actor"]), (1, "agent_build"))
        self.assertEqual(self.round([card("TON-1")], state), 0)                                  # nothing changed: not asked
        changed = card("TON-1", n_comments=2)
        self.answers(lambda p: "")
        self.assertEqual((self.round([changed], state), changed["label"]["actor"], changed.get("again"), state["cards"]["TON-1"]["fp"]), (1, "agent_build", True, None))
        self.answers(lambda p: self.GOOD)
        self.assertEqual(self.round([card("TON-1", n_comments=2)], state), 1)                    # asked again although it looks the same as last round

    def test_a_card_never_judged_that_gets_no_answer_is_not_left_unclear_for_good(self):
        state, c = {}, card("TON-2")
        self.answers(lambda p: "")
        self.round([c], state)
        self.assertEqual((c["label"]["actor"], c["label"]["failed"], state["cards"]["TON-2"]["fp"]), ("unclear", True, None))
        self.answers(lambda p: self.GOOD)
        again = card("TON-2")
        self.assertEqual((self.round([again], state), again["label"]["actor"]), (1, "agent_build"))

    def test_judging_has_a_time_limit_and_what_is_left_keeps_its_judgment_without_a_new_hand_out(self):
        state = {}
        self.answers(lambda p: self.GOOD)
        self.round([card("TON-%d" % i) for i in range(6)], state)
        now = [0.0]

        def slow(prompt, **kw):                                                                  # every answer takes a minute
            self.asked.append(prompt)
            now[0] += 60
            return self.GOOD, "m"
        core.call_model = slow
        cards = [card("TON-%d" % i, n_comments=2, last_activity="2026-12-06T1%d:00" % i, active=["Builder-Sol-W"] if i == 5 else []) for i in range(6)] + [card("TON-9")]
        self.asked.clear()
        n = core.label_cards(cards, state, par=1, budget=120, clock=lambda: now[0])
        late = [c["id"] for c in cards if c.get("late")]
        self.assertEqual((n, self.asked, late), (3, ["TON-9", "TON-4", "TON-3"], ["TON-0", "TON-1", "TON-2", "TON-5"]))   # the new card, then the freshest idle ones; the running one last
        self.assertTrue(all(c["label"]["actor"] == "agent_build" and core.kept_fp(c) is None for c in cards if c.get("late")))

    def test_with_only_a_slow_judge_new_cards_go_first_and_the_rest_keep_what_they_had(self):
        state = {}
        self.answers(lambda p: self.GOOD)
        self.round([card("TON-%d" % i) for i in range(5)], state)
        cards = [card("TON-%d" % i, n_comments=2) for i in range(5)] + [card("TON-8"), card("TON-9")]
        n = self.round(cards, state, scarce=True)
        self.assertEqual((n, sorted(self.asked)[-2:], sum(1 for c in cards if c.get("again"))), (3, ["TON-8", "TON-9"], 4))
        self.assertTrue(all(c["label"]["actor"] == "agent_build" for c in cards))
        self.assertEqual(self.round([card("TON-%d" % i, n_comments=2) for i in range(5)] + [card("TON-8"), card("TON-9")], state, scarce=True), 3)   # the next three


class LastCheck(unittest.TestCase):
    def check(self, answer):
        orig = core.call_model, core.check_prompt
        core.call_model, core.check_prompt = (lambda prompt: (answer, "test-model")), (lambda c, p, fleet: "")
        try:
            return core.last_check(card(), {"agent": "QA-Neon-S", "vendor": "antigravity", "machine": "studio", "kind": "验收"}, FLEET)
        finally:
            core.call_model, core.check_prompt = orig

    def test_a_hold_needs_a_quote_from_the_card_not_from_the_rules(self):
        self.assertEqual(self.check('{"verdict":"hold","reason":"already_done","evidence":"PR #9：已合并","note":""}')["verdict"], "hold")
        self.assertEqual(self.check('{"verdict":"hold","reason":"violates_decision","evidence":"验收必须由和作者不同厂商的 agent 来做","note":""}')["verdict"], "go")
        self.assertEqual(self.check('{"verdict":"hold","reason":"dependency","evidence":"卡里没有的一句话","note":""}')["verdict"], "go")
        self.assertEqual(self.check("")["verdict"], "go")                                # no answer never blocks


class CloseRules(unittest.TestCase):
    def ok_card(self, **kw):
        c = card(actor="close", comments=[{"by": "QA-Neon-S", "at": "x", "text": "验收通过，PR #9 已合并"}])
        c.update(kw)
        return c

    def test_closes_only_when_every_hard_condition_holds(self):
        self.assertIsNone(core.closable(self.ok_card()))
        for kw in ({"active": ["QA-Neon-S"]}, {"open_children": ["TON-2"]}, {"facts": "PR #9：未合并，检查已过"}, {"facts": "（卡里没提到可查的 PR 或卡片）"},
                   {"idle_min": 1}, {"status": "blocked"}, {"comments": [{"by": "QA-Neon-S", "at": "x", "text": "验收通过，但还需真机复测"}]},
                   {"idle_min": 10, "comments": [{"by": "负责人账号", "at": "x", "text": "验收通过，PR #9 已合并"}]},      # a person or a controller session wrote last: half an hour
                   {"comments": [{"by": "QA-Neon-S", "at": "x", "text": "验收通过，待真机复测"}]}, {"comments": [{"by": "QA-Neon-S", "at": "x", "text": "单测通过，等生产窗口部署"}]},
                   {"comments": [{"by": "QA-Neon-S", "at": "x", "text": "结果：部分达到。PR 已合并"}]},
                   {"comments": [{"by": "QA-Neon-S", "at": "x", "text": "看了一下"}]}):
            self.assertIsNotNone(core.closable(self.ok_card(**kw)), kw)
        c = self.ok_card()
        c["label"] = dict(c["label"], verbatim=False)
        self.assertIsNotNone(core.closable(c))

    def test_a_passing_comment_that_names_the_real_machine_or_says_production_was_not_touched_still_closes(self):
        """12-07: three finished cards stayed open because the pass named the machine it passed on."""
        for text in ("L206 通过：OPD2515 真机、含 #430 修复，深浅色各复验两帧。未碰生产和签名。",
                     "异厂验收已通过，CI 10/10 全绿，已合入 main。本卡保持待验收关闭，未部署生产。",
                     "认可本次 5090 真机实测证据，跨厂复核通过",
                     "验收通过。阻塞已解除，无阻塞项。"):
            self.assertIsNone(core.closable(self.ok_card(idle_min=10, comments=[{"by": "QA-Neon-S", "at": "x", "text": text}])), text)
        self.assertIsNone(core.closable(self.ok_card(status="todo", idle_min=10)))          # merged and passed, nobody moved the status along

    def test_a_builder_who_has_just_handed_in_is_not_sent_again_until_somebody_answers(self):
        import test_exits as x
        done = {"work": "继续做", "agent": "Builder-Sol-W", "state": "done", "reason": None, "secs": 438}
        c = x.card(assignee="Builder-Sol-W", tries=[done], comments=[{"by": "Builder-Sol-W", "at": "x", "text": "PR 已开，单测通过"}])
        self.assertEqual(core.delivered_unanswered(c), "Builder-Sol-W")
        self.assertIsNone(core.delivered_unanswered(dict(c, comments=c["comments"] + [{"by": "QA-Neon-S", "at": "y", "text": "未通过：还差截图"}])))   # somebody answered
        self.assertIsNone(core.delivered_unanswered(dict(c, tries=[dict(done, secs=20)])))                         # it looked and left: not a delivery
        self.assertIsNone(core.delivered_unanswered(dict(c, tries=[dict(done, reason="回了做不了：没有候选包")])))
        self.assertIsNone(core.delivered_unanswered(dict(c, facts="PR #9：未合并，还没贴 ready-to-merge，有检查没过")))   # its own PR is red: the builder's to fix
        self.assertIsNone(core.delivered_unanswered(dict(c, tries=[])))

    def test_an_install_step_that_names_its_machine_is_not_filtered_by_what_the_tool_is_for(self):
        """Install aapt on Studio: the platform word says android, Studio builds no Android, and the step still belongs there."""
        import test_exits as x
        c = x.card(assignee="无", assignee_vendor=None, idle_min=30, idle_hours=0.5)
        c["label"].update(caps=[], platform="android", must_run=True, next_action="在 Studio 上安装 Android build-tools（aapt）")
        p = core.propose(c, x.ROSTER, x.fleet(), x.QUOTA, x.load())
        self.assertEqual(p.get("machine"), "studio", p)
        c["label"].update(next_action="安装 Android build-tools（aapt）")                   # no machine named: the platform decides as before
        q = core.propose(c, x.ROSTER, x.fleet(), x.QUOTA, x.load())
        self.assertNotEqual((q or {}).get("machine"), "studio")

    def test_a_machine_that_said_no_is_tried_again_once_it_changed_or_six_hours_passed(self):
        t = core.parse_ts("2026-12-07T02:00:00Z")
        said = {"settled_at": "2026-12-07T00:30:00Z"}
        self.assertTrue(core.refusal_stands(said, None, t))
        self.assertTrue(core.refusal_stands(said, "2026-12-06T23:00:00Z", t))               # it changed before it said no: nothing new since
        self.assertFalse(core.refusal_stands(said, "2026-12-07T01:12:00Z", t))              # the entry arrived afterwards
        self.assertFalse(core.refusal_stands(said, None, core.parse_ts("2026-12-07T07:00:00Z")))

    def test_a_card_with_no_pr_of_its_own_closes_on_a_verifiers_finished_run(self):
        nopr = {"facts": "TON-9：已完成", "comments": [{"by": "QA-Neon-S", "at": "x", "text": "验收通过，截图在上一条"}]}
        self.assertIsNotNone(core.closable(self.ok_card(**nopr)))
        self.assertIsNone(core.closable(self.ok_card(qa_done=True, **nopr)))
        self.assertIsNotNone(core.closable(self.ok_card(qa_done=True, **dict(nopr, facts="PR #9：未合并，检查已过"))))      # an open PR still blocks
        roster = {"agents": {"QA-Neon-S": {"vendor": "antigravity"}, "QA-Sol-S": {"vendor": "codex"}, "Builder-Sol-W": {"vendor": "codex"}}}
        run = lambda a, st="completed": {"agent": a, "status": st}
        self.assertTrue(core.qa_done({"runs": [run("QA-Sol-S", "failed"), run("QA-Sol-S")]}, roster))                  # nobody built: the verifier's run that ended last completed
        self.assertFalse(core.qa_done({"runs": [run("QA-Sol-S"), run("QA-Sol-S", "failed")]}, roster))
        self.assertFalse(core.qa_done({"runs": [run("Architect-Opus")]}, roster))
        built = {"built_by": "Builder-Sol-W", "built_vendor": "codex"}
        self.assertFalse(core.qa_done(dict(built, runs=[run("Builder-Sol-W"), run("QA-Sol-S")]), roster))             # same vendor as the builder: not an independent check
        self.assertTrue(core.qa_done(dict(built, runs=[run("Builder-Sol-W"), run("QA-Neon-S")]), roster))
        self.assertFalse(core.qa_done(dict(built, runs=[run("QA-Neon-S"), run("Builder-Sol-W")]), roster))            # built again after the check

    def test_a_sign_off_card_and_the_roadmap_card_are_never_closed_by_the_program(self):
        self.assertEqual(core.closable(self.ok_card(is_gate=True)), "版本的签发卡和路线卡不由程序关")
        self.assertEqual(core.closable(self.ok_card(id="TON-2295")), "版本的签发卡和路线卡不由程序关")


class ActRules(unittest.TestCase):
    def setUp(self):
        self.s = core_store.Store(Path(tempfile.mkdtemp(prefix="act-")) / "core.db")
        self.posted, self.closed = [], []
        self.keep = (core.post_comment, core.set_done, core.still_idle, core.live_switch, core.cancel_run)
        core.post_comment = lambda cid, body, key: (self.posted.append((cid, body, key)) or "c-%d" % len(self.posted))
        core.set_done = lambda cid, note: (self.closed.append(cid) or True)
        core.still_idle = lambda cid: True
        core.live_switch = lambda: {"close": True, "dispatch": True}
        core.cancel_run = lambda rid, cid: True
        os.environ.pop("DISPATCH_DRY", None)

    def tearDown(self):
        core.post_comment, core.set_done, core.still_idle, core.live_switch, core.cancel_run = self.keep

    def ready(self, cid="TON-1"):
        return card(cid, proposal={"agent": "QA-Neon-S", "vendor": "antigravity", "machine": "studio", "kind": "验收"}, check={"verdict": "go"})

    def test_the_same_card_is_never_dispatched_twice(self):
        c = self.ready()
        first = core.act([c], ROSTER, FLEET, self.s, T0)
        self.assertEqual([e["kind"] for e in first], ["dispatch"])
        for i in range(1, 4):                                       # further rounds, even after a restart
            self.assertEqual(core.act([c], ROSTER, FLEET, core_store.Store(self.s.db.execute("PRAGMA database_list").fetchone()[2]), mins(i)), [])
        self.assertEqual(len(self.posted), 1)
        self.assertIn("mention://agent/id-antigravitystudio", self.posted[0][1])

    def test_nothing_goes_out_without_the_switch_the_check_or_a_quiet_card(self):
        core.live_switch = lambda: {}
        self.assertEqual(core.act([self.ready()], ROSTER, FLEET, self.s, T0), [])
        core.live_switch = lambda: {"dispatch": True}
        held = self.ready(); held["check"] = {"verdict": "hold"}
        busy = self.ready("TON-2"); busy["active"] = ["Builder-Sol-W"]
        fresh = self.ready("TON-3"); fresh["idle_min"] = 1
        human = self.ready("TON-4"); human["idle_min"] = 10; human["comments"] = [{"by": "负责人账号", "at": "x", "text": "我再看看"}]
        boss = self.ready("TON-5"); boss["proposal"] = dict(boss["proposal"], agent="Release-Opus")
        self.assertEqual(core.act([held, busy, fresh, human, boss], ROSTER, FLEET, self.s, T0), [])
        core.still_idle = lambda cid: False                          # somebody else started it while the round ran
        self.assertEqual(core.act([self.ready("TON-6")], ROSTER, FLEET, self.s, T0), [])
        self.assertEqual(self.posted, [])

    def test_a_comment_that_could_not_be_posted_frees_the_card(self):
        core.post_comment = lambda cid, body, key: None
        self.assertEqual([e["kind"] for e in core.act([self.ready()], ROSTER, FLEET, self.s, T0)], ["dispatch_failed"])
        self.assertIsNone(self.s.held("TON-1"))
        self.assertEqual(self.s.tries("TON-1", mins(1), 24), [])     # not the agent's fault, not a try

    def test_night_half_price_hand_outs_have_their_own_cap_apart_from_ordinary_spare_ones(self):
        def build(cid, **p):
            return card(cid, actor="agent_build", proposal={"agent": "Builder-Sol-W", "vendor": "codex", "machine": "winbox", "kind": "继续做",
                                                            "standby": True, "spare": ["MiniMax"], **p}, check={"verdict": "go"})
        cards = [build("TON-%d" % i, offpeak=True) for i in range(1, 9)] + [build("TON-%d" % i) for i in range(20, 23)]
        out = [e for e in core.act(cards, ROSTER, FLEET, self.s, T0) if e["kind"] == "dispatch"]
        self.assertEqual(sum(1 for e in out if e.get("offpeak")), core.SPARE_MAX_NIGHT)
        self.assertEqual(sum(1 for e in out if not e.get("offpeak")), core.MAX_DISPATCH - core.SPARE_MAX_NIGHT)   # ordinary spare work still went out

    def test_round_cap_and_dry_run(self):
        cards = [self.ready("TON-%d" % i) for i in range(1, 9)]
        self.assertEqual(len(core.act(cards, ROSTER, FLEET, self.s, T0)), core.MAX_DISPATCH)
        os.environ["DISPATCH_DRY"] = "1"
        s2 = core_store.Store(Path(tempfile.mkdtemp(prefix="dry-")) / "core.db")
        out = core.act([self.ready("TON-90"), dict(card("TON-91", actor="close"), comments=[{"by": "QA-Neon-S", "at": "x", "text": "验收通过，已合并"}])], ROSTER, FLEET, s2, T0)
        self.assertEqual(sorted(e["kind"] for e in out), ["would_close", "would_dispatch"])
        self.assertEqual((s2.live(), s2.actions(mins(-1)), len(self.posted), self.closed), ([], [], core.MAX_DISPATCH, []))
        os.environ.pop("DISPATCH_DRY")

    def test_failures_reroute_then_quarantine_then_come_back(self):
        c = self.ready()
        for i, name in enumerate(("QA-Neon-S", "QA-Sonnet", "QA-Sol-S")):
            gate, avoid = core.card_gate(self.s, c, mins(i * 10), self.s.quarantined(mins(i * 10)))
            self.assertIsNone(gate)
            self.assertEqual(len(avoid), i)                          # everyone who failed here is avoided next time
            lid = self.s.issue(c["id"], name, "studio", "验收", c["fp"], mins(i * 10))
            self.s.mark(lid, "no_start", mins(i * 10 + 4), reason="派出 4 分钟没有产生任务")
        gate, _ = core.card_gate(self.s, c, mins(40), self.s.quarantined(mins(40)))
        self.assertIn("隔离", gate)
        self.assertIn("隔离", core.card_gate(self.s, c, mins(60), self.s.quarantined(mins(60)))[0])
        changed = dict(c, fp="fp2")                                  # somebody touched the card: fresh start
        self.assertEqual(core.card_gate(self.s, changed, mins(70), self.s.quarantined(mins(70))), (None, frozenset()))
        self.assertEqual(self.s.quarantined(mins(80)), {})

    def test_settle_marks_failure_against_the_agent_and_frees_the_card(self):
        c = self.ready()
        core.act([c], ROSTER, FLEET, self.s, T0)
        out = core.settle_leases(self.s, [c], ROSTER, mins(5))
        self.assertEqual([e["kind"] for e in out], ["no_start"])
        self.assertIsNone(self.s.held("TON-1"))
        gate, avoid = core.card_gate(self.s, c, mins(5), {})
        self.assertEqual((gate, avoid), (None, frozenset({"QA-Neon-S"})))
        p = core.propose(c, ROSTER, FLEET, QUOTA, NO_LOAD, avoid)
        self.assertEqual(p["agent"], "QA-Sonnet")                    # retried at once, elsewhere: not shelved for hours

    def test_blocked_future_at_wakeup_never_dispatches_or_reroutes_before_at(self):
        at_ts = "2027-01-02T00:00:00Z"
        before = dt.datetime(2026, 12, 8, 3, 50, 14, tzinfo=dt.timezone.utc)
        before_1s = dt.datetime(2027, 1, 1, 23, 59, 59, tzinfo=dt.timezone.utc)
        at_exact = dt.datetime(2027, 1, 2, 0, 0, 0, tzinfo=dt.timezone.utc)
        w = {"id": "w-2687", "kind": "at", "mode": "once", "enabled": True, "next_fire_at": at_ts, "fire_count": 0}
        c = card(
            "TON-2687",
            actor="agent_qa",
            status="blocked",
            wakeups=[w],
            label={"actor": "agent_qa", "verbatim": True, "evidence": "2027-01 首次 Auto merge",
                   "next_action": "2027-01-02 唤醒后核对首次 Auto merge runner 与结果",
                   "platform": "any", "must_run": False, "needs": "none"},
            proposal={"agent": "QA-Neon-S", "vendor": "antigravity", "machine": "studio", "kind": "验收"},
            check={"verdict": "go"},
        )
        # Propose must block (and never reroute even when avoiding a previous agent) before at
        for ts, expect_when in ((before, "2027-01-02 00:00:00Z"), (before_1s, "01-02 00:00:00Z")):
            p = core.propose(c, ROSTER, FLEET, QUOTA, NO_LOAD, avoid=frozenset({"QA-Neon-S"}), t=ts)
            self.assertNotIn("agent", p)
            self.assertIn("时间没到", p["blocked"])
            self.assertIn(expect_when, p["blocked"])
            self.assertIn("2027-01-02T00:00:00Z", p["blocked"])

        # Act must dispatch 0 times across repeated rounds before at
        for ts in (before, before + dt.timedelta(hours=1), before_1s):
            self.assertEqual(core.act([c], ROSTER, FLEET, self.s, ts), [])
        self.assertEqual(len(self.posted), 0)

        # Nudge helpers must not set a proposal on a blocked future-at card either
        blocked_nudge = dict(c, proposal=None, check=None, metadata={}, label=dict(c["label"], actor="owner", exits=["agent", "owner"]))
        core.nudge_structure([blocked_nudge], ROSTER, QUOTA, {"agent": {}, "machine": {}}, {}, self.s, before)
        self.assertIsNone(blocked_nudge["proposal"])

        # Once the exact at timestamp arrives, propose & act resume normally
        p_after = core.propose(c, ROSTER, FLEET, QUOTA, NO_LOAD, avoid=frozenset({"QA-Neon-S"}), t=at_exact)
        self.assertIn("agent", p_after)
        out = core.act([c], ROSTER, FLEET, self.s, at_exact)
        self.assertEqual([e["kind"] for e in out], ["dispatch"])
        self.assertEqual(len(self.posted), 1)

    def test_gather_cards_fetches_wakeups_only_for_blocked_cards(self):
        blocked_row = {"id": "u-b", "identifier": "TON-2687", "title": "t", "status": "blocked", "assignee_id": None, "last_activity_at": "2026-12-08T03:50:45Z", "description": ""}
        review_row = {"id": "u-r", "identifier": "TON-2688", "title": "t", "status": "in_review", "assignee_id": None, "last_activity_at": "2026-12-08T03:50:45Z", "description": ""}
        wakeup_calls = []

        def fake_mq(*a):
            if a[:2] == ("issue", "list"):
                st = a[a.index("--status") + 1]
                if st == "blocked":
                    return {"issues": [blocked_row]}
                if st == "in_review":
                    return {"issues": [review_row]}
                return {"issues": []}
            if a[:3] == ("issue", "wakeup", "list"):
                wakeup_calls.append(a[3])
                return [{"id": "w1", "kind": "at", "mode": "once", "enabled": True, "next_fire_at": "2027-01-02T00:00:00Z", "fire_count": 0}]
            return []

        with mock.patch.object(core, "mq", side_effect=fake_mq), mock.patch.object(core, "project_id", return_value="p"):
            cards = {c["id"]: c for c in core.gather_cards(ROSTER, {})}

        self.assertEqual(wakeup_calls, ["TON-2687"])
        self.assertEqual(len(cards["TON-2687"]["wakeups"]), 1)
        self.assertEqual(cards["TON-2687"]["wakeups"][0]["next_fire_at"], "2027-01-02T00:00:00Z")
        self.assertEqual(cards["TON-2688"]["wakeups"], [])



class TheEntryIsWhereTheAgentCanReadIt(unittest.TestCase):
    def test_a_mac_whose_agents_run_under_a_second_account_is_pointed_at_the_shared_copy(self):
        core.ENTRIES.clear()
        self.assertIn("`python3 ~/.butler/computer.py route --target", core.gui_hint("newmbp", False, "TON-1", "A"))
        core.ENTRIES["oldmbp"] = "/Users/Shared/butler/computer.py"            # upkeep found a daemon under another account there and put a copy where it can read
        self.assertIn("`python3 /Users/Shared/butler/computer.py run --target", core.gui_hint("oldmbp", False, "TON-1", "A"))
        self.assertIn("~/dev/butler-panel/fleet/computer.py", core.gui_hint("studio", False, "TON-1", "A"))
        self.assertIn("%USERPROFILE%", core.gui_hint("winbox", True, "TON-1", "A"))
        core.ENTRIES.clear()



class NoNoteWakesAStoppedVendor(unittest.TestCase):
    def test_a_comment_that_names_nobody_is_not_put_on_a_card_that_belongs_to_a_stopped_vendors_agent(self):
        keep = core.mq, core.STOPPED_IDS, core.log
        core.STOPPED_IDS, core.log = {"cb-1"}, lambda m: None
        core.mq = lambda *a, **k: {"assignee_type": "agent", "assignee_id": "cb-1"} if a[:2] == ("issue", "get") else None
        try:
            self.assertTrue(core.wakes_stopped("TON-1", "说明一下"))                                  # the card's own agent would answer it
            self.assertFalse(core.wakes_stopped("TON-1", "请 [@QA-X](mention://agent/x) 验收"))       # a hand-out to somebody else does not wake it
            self.assertIsNone(core.post_comment("TON-1", "说明一下", "k"))
            core.mq = lambda *a, **k: {"assignee_type": "agent", "assignee_id": "other"}
            self.assertFalse(core.wakes_stopped("TON-1", "说明一下"))
            core.mq = lambda *a, **k: {"assignee_type": "member", "assignee_id": "cb-1"}
            self.assertFalse(core.wakes_stopped("TON-1", "说明一下"))
        finally:
            core.mq, core.STOPPED_IDS, core.log = keep


class HoldRouting(unittest.TestCase):
    def card(self, reason, evidence, verdict="hold"):
        return {"label": {"actor": "agent_qa", "evidence": "x", "next_action": "y"}, "proposal": {"agent": "QA-Neon-N", "kind": "验收"},
                "check": {"verdict": verdict, "reason": reason, "evidence": evidence}}

    def test_a_held_step_goes_to_the_queue_its_reason_names(self):
        for reason, said, lane in (("dependency", "TON-1：待办", "wait_dep"), ("already_done", "三项验收已通过", "close"),
                                   ("not_agent_work", "Tailscale 后台是他的账号，agent 不登录", "owner"), ("not_agent_work", "待 tonii 桌面补前台复测", "owner"),
                                   ("not_agent_work", "等主会话的生产窗口", "main_session")):
            c = self.card(reason, said)
            self.assertEqual(core.route_hold(c), lane, said)
            self.assertEqual(c["label"]["actor"], lane)
            self.assertEqual(c["model_label"]["actor"], "agent_qa")          # what is saved stays the model's own label
            self.assertEqual(c["proposal"]["checked_agent"], "QA-Neon-N")    # so the same answer is not asked for again
            self.assertNotIn("agent", c["proposal"])
            self.assertIn(said, c["proposal"]["blocked"])

    def test_personal_actions_are_visible_in_an_owner_group(self):
        groups = {key for key, *_ in core.NEEDS}
        for said in ("输入 Apple ID 密码", "登录个人账号", "用个人银行卡付款", "输入短信验证码完成签发"):
            with self.subTest(said=said):
                c = self.card("not_agent_work", said)
                c["label"]["needs"] = "none"
                self.assertEqual(core.route_hold(c), "owner")
                self.assertIn(c["label"]["needs"], groups)
                self.assertNotIn("agent", c["proposal"])

    def test_payment_action_is_distinct_from_reviewing_payment_copy(self):
        for quote in ("付款", "  付款。 "):
            with self.subTest(quote=quote):
                c = self.card("not_agent_work", quote)
                self.assertEqual(core.route_hold(c), "owner")
                self.assertEqual(c["label"]["actor"], "owner")
                self.assertNotIn("agent", c["proposal"])
        c = self.card("not_agent_work", "核对付款按钮的文案")
        self.assertIsNone(core.route_hold(c))
        self.assertEqual(c["label"]["actor"], "agent_qa")

    def test_uac_uses_the_target_machine(self):
        for quote, target, actor in (("在 5090 点 UAC 确认", "", "owner"),
                                     ("在 WinBox 点 UAC 确认", "", "main_session"),
                                     ("点 UAC 确认", "在骁龙本上替换服务", "main_session"),
                                     ("点 UAC 确认", "", "owner")):
            with self.subTest(quote=quote, target=target):
                c = self.card("not_agent_work", quote)
                c["proposal"]["machine"] = "winbox"
                c["label"].update(next_action=target, needs="none")
                self.assertEqual(core.route_hold(c), actor)
                self.assertNotIn(c["label"]["needs"], ("none", "prod"))

    def test_reviewing_two_factor_copy_stays_with_qa(self):
        c = self.card("not_agent_work", "验证两步验证界面的文案")
        self.assertIsNone(core.route_hold(c))
        self.assertEqual(c["label"]["actor"], "agent_qa")
        self.assertEqual(c["check"]["verdict"], "hold")

    def test_a_card_only_the_last_check_called_finished_is_never_closed_by_the_program(self):
        c = card(actor="agent_qa", status="in_progress", qa_done=True, facts="PR #466：已关闭未合并",
                 comments=[{"by": "QA-Sonnet", "at": "2026-12-06T05:00", "text": "中断验收复核：通过，签字。"}])
        c["label"]["next_action"] = "跟进 72 小时观察复查"
        c.update(proposal={"agent": "QA-Neon-N", "kind": "验收"}, check={"verdict": "hold", "reason": "already_done", "evidence": "三项验收已通过签字"})
        self.assertEqual(core.route_hold(c), "close")
        self.assertEqual(core.closable(c), core.LAST_WORD)               # it goes to another vendor's closing look, the program does not close on a disagreement

    def test_a_verifier_who_says_the_card_stays_open_is_heard(self):
        for said in ("三项通过，签字。卡片保持 `in_progress`，我不置 `done`：上面还有未发生的观察项。", "验收通过。先不关，等 12-09 复查。", "通过；本卡保持进行中。",
                     "5×2 都通过了。这张卡先转 `in_review`，Windows 1.3.1 签发后再关。", "复核通过，9 项 CI 全部通过。TON-2542 保持 `in_review`。"):     # both were closed by the program on 12-06
            self.assertTrue(core.work_left(said), said)
        for said in ("验收通过，证据见 PR #9。", "真机实测通过，未碰生产和签名。", "异厂验收已通过，已合入 main。本卡保持待验收关闭，未部署生产。"):
            self.assertFalse(core.work_left(said), said)

    def test_a_hold_that_does_not_say_whose_it_is_stays_where_it_is(self):
        c = self.card("not_agent_work", "这一步命令行做不了")
        self.assertIsNone(core.route_hold(c))
        self.assertEqual(c["label"]["actor"], "agent_qa")
        self.assertEqual(c["proposal"]["agent"], "QA-Neon-N")

    def test_a_step_that_may_go_is_not_routed(self):
        for c in (self.card("", "", verdict="go"), self.card("duplicate", "和 TON-2 重复"), {"label": {"actor": "agent_qa"}, "proposal": {"blocked": "没人"}, "check": None}):
            self.assertIsNone(core.route_hold(c))
            self.assertEqual(c["label"]["actor"], "agent_qa")


class CriticalPathAndHeavyWip(unittest.TestCase):
    def test_serves_and_priority_strictly_order_dispatch(self):
        def mk(cid, milestone=None, support=None, serves=None, priority=None, idle_min=60):
            c = card(cid, actor="agent_build", milestone=milestone, support=support, priority=priority, idle_min=idle_min, metadata={})
            if serves:
                c["label"] = dict(c["label"], serves=serves)
            return c

        items = [
            mk("TON-none", serves="none", priority="urgent", idle_min=500),
            mk("TON-lc", milestone="LC", priority="urgent", idle_min=400),
            mk("TON-20-low", milestone="2.0", priority="low", idle_min=900),
            mk("TON-20-urg", milestone="2.0", priority="urgent", idle_min=30),
            mk("TON-infra", support="infra", priority="medium", idle_min=60),
            mk("TON-ops", support="ops", priority="high", idle_min=30),
            mk("TON-15-med", milestone="1.5", priority="medium", idle_min=200),
            mk("TON-15-high", milestone="1.5", priority="high", idle_min=20),
            mk("TON-13-low", milestone="1.3", priority="low", idle_min=10),
            mk("TON-13-urg", milestone="1.3", priority="urgent", idle_min=5),
        ]
        core.sort_for_dispatch(items)
        self.assertEqual(
            [c["id"] for c in items],
            ["TON-13-urg", "TON-13-low", "TON-15-high", "TON-15-med", "TON-ops", "TON-infra", "TON-20-urg", "TON-20-low", "TON-lc", "TON-none"],
        )

    def test_critical_path_cards_preempt_idle_seats_before_2_0_low_priority(self):
        roster = {"agents": {"Builder-Sol-W": dict(agent("codex", "winbox"), model="gpt-6.2-sol")},
                  "by_id": {"id-codexwinbox": "Builder-Sol-W"}}
        c20 = card("TON-20", actor="agent_build", assignee="无", assignee_vendor=None, milestone="2.0", priority="low", idle_min=600, metadata={})
        c15 = card("TON-15", actor="agent_build", assignee="无", assignee_vendor=None, milestone="1.5", priority="high", idle_min=30, metadata={})
        batch = [c20, c15]
        core.sort_for_dispatch(batch)
        ld = core.count_load(batch, roster)
        for c in batch:
            p = core.propose(c, roster, FLEET, QUOTA, ld)
            c["proposal"] = p
            if p.get("agent"):
                ld["agent"][p["agent"]] = ld["agent"].get(p["agent"], 0) + 1
                ld["running"][p["agent"]] = ld["running"].get(p["agent"], 0) + 1
        self.assertEqual(c15["proposal"].get("agent"), "Builder-Sol-W")
        self.assertNotIn("agent", c20["proposal"])

    def test_heavy_agent_build_never_stacks_second_card_on_running_seat(self):
        roster = {"agents": {
            "Builder-Sol-W": dict(agent("codex", "winbox", mx=3), model="gpt-6.2-sol"),
            "Builder-Neon-W": dict(agent("antigravity", "winbox", mx=3), model="gemini-4-neon"),
        }}
        roster["by_id"] = {v["id"]: k for k, v in roster["agents"].items()}
        busy_card = card("TON-100", actor="agent_build", active=["Builder-Sol-W"], runs=[run("Builder-Sol-W", mins(-10), "running")])
        ld = core.count_load([busy_card], roster)
        for diff in ("normal", "hard"):
            heavy = card("TON-101", actor="agent_build", assignee="无", assignee_vendor=None, idle_min=30, metadata={})
            heavy["label"] = dict(heavy["label"], difficulty=diff)
            p = core.propose(heavy, roster, FLEET, QUOTA, ld)
            self.assertEqual(p.get("agent"), "Builder-Neon-W", diff)                    # Builder-Sol-W has mx=3, yet WIP=1 routes heavy card to idle seat
        # Even if assigned to Builder-Sol-W, a normal/hard card reroutes to the idle seat when Builder-Sol-W is already running
        assigned_heavy = card("TON-102", actor="agent_build", assignee="Builder-Sol-W", idle_min=30, metadata={})
        assigned_heavy["label"] = dict(assigned_heavy["label"], difficulty="normal")
        p_asg = core.propose(assigned_heavy, roster, FLEET, QUOTA, ld)
        self.assertEqual(p_asg.get("agent"), "Builder-Neon-W")
        self.assertIn("重卡不叠派", p_asg.get("reroute") or "")
        # Light agent_build may still share remaining mx=3 capacity on its assigned seat
        light = card("TON-103", actor="agent_build", assignee="Builder-Sol-W", idle_min=30, metadata={})
        light["label"] = dict(light["label"], difficulty="light")
        self.assertEqual(core.propose(light, roster, FLEET, QUOTA, ld).get("agent"), "Builder-Sol-W")


class HardPlatformAffinityAndCrossVendorQA(unittest.TestCase):
    def test_mac_ios_and_tailscale_xcode_tart_never_go_to_pure_windows_even_if_must_run_false(self):
        roster = {"agents": {
            "Builder-Sol-W": dict(agent("codex", "winbox"), model="gpt-6.2-sol"),
            "Builder-Astra-S": dict(agent("codex", "studio"), model="gpt-6.2-astra"),
            "QA-Sonnet": dict(agent("claude", "winbox"), model="claude-sonnet-5-5"),
            "QA-Neon-S": dict(agent("antigravity", "studio"), model="gemini-4-neon"),
        }}
        roster["by_id"] = {v["id"]: k for k, v in roster["agents"].items()}
        for kw_title, end, plat in (
            ("iOS 登录状态栏恢复检查", "ios", "any"),
            ("Mac 客户端更新包签名核验", "mac", "any"),
            ("本机 Tailscale 路由与 utun 冲突诊断", "other", "any"),
            ("用 Xcode 与 Tart 干净环境排查启动崩溃", "other", "any"),
        ):
            b = card("TON-201", actor="agent_build", title=kw_title, assignee="无", assignee_vendor=None, idle_min=30, metadata={})
            b["label"] = dict(b["label"], end=end, platform=plat, must_run=False, next_action=kw_title)
            pb = core.propose(b, roster, FLEET, QUOTA, NO_LOAD)
            self.assertEqual(pb.get("machine"), "studio", kw_title)
            q = card("TON-202", actor="agent_qa", title=kw_title, assignee="Builder-Sol-W", idle_min=30, metadata={})
            q["label"] = dict(q["label"], end=end, platform=plat, must_run=False, next_action=kw_title)
            pq = core.propose(q, roster, FLEET, QUOTA, NO_LOAD)
            self.assertEqual(pq.get("machine"), "studio", kw_title)

    def test_windows_nic_driver_registry_msi_never_go_to_non_windows_even_if_must_run_false(self):
        roster = {"agents": {
            "Builder-Astra-S": dict(agent("codex", "studio"), model="gpt-6.2-astra"),
            "Builder-Sol-W": dict(agent("codex", "winbox"), model="gpt-6.2-sol"),
            "QA-Neon-S": dict(agent("antigravity", "studio"), model="gemini-4-neon"),
            "QA-Sonnet": dict(agent("claude", "winbox"), model="claude-sonnet-5-5"),
        }}
        roster["by_id"] = {v["id"]: k for k, v in roster["agents"].items()}
        for kw_title in (
            "Windows 本机网卡与路由泄漏实测",
            "WinTun 驱动安装与卸载残留排查",
            "注册表启动项与服务自恢复验证",
            "MSI 安装包升级回滚实测",
        ):
            b = card("TON-301", actor="agent_build", title=kw_title, assignee="Builder-Astra-S", assignee_vendor="codex", idle_min=30, metadata={})
            b["label"] = dict(b["label"], end="other", platform="any", must_run=False, next_action=kw_title)
            pb = core.propose(b, roster, FLEET, QUOTA, NO_LOAD)
            self.assertEqual(pb.get("machine"), "winbox", kw_title)
            q = card("TON-302", actor="agent_qa", title=kw_title, assignee="Builder-Sol-W", idle_min=30, metadata={})
            q["label"] = dict(q["label"], end="other", platform="any", must_run=False, next_action=kw_title)
            pq = core.propose(q, roster, FLEET, QUOTA, NO_LOAD)
            self.assertEqual((pq.get("agent"), pq.get("machine")), ("QA-Sonnet", "winbox"), kw_title)

    def test_qa_avoids_parent_card_and_recent_delivery_comment_vendor(self):
        # Case 1 (TON-2669 pattern): unassigned QA child card whose parent card was built by Antigravity
        parent = card("TON-2650", actor="parent", assignee="Builder-Neon-W", assignee_vendor="antigravity", built_vendor="antigravity", metadata={})
        child = card("TON-2669", actor="agent_qa", assignee="无", assignee_vendor=None, parent_id="TON-2650", parent="TON-2650",
                     comments=[{"by": "负责人账号", "at": "2026-12-07T03:00", "text": "子卡拆出，请独立验收"}], metadata={})
        by_id = core.build_card_lookup([parent, child], {}, ROSTER)
        p1 = core.propose(child, ROSTER, FLEET, QUOTA, NO_LOAD, cards_by_id=by_id)
        self.assertNotEqual(p1.get("vendor"), "antigravity")
        self.assertIn(p1.get("agent"), ("QA-Sol-S", "QA-Sonnet"))
        # Case 2: card assigned to Codex/unassigned, but latest delivery comment was posted by Antigravity builder (followed by a QA refusal)
        delivered = card("TON-2670", actor="agent_qa", assignee="无", assignee_vendor=None, comments=[
            {"by": "Builder-Neon-W", "at": "2026-12-07T03:10", "text": "已提交修复 PR #512，单测全绿，请验收"},
            {"by": "QA-Neon-S", "at": "2026-12-07T03:15", "text": "请改派：同厂商不自验"},
        ], metadata={})
        p2 = core.propose(delivered, ROSTER, FLEET, QUOTA, NO_LOAD)
        self.assertNotEqual(p2.get("vendor"), "antigravity")
        # Case 3: member CLI comment explicitly attributing delivery to Antigravity / Carbon
        cli_deliv = card("TON-2671", actor="agent_qa", assignee="负责人", assignee_vendor=None, comments=[
            {"by": "负责人账号", "at": "2026-12-07T03:20", "text": "Antigravity 已完成修复并提交 PR #515，请异厂验收"},
        ], metadata={})
        p3 = core.propose(cli_deliv, ROSTER, FLEET, QUOTA, NO_LOAD)
        self.assertNotEqual(p3.get("vendor"), "antigravity")
        # Case 4: milestone gate card assigned to Architect-Opus (claude) does NOT block QA-Sonnet when Antigravity built the child
        gate = card("TON-2317", actor="parent", assignee="Architect-Opus", assignee_vendor="claude", is_gate=True, metadata={})
        feat = card("TON-2672", actor="agent_qa", assignee="Builder-Neon-W", assignee_vendor="antigravity", parent_id="TON-2317", metadata={})
        roster_two = {"agents": {"Builder-Neon-W": ROSTER["agents"]["Builder-Neon-W"], "QA-Neon-S": ROSTER["agents"]["QA-Neon-S"],
                                 "QA-Sonnet": ROSTER["agents"]["QA-Sonnet"], "Architect-Opus": agent("claude", "winbox")}}
        p4 = core.propose(feat, roster_two, FLEET, QUOTA, NO_LOAD, cards_by_id={"TON-2317": gate, "TON-2672": feat})
        self.assertEqual(p4.get("agent"), "QA-Sonnet")

    def test_a_child_with_its_own_delivery_does_not_take_the_vendors_of_an_umbrella_card(self):
        # TON-2111 under the decision list TON-2023: the list was last touched by Claude and Antigravity for other children
        umbrella = card("TON-2023", actor="parent", assignee="无", assignee_vendor=None, built_vendor="claude", metadata={}, comments=[
            {"by": "Builder-Neon-W", "at": "2026-12-06T10:00", "text": "另一项已提交 PR #530，请验收"}])
        child = card("TON-2111", actor="agent_qa", assignee="Builder-Sol-W", assignee_vendor="codex", built_vendor="codex", parent_id="TON-2023", parent="TON-2023",
                     comments=[{"by": "Builder-Sol-W", "at": "2026-12-07T01:40", "text": "已提交 PR #544，单测全绿，请验收"}], metadata={})
        by_id = core.build_card_lookup([umbrella, child], {}, ROSTER)
        self.assertEqual(core.qa_author_vendors(child, ROSTER, by_id), {"codex"})
        # the same parent, when it is the card that was built and the child is only its check: still inherited
        built = dict(umbrella, label=dict(umbrella["label"], actor="agent_qa"))
        self.assertEqual(core.qa_author_vendors(child, ROSTER, {"TON-2023": built, "TON-2111": child}), {"codex", "claude", "antigravity"})
        # a first version by one vendor and a fix by another on the child: both are its authors (checker's input, TON-2798:
        # QA-Sonnet was proposed for a card carrying Claude's own PR)
        roster = {"agents": dict(ROSTER["agents"], **{"Builder-Fable-W": agent("claude", "winbox")})}
        two = dict(child, comments=[{"by": "Builder-Fable-W", "at": "2026-12-06T20:00", "text": "第一版已提交 PR #544，单测全绿，请验收"},
                                    {"by": "QA-Neon-S", "at": "2026-12-06T22:00", "text": "打回：第 2 项没过"},
                                    {"by": "Builder-Sol-W", "at": "2026-12-07T01:40", "text": "按验收意见修了一处，已提交 PR #545，请验收"}])
        self.assertEqual(core.qa_author_vendors(two, roster, {"TON-2023": umbrella, "TON-2111": two}), {"codex", "claude"})
        p = core.propose(two, roster, FLEET, QUOTA, NO_LOAD, cards_by_id={"TON-2023": umbrella, "TON-2111": two})
        self.assertNotEqual((roster["agents"].get(p.get("agent") or "") or {}).get("vendor"), "claude", p)
        # a build on top of a scout's findings: the scout's vendor delivered to the card too (second check, TON-2798: QA-Grok-W
        # was proposed). Read the same whether it is the latest comment or an earlier one.
        roster = {"agents": dict(roster["agents"], **{"Scout-Grok": agent("grok", "winbox"), "QA-Grok-W": agent("grok", "winbox")})}
        scouted = dict(child, comments=[{"by": "Scout-Grok", "at": "2026-12-06T20:00", "text": "调研结论已交付：三种方案对比已写在卡上"},
                                        {"by": "Builder-Sol-W", "at": "2026-12-07T01:40", "text": "按结论实现，已提交 PR #545，请验收"}])
        self.assertEqual(core.qa_author_vendors(scouted, roster, {"TON-2023": umbrella, "TON-2111": scouted}), {"codex", "grok"})
        p = core.propose(scouted, roster, FLEET, QUOTA, NO_LOAD, cards_by_id={"TON-2023": umbrella, "TON-2111": scouted})
        self.assertNotIn((roster["agents"].get(p.get("agent") or "") or {}).get("vendor"), ("grok", "codex"), p)
        # a scout's or an architect's run that left no word on the card is not a delivery to it (TON-2111 as it really is)
        quiet = dict(child, runs=[{"agent": "Scout-Grok", "status": "completed"}, {"agent": "Builder-Sol-W", "status": "completed"}])
        self.assertEqual(core.qa_author_vendors(quiet, roster, {"TON-2023": umbrella, "TON-2111": quiet}), {"codex"})
        # ... also when the first version left no comment, only a finished run; a hand-back and a run still going are not deliveries
        ran = dict(child, runs=[{"agent": "Builder-Fable-W", "status": "completed"}, {"agent": "Builder-Neon-W", "status": "running"}],
                   comments=child["comments"] + [{"by": "Builder-Neon-W", "at": "2026-12-07T02:00", "text": "做不了：这台机器读不到仓库，请改派"}])
        self.assertEqual(core.qa_author_vendors(ran, roster, {"TON-2023": umbrella, "TON-2111": ran}), {"codex", "claude"})
        # a child with nothing delivered under an umbrella: inherited as before
        bare = card("TON-2112", actor="agent_qa", assignee="无", assignee_vendor=None, parent_id="TON-2023", parent="TON-2023", metadata={})
        self.assertEqual(core.qa_author_vendors(bare, ROSTER, {"TON-2023": umbrella, "TON-2112": bare}), {"claude", "antigravity"})


class QuotaHeadroomSelection(unittest.TestCase):
    def setUp(self):
        core.RUNTIMES.clear()
        core.BANDS.clear()
        self.quota = {
            "fresh": True, "age_min": 3,
            "open": ["Claude", "Codex", "Gemini", "Grok"],
            "families": {
                "Claude": {"assign_now": True, "used_pct": 82},
                "Codex": {"assign_now": True, "used_pct": 84},
                "Gemini": {"assign_now": True, "used_pct": 43},
                "Grok": {"assign_now": True, "used_pct": 20},
            },
            "picks": {"engineering": "Claude>Codex>Gemini>Grok", "light": "Codex>Claude>Gemini>Grok", "reviewer": "Claude>Codex>Gemini>Grok"},
            "order": ["Claude", "Codex", "Gemini", "Grok"],
        }
        self.roster = {"agents": {
            "Builder-Opus-W": dict(agent("claude", "winbox"), model="claude-opus-5-5"),
            "Builder-Sonnet-W": dict(agent("claude", "winbox"), model="claude-sonnet-5-5"),
            "Builder-Sol-W": dict(agent("codex", "winbox"), model="gpt-6.2-sol"),
            "Builder-Terra-W": dict(agent("codex", "winbox"), model="gpt-6.1-terra"),
            "Builder-Astra-W": dict(agent("codex", "winbox"), model="gpt-6.2-astra"),
            "Builder-Neon-W": dict(agent("antigravity", "winbox"), model="gemini-4-neon"),
            "Builder-Hydro-W": dict(agent("antigravity", "winbox"), model="gemini-4-hydrogen"),
            "Builder-Grok-W": dict(agent("grok", "winbox"), model="grok-4.7"),
            "QA-Sonnet": dict(agent("claude", "winbox"), model="claude-sonnet-5-5"),
            "QA-Sol-W": dict(agent("codex", "winbox"), model="gpt-6.2-sol"),
            "QA-Neon-W": dict(agent("antigravity", "winbox"), model="gemini-4-neon"),
        }}
        self.roster["by_id"] = {v["id"]: k for k, v in self.roster["agents"].items()}

    def tearDown(self):
        core.RUNTIMES.clear()
        core.BANDS.clear()

    def test_light_and_normal_promote_proven_ample_headroom_while_unproven_stays_back(self):
        # Before Gemini/Grok are proven: scarce top vendor keeps its place rather than gambling on unproven seats
        c_norm = card("TON-401", actor="agent_build", assignee="无", assignee_vendor=None, idle_min=30, metadata={})
        c_norm["label"] = dict(c_norm["label"], difficulty="normal", work="engineering")
        self.assertEqual(core.propose(c_norm, self.roster, FLEET, self.quota, NO_LOAD).get("agent"), "Builder-Sonnet-W")
        # Once Gemini and Grok are proven on winbox: normal picks tier-matched Gemini (43%), light picks Gemini/Grok (<=55%) over Claude/Codex (>=75%)
        core.RUNTIMES[("winbox", "Gemini")] = {"ok": 5, "fault": None}
        core.RUNTIMES[("winbox", "Grok")] = {"ok": 3, "fault": None}
        self.assertEqual(core.propose(c_norm, self.roster, FLEET, self.quota, NO_LOAD).get("agent"), "Builder-Neon-W")
        c_light = card("TON-402", actor="agent_build", assignee="无", assignee_vendor=None, idle_min=30, metadata={})
        c_light["label"] = dict(c_light["label"], difficulty="light", work="engineering")
        p_light = core.propose(c_light, self.roster, FLEET, self.quota, NO_LOAD)
        self.assertIn(p_light.get("vendor"), ("antigravity", "grok"))
        # QA for a Codex build: Claude is 82% (>=75%), Gemini is 43% (<=55%, proven) -> QA-Neon-W promoted ahead of QA-Sonnet
        c_qa = card("TON-403", actor="agent_qa", assignee="Builder-Sol-W", assignee_vendor="codex", idle_min=30, metadata={})
        c_qa["label"] = dict(c_qa["label"], difficulty="normal", work="verify")
        self.assertEqual(core.propose(c_qa, self.roster, FLEET, self.quota, NO_LOAD).get("agent"), "QA-Neon-W")

    def test_hard_tasks_keep_claude_and_codex_first(self):
        core.RUNTIMES[("winbox", "Gemini")] = {"ok": 8, "fault": None}
        core.RUNTIMES[("winbox", "Grok")] = {"ok": 6, "fault": None}
        q_reordered = dict(self.quota, picks={"hard": "Gemini>Grok>Claude>Codex"}, order=["Grok", "Gemini", "Claude", "Codex"])
        c_hard = card("TON-404", actor="agent_build", assignee="无", assignee_vendor=None, idle_min=30, metadata={})
        c_hard["label"] = dict(c_hard["label"], difficulty="hard", work="engineering")
        p = core.propose(c_hard, self.roster, FLEET, q_reordered, NO_LOAD)
        self.assertIn(p.get("vendor"), ("claude", "codex"))
        self.assertIn(p.get("agent"), ("Builder-Opus-W", "Builder-Astra-W"))


class LedgerUnblockAndZombieReaper(unittest.TestCase):
    def test_ledger_decisions_invalidate_matching_owner_and_blocked_cards(self):
        import json as _json
        ledger_path = Path(tempfile.mkdtemp(prefix="ledger-")) / "LEDGER.json"
        judged_t = "2026-12-06T10:00:00Z"
        ledger_data = {
            "entries": [
                {"id": "L1", "type": "decision", "status": "active", "ts": "2026-12-06T11:30:00Z",
                 "text": "TON-501 已允许直接用测试账号跑完，不需负责人到场"},
                {"id": "L2", "type": "decision", "status": "active", "ts": "2026-12-06T19:40:00+08:00",   # 11:40Z > 10:00Z
                 "text": "骁龙本（zenbook）已插电开机放行，ARM64 实测全部交由 agent 执行"},
                {"id": "L3", "type": "decision", "status": "superseded", "ts": "2026-12-06T11:50:00Z",
                 "text": "TON-503 这条已失效"},
                {"id": "L4", "type": "decision", "status": "active", "ts": "2026-12-06T03:00:00Z",       # > 6h old at 12:00Z
                 "text": "TON-504 超过 6 小时的旧拍板"},
                {"id": "L5", "type": "decision", "status": "active", "ts": "2026-12-06T09:30:00Z",       # older than judged_at 10:00Z
                 "text": "winbox 早于上次判卡时间的拍板"},
            ]
        }
        ledger_path.write_text(_json.dumps(ledger_data, ensure_ascii=False), encoding="utf-8")

        c1 = card("TON-501", actor="owner", status="in_progress", title="测试账号验证")
        c2 = card("TON-502", actor="agent_build", status="blocked", title="ARM64 隧道实测", desc="需要在骁龙本上复测")
        c3 = card("TON-503", actor="owner", status="blocked", title="不该被失效条目触发")
        c4 = card("TON-504", actor="owner", status="blocked", title="不该被超窗条目触发")
        c5 = card("TON-505", actor="owner", status="blocked", title="WinBox 桌面检查", desc="在 winbox 上跑")
        c6 = card("TON-506", actor="agent_build", status="in_progress", title="普通在跑开发卡 TON-501 提及也不重判")
        cards = [c1, c2, c3, c4, c5, c6]
        state = {"cards": {}}
        for c in cards:
            c["fp"] = core.fingerprint(c)
            is_own = c["id"] != "TON-506"
            state["cards"][c["id"]] = {
                "fp": c["fp"],
                "label": dict(c["label"], actor="owner" if is_own else "agent_build", at=judged_t, failed=False),
                "proposal": {"blocked": "等负责人"} if is_own else {"agent": "Builder-Sol-W"},
                "check": {"verdict": "hold"} if is_own else {"verdict": "go"},
            }
        s = core_store.Store(":memory:")
        s.quarantine("TON-501", T0 - dt.timedelta(hours=1), 6, "等拍板", c1["fp"])
        ev = core.invalidate_by_ledger(cards, state, T0, ledger_file=ledger_path, store=s)
        self.assertEqual([e["card"] for e in ev], ["TON-501", "TON-502"])
        self.assertIsNone(state["cards"]["TON-501"]["fp"])
        self.assertIsNone(state["cards"]["TON-502"]["fp"])
        self.assertIn("负责人最新拍板", c1["facts"])
        self.assertIn("负责人最新拍板", c2["facts"])
        self.assertEqual(s.quarantined(T0), {})                                          # quarantine on TON-501 also lifted
        for untouched in ("TON-503", "TON-504", "TON-505", "TON-506"):
            self.assertIsNotNone(state["cards"][untouched]["fp"], untouched)

    def test_zombie_running_lease_past_75_min_is_reaped_and_rerouted_unless_active_progress(self):
        s = core_store.Store(":memory:")
        cancelled = []
        keep = core.cancel_run
        core.cancel_run = lambda rid, cid: (cancelled.append((rid, cid)) or True)
        os.environ.pop("DISPATCH_DRY", None)
        try:
            lid = s.issue("TON-600", "QA-Neon-S", "studio", "验收", "fp1", T0)
            s.mark(lid, "running", mins(1), run_id="run-QA-Neon-S-running")
            base_runs = [run("QA-Neon-S", mins(1), "running")]
            dispatch_cm = {"by": "负责人账号", "at": "2026-12-06T12:00", "text": core.CORE_TAG + "请验收（派单号 L%d）" % lid}
            # 1) 60 min in (< 75 min): still allowed to run
            c_60 = card("TON-600", runs=base_runs, comments=[dispatch_cm])
            self.assertIsNone(core.settle_lease(s.live()[0], c_60, True, mins(60)))
            # 2) 80 min in (> 75 min), but agent posted a progress comment at +40 min: NOT reaped
            c_cm = card("TON-600", runs=base_runs, comments=[dispatch_cm, {"by": "QA-Neon-S", "at": "2026-12-06T12:40", "text": "已完成一半用例，继续跑"}])
            self.assertIsNone(core.settle_lease(s.live()[0], c_cm, True, mins(80)))
            # 3) 80 min in (> 75 min), no comment, but PR updated at +50 min: NOT reaped
            c_pr = card("TON-600", runs=base_runs, comments=[dispatch_cm], pr_updated_at=iso(mins(50)))
            self.assertIsNone(core.settle_lease(s.live()[0], c_pr, True, mins(80)))
            # 4) 80 min in (> 75 min), no new comment and no new PR update: reaped, lease released, next round reroutes!
            c_dead = card("TON-600", runs=base_runs, comments=[dispatch_cm])
            out = core.settle_leases(s, [c_dead], ROSTER, mins(80))
            self.assertEqual(len(out), 1)
            self.assertEqual(out[0]["kind"], "run_failed")
            self.assertIn("75 分钟", out[0]["reason"])
            self.assertEqual(cancelled, [("run-QA-Neon-S-running", "TON-600")])
            self.assertIsNone(s.held("TON-600"))
            gate, avoid = core.card_gate(s, c_dead, mins(81), s.quarantined(mins(81)))
            self.assertIsNone(gate)
            self.assertIn("QA-Neon-S", avoid)
            p_next = core.propose(card("TON-600"), ROSTER, FLEET, QUOTA, NO_LOAD, avoid)
            self.assertEqual(p_next.get("agent"), "QA-Sonnet")
        finally:
            core.cancel_run = keep


class AntigravityClaudeGPoolTests(unittest.TestCase):
    def test_antigravity_claude_and_gpt_use_separate_quota_family_but_preserve_author_brand_qa_avoidance(self):
        self.assertEqual(core.seat_vendor("claude-sonnet-5-5-high", "antigravity"), "antigravity_claude")
        self.assertEqual(core.seat_vendor("claude-opus-5-5-high", "antigravity"), "antigravity_claude")
        self.assertEqual(core.seat_vendor("gpt-5.4-high", "antigravity"), "antigravity_gpt")
        self.assertEqual(core.seat_vendor("gemini-4-neon-high", "antigravity"), "antigravity")
        self.assertEqual(core.FAMILY["antigravity_claude"], "Claude-G")
        self.assertEqual(core.FAMILY["antigravity_gpt"], "Claude-G")
        # Cross-vendor QA avoidance: Claude-G must never self-review native Claude (and vice versa),
        # while freely reviewing Codex / Gemini / MiniMax / Grok even when native Claude quota is closed.
        roster = {"agents": {
            "Builder-Opus": dict(agent("claude", "studio"), model="claude-opus-4-6"),
            "Builder-ClaudeG-S": dict(agent("antigravity_claude", "studio"), model="claude-sonnet-5-5-high"),
            "Builder-Neon": dict(agent("antigravity", "studio"), model="gemini-4-neon-high"),
            "QA-Sonnet": dict(agent("claude", "studio"), model="claude-sonnet-4-6"),
            "QA-ClaudeG-S": dict(agent("antigravity_claude", "studio"), model="claude-sonnet-5-5-medium"),
            "QA-Sol-S": dict(agent("codex", "studio"), model="gpt-5.4-medium"),
        }}
        roster["by_id"] = {v["id"]: k for k, v in roster["agents"].items()}
        quota_claude_closed = {
            "fresh": True, "age_min": 1,
            "open": ["Claude-G"],
            "families": {
                "Claude": {"assign_now": False, "action": "ease", "used_pct": 98.0, "why": "held"},
                "Claude-G": {"assign_now": True, "action": "fill", "used_pct": 1.3, "why": "open"},
            },
            "picks": {"engineering": "Claude-G", "reviewer": "Claude-G"},
            "order": ["Claude-G"],
        }
        # 1) Native Claude is closed, Claude-G is open -> Builder-ClaudeG-S takes engineering work
        c_build = card("TON-701", actor="agent_build", assignee="Builder-Opus", assignee_vendor="claude")
        self.assertEqual(core.propose(c_build, roster, FLEET, quota_claude_closed, NO_LOAD).get("agent"), "Builder-ClaudeG-S")
        # 2) Card built by native Claude -> QA-ClaudeG-S is blocked as same author brand ("和作者同厂商")
        c_qa_claude = card("TON-702", actor="agent_qa", assignee="Builder-Opus", assignee_vendor="claude")
        p_blocked = core.propose(c_qa_claude, roster, FLEET, quota_claude_closed, NO_LOAD)
        self.assertIn("和作者同厂商", p_blocked.get("blocked", ""))
        # 3) Card built by Antigravity Gemini -> QA-ClaudeG-S CAN verify it!
        c_qa_gemini = card("TON-703", actor="agent_qa", assignee="Builder-Neon", assignee_vendor="antigravity")
        self.assertEqual(core.propose(c_qa_gemini, roster, FLEET, quota_claude_closed, NO_LOAD).get("agent"), "QA-ClaudeG-S")

    def test_tonii_desktop_benchmark_auto_reroutes_to_winbox_when_tonii_lacks_desktop_or_in_use(self):
        import copy
        fleet = copy.deepcopy(FLEET)
        fleet["machines"]["tonii"] = {"name": "5090", "os": "windows", "arch": "x64", "platforms": ["windows", "any"],
                                      "caps": ["dotnet", "gpu-rtx5090", "windows-real-machine"], "wip": 1, "owner_in_use": True,
                                      "busy": ["gpu-rtx5090"], "reserved": {"gpu-rtx5090": "负责人正在 5090 玩游戏"}}
        fleet["machines"]["winbox"]["caps"] = ["dotnet", "windows-real-machine", "desktop-ui", "android-emulator"]
        roster = {"agents": {
            "QA-Neon-T": dict(agent("antigravity", "tonii"), model="gemini-4-neon-high"),
            "QA-Sol-W": dict(agent("codex", "winbox"), model="gpt-5.4-medium"),
            "Builder-Sol-W": dict(agent("codex", "winbox"), model="gpt-5.4-high"),
        }}
        roster["by_id"] = {v["id"]: k for k, v in roster["agents"].items()}
        c_win = card("TON-710", actor="agent_build", assignee="QA-Neon-T", assignee_vendor="antigravity")
        c_win["label"] = dict(c_win["label"], platform="windows", must_run=True, caps=["windows-real-machine"],
                              next_action="在 tonii 前台桌面运行 WinUI OrbitApp.exe --capture 窗口性能基准")
        p = core.propose(c_win, roster, fleet, QUOTA, NO_LOAD, frozenset({"@tonii"}))
        self.assertEqual(p.get("machine"), "winbox")
        self.assertEqual(p.get("agent"), "Builder-Sol-W")


class TheAndroidProbeOnlyLooks(unittest.TestCase):
    """12-08, TON-2855: the probe set the test package's ACTIVATE_VPN on every round and then told the judge it was
    granted without reading the result. It reads now, and writes nothing."""

    LINE = "List of devices attached\nR5CW1\tdevice product:q2q model:SM_F971B device:q2q transport_id:1\n"

    def probe(self, appops_out):
        calls = []

        def fake(cmd, **kw):
            calls.append(list(cmd))
            if cmd[1:] == ["devices", "-l"]:
                return mock.Mock(stdout=self.LINE)
            if "dumpsys" in cmd:
                return mock.Mock(stdout="mDreamingLockscreen=false")
            if "getprop" in cmd:
                return mock.Mock(stdout="LOADED\n")
            if "appops" in cmd:
                return mock.Mock(stdout=appops_out)
            return mock.Mock(stdout="")

        with mock.patch.object(core.os.path, "exists", return_value=True), \
                mock.patch.object(core.subprocess, "run", side_effect=fake), \
                mock.patch.dict(os.environ, {"DISPATCH_NO_DEVICES": ""}):
            info = core.studio_android_status()
        return info, calls

    def test_it_never_writes_an_appops_setting(self):
        info, calls = self.probe("ACTIVATE_VPN: allow\n")
        self.assertTrue(info["fold8_unlocked"])
        self.assertTrue(info["fold8_sim"])
        self.assertEqual([c for c in calls if "appops" in c and "set" in c], [])          # nothing is granted by the probe
        self.assertEqual([c for c in calls if "appops" in c], [[core.ADB, "-s", "R5CW1", "shell", "appops", "get",
                                                                core.FOLD8_TEST_PKG, "ACTIVATE_VPN"]])

    def test_it_reports_what_it_read_instead_of_assuming_it(self):
        allowed, _ = self.probe("ACTIVATE_VPN: allow; time=2026-12-08T07:43\n")
        self.assertTrue(allowed["fold8_vpn_allowed"])
        for out in ("ACTIVATE_VPN: default\n", "ACTIVATE_VPN: deny\n", "No operations.\n", ""):
            info, _ = self.probe(out)
            self.assertFalse(info["fold8_vpn_allowed"], out)


class AMachineIsTriedAgainOnceTheReasonIsGone(unittest.TestCase):
    """12-08, TON-2855: a machine that answered 「做不了」 was avoided for six hours even after the unified entry and
    the Android test devices had changed (TON-2550 / TON-2669 / TON-2824 kept their Studio seats out)."""

    def setUp(self):
        self.s = core_store.Store(Path(tempfile.mkdtemp(prefix="changed-")) / "core.db")
        self.fleet = {"machines": {
            "studio": {"name": "Studio", "caps": ["xcode", "android-device"], "platforms": ["apple", "any"], "reserved": {}},
            "winbox": {"name": "WinBox", "caps": ["dotnet"], "platforms": ["windows", "any"], "reserved": {}}}}

    def note(self, devices, entry, at=T0):
        with mock.patch.object(core, "studio_android_status", return_value=devices), \
                mock.patch.object(core, "entry_file_state", return_value=entry), \
                mock.patch.object(core, "ENTRIES", {}):
            core.note_machine_changes(self.s, self.fleet, at)

    def test_the_entry_file_and_the_android_devices_are_part_of_what_changed(self):
        said = {"settled_at": "2026-12-06T11:30:00Z", "machine": "studio"}
        self.note({"fold8_unlocked": False}, {"entry": "missing"})
        self.assertEqual(self.s.get("machine:changed"), {})                                  # first sight records, it does not claim a change
        self.assertTrue(core.refusal_stands(said, (self.s.get("machine:changed") or {}).get("studio"), T0))
        self.note({"fold8_unlocked": False}, {"entry": "missing"})                          # nothing moved: no new stamp
        self.assertEqual(self.s.get("machine:changed"), {})
        self.note({"fold8_unlocked": True}, {"entry": "missing"})                           # the Fold8 came back, unlocked
        self.assertEqual((self.s.get("machine:changed") or {}).get("studio"), core.stamp(T0))
        self.assertNotIn("winbox", self.s.get("machine:changed") or {})                      # another machine's state is its own
        self.assertFalse(core.refusal_stands(said, (self.s.get("machine:changed") or {}).get("studio"), T0))

    def test_a_new_entry_file_alone_also_lifts_the_avoidance(self):
        self.note({"fold8_unlocked": False}, {"entry": "missing"})
        self.note({"fold8_unlocked": False}, {"entry": 4321, "entry_mtime": 7})
        self.assertEqual((self.s.get("machine:changed") or {}).get("studio"), core.stamp(T0))

    def test_the_card_stops_avoiding_the_machine_once_it_changed(self):
        lid = self.s.issue("TON-2550", "QA-Neon-S", "studio", "验收", "fp1", mins(-60))
        self.s.mark(lid, "done", mins(-30), reason=core.REFUSED_WORD + "Fold8 测试包没有 VPN 授权")
        c = {"id": "TON-2550", "fp": "fp1"}
        self.note({"fold8_unlocked": False}, {"entry": "missing"})
        gate, avoid = core.card_gate(self.s, c, T0, {})
        self.assertIsNone(gate)
        self.assertIn("@studio", avoid)                                                     # it said no there and nothing has changed since
        self.note({"fold8_unlocked": True}, {"entry": 4321, "entry_mtime": 7})              # the reason is gone
        gate, avoid = core.card_gate(self.s, c, T0, {})
        self.assertIsNone(gate)
        self.assertNotIn("@studio", avoid)                                                  # well inside the six hours: lifted early


class TheHandOutNamesWhoseUACStopsTheSeat(unittest.TestCase):
    """12-08, TON-2855: the hand-out said only the 5090's UAC stops a seat, so a card sent to WinBox or 骁龙本 said
    nothing about it."""

    def test_every_windows_machine_names_its_own_uac(self):
        self.assertEqual(core.uac_stop_word("tonii", {"os": "windows", "name": "5090"}), "5090 UAC")
        for mid, name in (("winbox", "WinBox"), ("zenbook", "骁龙本")):
            word = core.uac_stop_word(mid, {"os": "windows", "name": name})
            self.assertIn(name, word)
            self.assertIn("UAC", word)
            self.assertNotIn("5090", word)
        self.assertEqual(core.uac_stop_word("studio", {"os": "macos", "name": "Studio"}), "5090 UAC")   # a Mac keeps the old wording
        self.assertEqual(core.uac_stop_word("winbox", None), "5090 UAC")                                # an unknown machine: nothing invented


class ASameVendorHandBackIsNotAboutTheMachine(unittest.TestCase):
    """12-08, TON-2550: QA-Neon-S answered 「同厂回避，请改派 Studio 异厂 QA-Sol-S 或 QA-M4-S」 at 08:32Z and every other
    seat on Studio was kept off the card until 14:32Z, because any hand-back booked the machine. The same seat had said
    the same thing on 12-07 15:40Z and was sent again the next day."""

    WORD = core.REFUSED_WORD + "同厂回避，请改派 Studio 异厂 QA-Sol-S 或 QA-M4-S"

    def setUp(self):
        self.s = core_store.Store(Path(tempfile.mkdtemp(prefix="samevendor-")) / "core.db")
        first = self.s.issue("TON-2550", "QA-Neon-S", "studio", "验收", "fp0", core.parse_ts("2026-12-07T15:40:00Z"))
        self.s.mark(first, "done", core.parse_ts("2026-12-07T15:41:00Z"), reason=self.WORD)
        second = self.s.issue("TON-2550", "QA-Neon-S", "studio", "验收", "fp1", core.parse_ts("2026-12-08T08:30:00Z"))
        self.s.mark(second, "done", core.parse_ts("2026-12-08T08:32:00Z"), reason=self.WORD)
        self.t = core.parse_ts("2026-12-08T08:40:00Z")
        self.c = {"id": "TON-2550", "fp": "fp1"}

    def test_the_machine_is_not_avoided_and_the_seat_and_its_vendor_are(self):
        gate, avoid = core.card_gate(self.s, self.c, self.t, {})          # no roster needed for this: the machine must be open
        self.assertIsNone(gate)
        self.assertNotIn("@studio", avoid)                               # its word was about its own vendor, not about Studio
        self.assertIn("QA-Neon-S", avoid)
        _, with_vendor = core.card_gate(self.s, self.c, self.t, {}, ROSTER)
        self.assertIn("vendor:antigravity", with_vendor)

    def test_the_word_stands_past_the_day_the_tries_remember(self):
        late = core.parse_ts("2026-12-09T09:00:00Z")          # both hand-backs are older than the 24 hours the tries look back
        gate, avoid = core.card_gate(self.s, dict(self.c, fp="fp2"), late, {}, ROSTER)
        self.assertIsNone(gate)
        self.assertIn("QA-Neon-S", avoid)
        self.assertIn("vendor:antigravity", avoid)
        self.assertNotIn("@studio", avoid)

    def test_another_vendors_seat_on_the_same_machine_still_verifies(self):
        _, avoid = core.card_gate(self.s, self.c, self.t, {}, ROSTER)
        q = card("TON-2550", actor="agent_qa", assignee="QA-Sonnet", assignee_vendor="claude", metadata={})
        p = core.propose(q, ROSTER, FLEET, QUOTA, NO_LOAD, avoid)
        self.assertEqual(p.get("machine"), "studio", p)                       # Studio is open: only that seat and its vendor are off
        self.assertNotEqual((ROSTER["agents"].get(p.get("agent")) or {}).get("vendor"), "antigravity", p)

    def test_the_checkers_word_does_not_keep_its_vendor_off_building(self):
        _, avoid = core.card_gate(self.s, self.c, self.t, {}, ROSTER)
        b = card("TON-2550", actor="agent_build", assignee="Builder-Neon-W", status="in_progress", metadata={})
        p = core.propose(b, ROSTER, FLEET, QUOTA, NO_LOAD, avoid)
        self.assertEqual(p.get("agent"), "Builder-Neon-W", p)

    def test_a_handback_about_the_machine_still_avoids_the_machine(self):
        lid = self.s.issue("TON-2551", "QA-Sol-S", "studio", "验收", "fp1", core.parse_ts("2026-12-08T08:30:00Z"))
        self.s.mark(lid, "done", core.parse_ts("2026-12-08T08:32:00Z"), reason=core.REFUSED_WORD + "这台机器上没有安卓真机")
        _, avoid = core.card_gate(self.s, {"id": "TON-2551", "fp": "fp1"}, self.t, {}, ROSTER)
        self.assertIn("@studio", avoid)
        self.assertNotIn("vendor:codex", avoid)


if __name__ == "__main__":
    unittest.main()
