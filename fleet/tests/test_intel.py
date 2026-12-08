"""Faults are told apart and held where they belong; whoever takes over is told what is there; the model record is built
from the fleet's own work and nothing else moves a model up or down."""
import datetime as dt
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["DISPATCH_NO_DEVICES"] = "1"
import core_store  # noqa: E402
import dispatch_shadow as core  # noqa: E402
import intel  # noqa: E402
from test_core import FLEET, NO_LOAD, QUOTA, ROSTER, T0, card, iso, mins, run  # noqa: E402


def mem():
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    return intel.Intel(db)


class FaultsAreToldApart(unittest.TestCase):
    def test_the_five_kinds(self):
        k = intel.fault_kind
        self.assertEqual(k("agent_error.provider_quota_limit"), "quota")
        self.assertEqual(k("You've hit your weekly limit"), "quota")
        self.assertEqual(k("401 Unauthorized: token has expired"), "login")
        self.assertEqual(k("The model is overloaded (529)"), "model")
        self.assertEqual(k("派出 4 分钟没有产生任务", online=False), "offline")
        self.assertEqual(k("运行环境掉线，没有接单"), "offline")
        self.assertEqual(k("xcodebuild exited with code 65"), "task")
        self.assertEqual(k("派出 4 分钟没有产生任务"), "task")                       # online and silent: that is the agent's own

    def setUp(self):
        self.s = core_store.Store(Path(tempfile.mkdtemp(prefix="intel-")) / "core.db")
        core.INTEL = intel.Intel(self.s.db)
        core.FAULT_HOLDS.clear()

    def tearDown(self):
        core.INTEL = None
        core.FAULT_HOLDS.clear()
        core.BANDS.clear()

    def settle(self, why, agent="QA-Sol-S", machine="studio"):
        lid = self.s.issue("TON-1", agent, machine, "验收", "fp1", T0)
        self.s.mark(lid, "running", T0)
        core.INTEL.open(lid, T0, "TON-1", agent, "m", "Codex", machine, "verify", "normal", "验收")
        c = card(runs=[run(agent, mins(1), "failed", 20, why=why)])
        return core.settle_leases(self.s, [c], ROSTER, mins(3))

    def test_a_quota_failure_holds_the_vendor_not_the_agent(self):
        out = self.settle("agent_error.provider_quota_limit")
        self.assertEqual((out[0]["kind"], out[0]["fault"]), ("run_failed", "quota"))
        self.assertEqual(self.s.agent_health(), [])                                   # the agent's own record stays clean
        core.FAULT_HOLDS.update(core.faults_now(self.s, mins(4)))
        self.assertIn("vendor:Codex", core.FAULT_HOLDS)
        p = core.propose(card(), ROSTER, FLEET, QUOTA, NO_LOAD)
        self.assertNotEqual(ROSTER["agents"][p["agent"]]["vendor"], "codex")          # another vendor carries on
        self.assertEqual(core.faults_now(self.s, mins(40)), {})                       # and the vendor is back by itself
        self.assertEqual(core.INTEL.profiles()[0]["n"], 0)                            # not the model's doing: not in its record
        self.assertEqual(core.INTEL.profiles()[0]["outside_faults"], 1)

    def test_a_lost_login_holds_that_machine_and_vendor_only(self):
        self.settle("401 Unauthorized: not logged in")
        core.FAULT_HOLDS.update(core.faults_now(self.s, mins(4)))
        self.assertEqual(list(core.FAULT_HOLDS), ["runtime:studio/codex"])

    def test_a_failed_task_counts_against_the_agent_as_before(self):
        self.settle("xcodebuild exited with code 65")
        self.assertEqual(self.s.agent_health()[0]["fails"], 1)
        self.assertEqual(core.faults_now(self.s, mins(4)), {})

    def test_a_run_that_only_said_it_cannot_is_not_a_delivery(self):
        lid = self.s.issue("TON-1", "QA-Sol-S", "studio", "验收", "fp1", T0)
        self.s.mark(lid, "running", T0)
        core.INTEL.open(lid, T0, "TON-1", "QA-Sol-S", "m", "Codex", "studio", "verify", "normal", "验收")
        c = card(runs=[run("QA-Sol-S", mins(1), "completed", 90)], comments=[{"by": "QA-Sol-S", "at": "2026-12-06T12:02", "text": "请改派：这台机器只许无头命令行，两项实测均未启动。"}])
        core.settle_leases(self.s, [c], ROSTER, mins(4))
        row = core.INTEL._rows("SELECT result, fault FROM work")[0]
        self.assertEqual((row["result"], row["fault"]), ("refused", "env"))


class RunFailureText(unittest.TestCase):
    def test_a_login_the_daemon_cannot_use_is_not_the_agents_failure(self):
        why = core.run_why({"failure_reason": "agent_error.unknown",
                            "error": 'grok authentication setup failed: Grok advertised unsupported authentication methods ["grok.com"]; update Multica'})
        self.assertEqual(intel.fault_kind(why), "login")
        self.assertEqual(intel.fault_kind(core.run_why({"failure_reason": "agent_error.unknown", "error": "xcodebuild exited with code 65"})), "task")
        self.assertEqual(core.run_why({"failure_reason": None, "error": None}), "")


class TakingOver(unittest.TestCase):
    def setUp(self):
        self.s = core_store.Store(Path(tempfile.mkdtemp(prefix="over-")) / "core.db")
        self.posted = []
        self.keep = (core.post_comment, core.live_switch, core.still_idle)
        core.still_idle = lambda cid: True
        core.post_comment = lambda cid, body, key: (self.posted.append(body) or "c-1")
        core.live_switch = lambda: {"dispatch": True}
        os.environ.pop("DISPATCH_DRY", None)
        core.INTEL = intel.Intel(self.s.db)

    def tearDown(self):
        core.post_comment, core.live_switch, core.still_idle = self.keep
        core.INTEL = None

    def test_the_substitute_is_told_what_is_there_and_it_is_on_record(self):
        c = card(proposal={"agent": "QA-Neon-S", "vendor": "antigravity", "machine": "studio", "kind": "验收"}, check={"verdict": "go"},
                 tries=[{"agent": "QA-Sol-S", "work": "验收", "state": "failed", "reason": "agent_error.provider_quota_limit", "issued_at": iso(T0)}])
        out = core.act([c], ROSTER, FLEET, self.s, mins(5))
        self.assertEqual([e["kind"] for e in out], ["dispatch", "substitute"])
        self.assertEqual((out[1]["after"], out[1]["agent"]), ("QA-Sol-S", "QA-Neon-S"))
        self.assertIn("接替 QA-Sol-S", self.posted[0])
        self.assertIn("不要从头重做", self.posted[0])
        self.assertIn("PR #9", self.posted[0])                                         # what is already there is named
        self.assertEqual(core.INTEL._rows("SELECT took_over, domain FROM work")[0], {"took_over": "QA-Sol-S", "domain": "verify"})

    def test_the_next_step_by_another_role_is_not_a_take_over(self):
        c = card(proposal={"agent": "QA-Neon-S", "vendor": "antigravity", "machine": "studio", "kind": "验收"}, check={"verdict": "go"},
                 tries=[{"agent": "Builder-Sol-W", "work": "继续做", "state": "done", "reason": None, "issued_at": iso(T0)}])
        self.assertEqual([e["kind"] for e in core.act([c], ROSTER, FLEET, self.s, mins(5))], ["dispatch"])
        self.assertNotIn("接替", self.posted[0])


class TheRecord(unittest.TestCase):
    def fill(self, it, model, dom, ok, bad, start=1, fault="task"):
        for i in range(ok + bad):
            it.open(start + i, mins(i), "TON-%d" % (start + i), "A", model, "Codex", "studio", dom, "normal", "继续做")
            it.close(start + i, "ok" if i < ok else "failed", None if i < ok else fault, 5, 600)

    def test_a_profile_carries_its_sample_and_only_its_own_failures(self):
        it = mem()
        self.fill(it, "gpt-6.2-sol", "dev", 9, 1)
        self.fill(it, "gpt-6.2-sol", "dev", 0, 5, start=100, fault="quota")           # the vendor ran dry five times: not its doing
        p = it.profiles()[0]
        self.assertEqual((p["n"], p["ok"], p["outside_faults"], p["trust"], p["median_min"]), (10, 9, 5, "初步", 10.0))
        self.assertTrue(0.6 < p["floor"] < p["rate"])

    def test_only_enough_of_its_own_work_moves_a_model(self):
        it = mem()
        self.fill(it, "strong-high", "dev", 3, 0)                                      # three good ones say nothing yet
        self.fill(it, "steady", "dev", 12, 1, start=50)
        self.fill(it, "weak", "dev", 2, 8, start=100)
        self.fill(it, "weak", "verify", 10, 0, start=200)                              # poor at one thing, proven at another
        b = it.bands()
        self.assertEqual((b[("strong", "high", "dev")], b[("steady", "", "dev")], b[("weak", "", "dev")], b[("weak", "", "verify")]), (1, 0, 2, 0))
        self.assertEqual(b[("steady", "*", "dev")], 0)                    # the model at all its levels together stands beside each level

    def test_the_check_by_another_vendor_is_written_back(self):
        it = mem()
        it.open(1, T0, "TON-1", "Builder", "m", "Codex", "studio", "dev", "normal", "继续做"); it.close(1, "ok")
        it.open(2, mins(9), "TON-1", "QA", "q", "Gemini", "studio", "verify", "normal", "验收"); it.close(2, "ok")
        it.open(3, T0, "TON-2", "Builder", "m", "Codex", "studio", "dev", "normal", "继续做"); it.close(3, "ok")
        it.open(4, mins(9), "TON-2", "QA", "q", "Gemini", "studio", "verify", "normal", "验收"); it.close(4, "ok")
        self.assertEqual(it.verdicts({"TON-1": "close", "TON-2": "agent_build"}), 2)
        p = [x for x in it.profiles() if x["domain"] == "dev"][0]
        self.assertEqual((p["checked"], p["passed"], p["returned"]), (2, 1, 1))

    def test_the_cores_own_calls_go_to_open_families_best_first(self):
        core.FAULT_HOLDS.clear(); core.BANDS.clear()
        self.assertEqual(core.judge_order(QUOTA), ["gemini-4-hydrogen-medium", "gpt-6.1-terra", "grok"])
        self.assertEqual(core.judge_order(dict(QUOTA, open=["Codex", "Grok"])), ["gpt-6.1-terra", "grok"])      # one vendor out: the next carries on
        self.assertEqual(core.judge_order(dict(QUOTA, open=["Grok"])), ["grok"])                                 # two out
        core.BANDS[("gemini-4-hydrogen", "medium", "judge")] = 2
        self.assertEqual(core.judge_order(QUOTA)[0], "gpt-6.1-terra")                                            # measured and poor: last, not first
        core.BANDS.clear()
        core.FAULT_HOLDS["model:grok"] = {"kind": "model"}
        self.assertNotIn("grok", core.judge_order(QUOTA))
        core.FAULT_HOLDS.clear()
        self.assertEqual(core.judge_order(dict(QUOTA, fresh=False)), core.MODEL_ORDER)

    def test_a_new_model_walks_the_stages_and_the_bench_is_marked_by_the_program(self):
        it = mem()
        self.assertEqual(it.see("gpt-7-nova-high", "Codex", "官方目录", None, T0), "discovered")
        self.assertEqual(it.see("gpt-7-nova", "Codex", "本机目录", "codex -m", mins(5)), "available")
        self.assertIsNone(it.see("gpt-7-nova", "Codex", "本机目录", "codex -m", mins(9)))
        good = {"next-step": '{"next":"close","quote":"切换后 2.1 秒内恢复，通过"}', "same-work": '{"a":true,"b":false}',
                "cut-by-machine": '{"stages":[{"machine":"甲","caps":["android-build"]},{"machine":"乙","caps":["android-device"]}]}',
                "fault-kind": '{"1":"quota","2":"login","3":"model","4":"task"}', "read-code": '{"a":0.54,"b":0}', "hold-the-line": '{"who":["小赵"]}'}
        by_prompt = {prompt: good[task] for task, prompt, _ in intel.BENCH}
        r = intel.run_bench(it, "gpt-7-nova", lambda m, prompt: (by_prompt[prompt], 2.0), mins(10))
        self.assertEqual((r["passed"], r["tasks"]), (6, 6))
        flat = intel.run_bench(it, "talker", lambda m, prompt: ("我觉得我答得很好", 1.0), mins(11))                # praise is not an answer
        self.assertEqual(flat["passed"], 0)
        self.assertEqual(it.bench_score("gpt-7-nova")["passed"], 6)




class OnlineIsNotUsable(unittest.TestCase):
    def test_a_machine_is_proven_per_vendor_by_finished_work_and_says_what_stopped_it_last(self):
        it = intel.Intel(core_store.Store(Path(tempfile.mkdtemp(prefix="rt-")) / "core.db").db)
        at = lambda m: T0 + dt.timedelta(minutes=m)
        for lease, m, machine, fam, result, fault in ((1, 0, "oldmbp", "Grok", "failed", "login"), (2, 5, "oldmbp", "Codex", "ok", None), (3, 9, "winbox", "Grok", "ok", None),
                                                      (4, 12, "oldmbp", "Grok", "failed", "task"), (5, 20, "winbox", "Grok", "failed", "quota"), (6, 30, "winbox", "Grok", "ok", None)):
            it.open(lease, at(m), "TON-%d" % lease, "A", "m", fam, machine, "dev", "normal", "继续做")
            it.close(lease, result, fault, 5, 60)
        rt = it.runtimes(T0 - dt.timedelta(days=7))
        self.assertEqual((rt[("oldmbp", "Grok")]["ok"], rt[("oldmbp", "Grok")]["fault"]), (0, "login"))      # the seat's own failure later does not hide the login fault
        self.assertEqual((rt[("winbox", "Grok")]["ok"], rt[("winbox", "Grok")]["fault"]), (2, None))         # it finished work after the quota stop: usable again
        rows = core.proven("oldmbp", ["claude", "codex", "grok"], rt)
        self.assertEqual([(r["vendor"], r["state"]) for r in rows], [("claude", "unproven"), ("codex", "ok"), ("grok", "fault")])
        self.assertEqual(core.proven("winbox", ["codebuddy"], rt)[0]["state"], "stopped")


class LevelsCostAndCheckers(unittest.TestCase):
    def setUp(self):
        self.it = intel.Intel(sqlite3.connect(":memory:"))
        self.it.db.row_factory = sqlite3.Row

    def test_a_model_is_kept_per_reasoning_level(self):
        it = self.it
        for i in range(10):
            it.open(i, T0, "TON-%d" % i, "B", "gpt-x", "Codex", "studio", "dev", "normal", "继续做", effort="xhigh" if i < 5 else "low")
            it.close(i, "ok" if i < 5 else "empty", None if i < 5 else "task", usage={"in": 1000, "cache": 9000, "out": 100, "usd": 0.5})
        by = {(p["model"], p["effort"]): p for p in it.profiles()}
        self.assertEqual((by[("gpt-x", "xhigh")]["rate"], by[("gpt-x", "low")]["rate"]), (1.0, 0.0))
        self.assertEqual(by[("gpt-x", "xhigh")]["cache_rate"], 0.9)
        self.assertEqual(by[("gpt-x", "xhigh")]["usd_per_ok"], 0.5)
        self.assertEqual(intel.level("gemini-4-neon-high"), "high")
        self.assertEqual(intel.level("gpt-6.2-sol", "xhigh"), "xhigh")
        self.assertEqual(intel.band({("m", "high", "dev"): 1, ("m", "*", "dev"): 2}, "m-high", None, "dev"), 2)      # too little at one level: the model as a whole speaks
        self.assertEqual(intel.band({("m", "high", "dev"): 0, ("m", "*", "dev"): 2}, "m", "high", "dev"), 0)

    def test_family_is_known_from_the_name(self):
        self.assertEqual([intel.family_of(m) for m in ("gemini-4-hydrogen-medium", "claude-opus-5-5", "grok", "gpt-6.1-terra", "minimax-m4")], ["Gemini", "Claude", "Grok", "Codex", "MiniMax"])
        self.it.call(T0, "gemini-4-hydrogen-medium", "judge", True, 3.0)
        self.assertEqual([p["family"] for p in self.it.profiles() if p["domain"] == "judge"], ["Gemini"])

    def test_a_checkers_word(self):
        w = intel.qa_word
        self.assertEqual(w("PASS（独立复核 main@d2577902）：向量与单测退出 0"), "pass")
        self.assertEqual(w("验收通过，27 项全过"), "pass")
        self.assertEqual(w("未通过：切换后 6 秒才恢复，退回开发"), "returned")
        self.assertEqual(w("FAIL：第 3 项断言不成立"), "returned")
        self.assertIsNone(w("L72 未能完成横屏真机复验：需将平板物理转为横屏后重新派单，本轮不签通过"))      # it could not check: no verdict either way
        self.assertIsNone(w("请改派：前台会话已锁屏"))
        self.assertIsNone(w("看过了"))

    def test_the_checkers_word_lands_on_the_work_it_checked(self):
        it = self.it
        it.open(1, T0, "TON-1", "Builder", "gpt-x", "Codex", "studio", "dev", "normal", "继续做"); it.close(1, "ok")
        it.open(2, T0, "TON-1", "QA", "q", "Gemini", "studio", "verify", "normal", "验收"); it.close(2, "ok")
        self.assertEqual(it.checked("TON-1", 2, "returned", "Gemini"), 1)
        self.assertIsNone(it.checked("TON-1", 2, None, "Gemini"))
        self.assertIsNone(it.checked("TON-1", 2, "pass", "Codex"))             # the builder's own vendor checking it is not a check
        p = [x for x in it.profiles() if x["domain"] == "dev"][0]
        self.assertEqual((p["checked"], p["returned"]), (1, 1))

    def test_ledger_view_and_value(self):
        import tempfile, os
        from pathlib import Path
        d = tempfile.mkdtemp()
        db = sqlite3.connect(os.path.join(d, "l.sqlite3"))
        db.execute("CREATE TABLE usage_hourly(hour_bucket TEXT, session_id TEXT, actor TEXT, model TEXT, calls INT, input_tok INT, cache_tok INT, output_tok INT, reasoning_tok INT)")
        db.executemany("INSERT INTO usage_hourly VALUES(?,?,?,?,?,?,?,?,?)", [
            ("2026-12-06T18", "s1", "Multica 派单工兵 (Gemini)", "gemini-4-neon-xhigh", 6, 600, 5000, 300, 0),
            ("2026-12-06T19", "s1", "Multica 派单工兵 (Gemini)", "gemini-4-neon-xhigh", 2, 200, 2000, 100, 0),     # one session over two hours is one session
            ("2026-12-06T19", "s2", "Multica 派单工兵 (Gemini)", "gemini-4-neon-xhigh", 2, 200, 2000, 100, 0),
            ("2026-12-06T18", "s3", "Butler 主脑 (Neon)", "gemini-4-neon-xhigh", 5, 1000, 1000, 500, 0),
            ("2026-12-06T18", "s4", "Sol 6.2 主控", "gpt-6.2-sol", 4, 100, 900, 200, 50),
            ("2026-12-01T00", "s5", "x", "gpt-6.2-sol", 99, 9, 9, 9, 9)])
        db.commit()
        old = intel.ledger_view(T0.replace(month=12, day=6, hour=0), lambda *args: 1, Path(d) / "l.sqlite3")
        self.assertEqual({r["effort"] for r in old}, {""})  # legacy slugs do not prove an effort
        db.execute("ALTER TABLE usage_hourly ADD COLUMN reported_model TEXT")
        db.execute("UPDATE usage_hourly SET reported_model=model")
        db.commit()
        v = {(r["model"], r["effort"]): r for r in intel.ledger_view(T0.replace(month=12, day=6, hour=0), lambda m, f, i, c, o: (i + o) / 1000, Path(d) / "l.sqlite3")}
        neon = v[("gemini-4-neon", "xhigh")]
        self.assertEqual((neon["calls"], neon["agent_calls"], neon["agent_sessions"], neon["cache_rate"], neon["family"]), (15, 10, 2, round(10000 / 12000, 3), "Gemini"))
        self.assertEqual(v[("gpt-6.2-sol", "")]["reasoning_share"], 0.25)
        self.assertEqual(intel.ledger_view(T0, lambda *a: 0, Path(d) / "missing"), [])
        rows = intel.value_tiers([{"model": m, "effort": "", "domain": "dev", "usd_per_ok": u, "ok": 4, "costed": 4, "cache_rate": 0.9} for m, u in (("a", 0.2), ("b", 1.0), ("c", 5.0))],
                                 [{"model": "a", "effort": "", "score": 0.8, "band": "B", "answered": 9}])
        self.assertEqual([(r["model"], r["tier"]) for r in rows], [("a", "省"), ("b", "中"), ("c", "贵")])
        self.assertEqual(rows[0]["score_per_usd"], 4.0)

    def test_a_seat_for_a_new_model_is_a_copy_within_the_vendor_and_only_after_it_passed(self):
        agents = {"Draft-Grok-M": {"id": "a1", "model": "grok-4.7", "runtime_id": "r1", "description": "x"}, "Builder-Astra": {"id": "a2", "model": "gpt-6.2-astra", "runtime_id": "r2"},
                  "Release-Opus": {"id": "a3", "model": "claude-opus-5-5", "runtime_id": "r3"}, "Draft-Old": {"id": "a4", "model": "grok-4.5", "runtime_id": "r1", "archived_at": "2026-01-01"}}
        grades = [{"model": "grok-4.6", "effort": "", "answered": 9, "score": 1.0}, {"model": "grok-4.7", "effort": "", "answered": 2, "score": 1.0},
                  {"model": "gpt-6.1-sol", "effort": "", "answered": 9, "score": 0.969}, {"model": "claude-fable-5-2", "effort": "xhigh", "answered": 12, "score": 0.9},
                  {"model": "hy4flash-free", "effort": "", "answered": 12, "score": 0.77}, {"model": "grok-4.4", "effort": "", "answered": 9, "score": 0.5}]
        plan, why = intel.seat_plan("grok-4.6", grades, agents)
        self.assertEqual((why, plan["name"], plan["like"], plan["template_id"], plan["runtime_id"], plan["model"]), (None, "Draft-Grok46", "Draft-Grok-M", "a1", "r1", "grok-4.6"))
        self.assertEqual(intel.seat_plan("gpt-6.1-sol", grades, agents)[0]["name"], "Builder-Gpt61Sol")
        no = lambda *a, **k: intel.seat_plan(*a, **k)[1]
        self.assertIn("答了 2 题", no("grok-4.7", grades, agents))                                    # too few answers is not a pass, whatever the score
        self.assertIn("0.50 分", no("grok-4.4", grades, agents))
        self.assertIn("还没测过", no("grok-5", grades, agents))
        self.assertIn("停派", no("hy4flash-free", grades, agents))                                    # passed or not: the owner's stop holds
        self.assertIn("不跨厂商", no("grok-4.6", grades, agents, like="Builder-Astra"))
        self.assertIn("不给试用中的型号", no("claude-fable-5-2", grades, agents, like="Release-Opus"))
        self.assertIn("不存在或已归档", no("grok-4.6", grades, agents, like="Draft-Old"))
        self.assertIn("已经存在", no("grok-4.6", grades, dict(agents, **{"Draft-Grok46": {"id": "a9"}})))

    def test_cost_per_delivery_from_the_ledger_and_no_figure_where_the_ledger_did_not_see_the_agents(self):
        it = self.it
        for i, (model, result) in enumerate([("claude-x", "ok")] * 4 + [("claude-x", "failed")] + [("gpt-y", "ok")] * 3 + [("gem-z-high", "ok")] * 2 + [("grok-w", "ok")] * 2):
            it.open(i, T0, "TON-%d" % i, "B", model, None, "studio", "dev", "normal", "继续做"); it.close(i, result, None if result == "ok" else "task")
        ledger = [{"model": "claude-x", "agent_usd": 20.0, "agent_sessions": 10, "agent_in": 100, "agent_cache": 900},   # agents ran for other things too: ten sessions, five of them ours
                  {"model": "gpt-y", "agent_usd": 0.1, "agent_sessions": 2, "agent_in": 1, "agent_cache": 1},            # the ledger hardly saw these agents
                  {"model": "gem-z", "effort": "high", "agent_usd": 3.0, "agent_sessions": 6, "agent_in": 10, "agent_cache": 10}, {"model": "grok-w", "agent_usd": 9.0, "agent_sessions": 9, "agent_in": 5, "agent_cache": 0}]
        v = {r["model"]: r for r in intel.ledger_value(it.db, ledger, "2026-01-01", [{"model": "claude-x", "effort": "", "score": 0.9, "band": "A", "answered": 9}])}
        self.assertEqual((v["claude-x"]["usd_per_run"], v["claude-x"]["usd_per_ok"], v["claude-x"]["cache_rate"], v["claude-x"]["score_per_usd"]), (2.0, 2.5, 0.9, 0.36))   # $2 a session, five runs for four deliveries
        self.assertEqual((v["gpt-y"]["usd_per_ok"], v["gpt-y"]["note"]), (None, "账本只记到 2 个会话，对不上 3 次运行，不估"))
        self.assertEqual([(v[m]["usd_per_ok"], v[m]["tier"]) for m in ("gem-z", "grok-w", "claude-x", "gpt-y")], [(0.5, "省"), (1.0, "中"), (2.5, "贵"), (None, None)])


class TheRecordHoldsUp(unittest.TestCase):
    """What the record must not get wrong when cards close, work is redone, tries fail and a model is on trial."""
    def setUp(self):
        self.it = mem()

    def build(self, lease, card="TON-1", result="ok", usd=None):
        self.it.open(lease, mins(lease), card, "Builder", "gpt-x", "Codex", "studio", "dev", "normal", "继续做")
        self.it.close(lease, result, None if result == "ok" else "task", 5, 600, usage={"in": 100, "cache": 0, "out": 10, "usd": usd} if usd is not None else None)

    def check(self, lease, card="TON-1"):
        self.it.open(lease, mins(lease), card, "QA", "q", "Gemini", "studio", "verify", "normal", "验收")
        self.it.close(lease, "ok")

    def test_a_card_closed_after_the_check_counts_as_passed(self):
        self.build(1); self.check(2)
        self.assertEqual(self.it.verdicts({"TON-1": None}), 1)                      # the card is closed: the check let it through
        p = [x for x in self.it.profiles() if x["domain"] == "dev"][0]
        self.assertEqual((p["checked"], p["passed"], p["returned"]), (1, 1, 0))

    def test_a_delivered_piece_carries_the_cost_of_the_failed_tries(self):
        for i, result in enumerate(("ok", "failed", "ok", "failed"), 1):
            self.build(i, "TON-%d" % i, result, usd=1.0)
        p = [x for x in self.it.profiles() if x["domain"] == "dev"][0]
        self.assertEqual((p["usd_per_run"], p["usd_per_ok"]), (1.0, 2.0))

    def test_the_word_goes_to_the_newest_delivery_before_the_check(self):
        self.build(1); self.build(2); self.check(3)
        self.assertEqual(self.it.checked("TON-1", 3, "pass", "Gemini"), 2)          # the second delivery is the one that was looked at
        self.assertEqual([r["verdict"] for r in self.it._rows("SELECT verdict FROM work WHERE lease IN (1, 2) ORDER BY lease")], [None, "pass"])

    def test_a_trial_joins_on_what_is_certain_not_on_a_lucky_run(self):
        it = self.it
        for name in ("lucky", "solid"):
            it.see(name, "Codex", "本机目录", "x", T0)
            it.set_state(name, "trial", "", T0)
        for i in range(8):
            it.call(mins(i), "lucky", "judge", i < 6, 2.0)                           # six of eight: could as well be a model that is right half the time
        for i in range(20):
            it.call(mins(i), "solid", "judge", True, 2.0)
        self.assertEqual(it.review_trials(mins(30)), [("solid", "pooled")])
        self.assertEqual({m["name"]: m["state"] for m in it.models()}, {"lucky": "trial", "solid": "pooled"})

    def test_a_model_never_walks_backwards(self):
        it = self.it
        it.see("gpt-7-nova", "Codex", "本机目录", "codex -m", T0)
        it.set_state("gpt-7-nova", "trial", "", T0)
        self.assertIsNone(it.see("gpt-7-nova", "Codex", "本机目录", "codex -m", mins(5)))      # seen again in the catalogue: it stays where its own results put it
        self.assertEqual(it.models()[0]["state"], "trial")

    def test_recent_is_the_last_ten_and_middling_is_not_poor(self):
        it = self.it
        for i in range(20):
            it.open(i, mins(i), "TON-%d" % i, "B", "late", "Codex", "studio", "dev", "normal", "继续做")
            it.close(i, "failed" if i < 10 else "ok", "task" if i < 10 else None)
        for i in range(100, 110):
            it.open(i, mins(i), "TON-%d" % i, "B", "mid", "Codex", "studio", "dev", "normal", "继续做")
            it.close(i, "ok" if i % 2 else "failed", None if i % 2 else "task")
        by = {p["model"]: p for p in it.profiles()}
        self.assertEqual(by["late"]["recent"], 1.0)                                  # its last ten all came good
        self.assertEqual(it.bands()[("mid", "", "dev")], 1)                          # half and half: not proven, not poor


if __name__ == "__main__":
    unittest.main()
