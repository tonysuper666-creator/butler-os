"""TON-2851: after a real re-login the channel watch clears login_expired and the gates follow; nothing short of a real
call (online status, a login command, someone saying they logged in) lifts a seat or reopens a vendor."""
import datetime as dt
import importlib.machinery
import importlib.util
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["DISPATCH_NO_DEVICES"] = "1"
import core_store  # noqa: E402
import dispatch_shadow as core  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[1] / "listener" / "ai-channel-watch"
_loader = importlib.machinery.SourceFileLoader("ai_channel_watch_recovery", str(SCRIPT))
_spec = importlib.util.spec_from_loader("ai_channel_watch_recovery", _loader)
acw = importlib.util.module_from_spec(_spec)
_loader.exec_module(acw)

T = dt.datetime(2026, 12, 8, 7, 45, 0, tzinfo=dt.timezone.utc)


def at(minutes):
    return T + dt.timedelta(minutes=minutes)


def facts(board):
    """Quota readings of an ordinary day; only the channel board decides whether Claude/Codex may be handed work."""
    w = {"blocked": False, "source": "test", "reset": "2026-12-14T00:00:00Z"}
    return {
        "snapshot_stale": False, "sources": {"snapshot": "test"},
        "grok": {"used": 6.0, "time_pct": 4.8, "hours_left": 160.0, "gate": 95, "projected": 60.0, "level": "ok",
                 "reset": "2026-12-14T00:00:00Z", "blocked": acw._blocked(board, "grok")},
        "codex": {"used": 40.0, "hours_left": 136, "gate": 100, "reset": "2026-12-14T00:00:00Z", "blocked": acw._blocked(board, "codex")},
        "codebuddy": {"used": 11.0, "time_pct": 12.2, "hours_left": 630, "gate": 95, "projected": 89.7, "level": "ok",
                      "reset": "2026-12-09T16:00:00Z", "blocked": acw._blocked(board, "codebuddy")},
        "claude": {"used": 52.0, "hours_left": 83, "gate": 95, "reset": "2026-12-11T19:00:00Z", "blocked": acw._blocked(board, "claude")},
        "gemini_w": {"used": 3.8, "hours_left": 110, **w}, "gemini_5h": {"used": 0.1, "hours_left": 2.5, **w},
        "claude_g_w": {"used": 4.0, "hours_left": 110, **w}, "claude_g_5h": {"used": 0.0, "hours_left": 4.9, **w},
        "argon_w": {"used": 10.0, "hours_left": 110, **w},
    }


def row(plan, name):
    return next(a for a in plan["agents"] if a["id"] == name)


class GlobalGateFollowsRealRecovery(unittest.TestCase):
    def test_login_expired_closes_the_vendor_and_ok_reopens_it_on_the_next_plan(self):
        board = {"claude": {"status": "login_expired", "since": "2026-12-08T04:45:24Z"}}
        shut = row(acw.build_plan(facts(board), T), "Claude")
        self.assertFalse(shut["assign_now"])
        self.assertEqual(shut["action"], "stop")
        board["claude"] = {"status": "ok", "since": "2026-12-08T07:45:18Z", "detail": "体检通过（4.1s）"}
        back = row(acw.build_plan(facts(board), T), "Claude")
        self.assertTrue(back["assign_now"])
        self.assertNotEqual(back["action"], "stop")

    def test_recovery_of_one_vendor_does_not_open_another(self):
        board = {"claude": {"status": "ok"}, "codex": {"status": "login_expired"}}
        plan = acw.build_plan(facts(board), T)
        self.assertTrue(row(plan, "Claude")["assign_now"])
        self.assertFalse(row(plan, "Codex")["assign_now"])

    def test_codebuddy_stays_off_whatever_else_recovers(self):
        self.assertTrue(acw.codebuddy_held(T))
        # no probe or login command is ever aimed at it while the owner's hold stands
        board = {"codebuddy": {"status": "login_expired"}}
        asked = []
        got = acw.auth_back(board, T, check=lambda k: asked.append(k) or True)
        self.assertEqual((got, asked), (set(), []))


class FasterRealProbe(unittest.TestCase):
    def test_a_login_command_saying_logged_in_brings_the_probe_forward_but_only_after_ten_minutes(self):
        board = {"claude": {"status": "login_expired"}}
        last = lambda minutes: {"last_probe": acw.iso(T - dt.timedelta(minutes=minutes))}
        why = acw.need_probe(board, T, last(12), set(), {"claude"})
        self.assertIn("claude", why)
        self.assertIn("真实体检", why)                               # the way out is still a real call, not the login command
        self.assertIsNone(acw.need_probe({"claude": {"status": "ok"}}, T, last(12), set(), set()))
        self.assertIsNone(acw.need_probe({"claude": {"status": "login_expired", "retry_after": acw.iso(at(60))}}, T, last(12), set(), set()))
        self.assertIsNone(acw.need_probe(board, T, last(4), set(), {"claude"}))   # probes are not hammered

    def test_without_a_hint_the_old_cadence_stands(self):
        board = {"claude": {"status": "login_expired"}}
        self.assertEqual(acw.need_probe(board, T, {"last_probe": acw.iso(T - dt.timedelta(minutes=31))}, set(), set()), "claude 复查")
        self.assertIsNone(acw.need_probe(board, T, {"last_probe": acw.iso(T - dt.timedelta(minutes=20))}, set(), set()))

    def test_auth_back_only_looks_at_channels_marked_login_expired(self):
        board = {"claude": {"status": "login_expired"}, "codex": {"status": "ok"}, "grok": {"status": "login_expired"}}
        asked = []
        got = acw.auth_back(board, T, check=lambda k: asked.append(k) or k == "claude")
        self.assertEqual(got, {"claude"})
        self.assertNotIn("codex", asked)                              # a healthy channel is not poked
        self.assertNotIn("grok", asked)                               # no cheap login command known: only the timed real probe


class SeatHoldLiftsOnlyOnProof(unittest.TestCase):
    def setUp(self):
        self.s = core_store.Store(Path(tempfile.mkdtemp(prefix="recover-")) / "core.db")
        core.FAULT_HOLDS.clear()
        self.addCleanup(core.FAULT_HOLDS.clear)
        self.addCleanup(self.s.db.close)

    def hold(self, key="runtime:studio/claude", minutes=0):
        self.s.put("fault:" + key, {"kind": "login", "until": core.stamp(at(60 + minutes)), "at": core.stamp(at(minutes)), "why": "401"})

    def ok(self, since, detail="体检通过（4.1s）", status="ok"):
        return {"claude": {"status": status, "since": since, "detail": detail}}

    def test_a_real_probe_after_the_failure_lifts_that_seat_and_audits_it(self):
        self.hold()
        out = core.lift_verified_logins(self.s, self.ok(core.stamp(at(5))), at(10))
        self.assertEqual(out, ["runtime:studio/claude"])
        self.assertEqual(core.faults_now(self.s, at(10)), {})
        self.assertEqual(self.s.actions(at(0))[-1]["kind"], "fault_lifted")

    def test_online_status_or_a_stale_ok_does_not_lift(self):
        self.hold()
        # the channel was already ok before this seat's login failed: nothing new has been proven
        self.assertEqual(core.lift_verified_logins(self.s, self.ok(core.stamp(at(-30))), at(10)), [])
        # runtime online / keychain-denied probe is "ok" without a real call
        self.assertEqual(core.lift_verified_logins(self.s, self.ok(core.stamp(at(5)), detail="钥匙串不让这次体检读登录，不把它当成掉线"), at(10)), [])
        # still login_expired on the board
        self.assertEqual(core.lift_verified_logins(self.s, self.ok(core.stamp(at(5)), status="login_expired"), at(10)), [])
        # board unreadable
        self.assertEqual(core.lift_verified_logins(self.s, {}, at(10)), [])
        self.assertIn("studio/claude", " ".join(core.faults_now(self.s, at(10))))

    def test_another_machines_login_is_not_proven_by_studios_probe(self):
        self.hold("runtime:winbox/claude")
        self.assertEqual(core.lift_verified_logins(self.s, self.ok(core.stamp(at(5))), at(10)), [])
        self.assertIn("runtime:winbox/claude", core.faults_now(self.s, at(10)))

    def test_quota_and_model_holds_are_never_touched_by_a_login_recovery(self):
        self.s.put("fault:vendor:Claude", {"kind": "quota", "until": core.stamp(at(60)), "at": core.stamp(at(0)), "why": "limit"})
        self.s.put("fault:model:claude-opus", {"kind": "model", "until": core.stamp(at(60)), "at": core.stamp(at(0)), "why": "529"})
        self.assertEqual(core.lift_verified_logins(self.s, self.ok(core.stamp(at(5))), at(10)), [])
        self.assertEqual(sorted(core.faults_now(self.s, at(10))), ["model:claude-opus", "vendor:Claude"])

    def test_a_lifted_seat_is_handed_work_again_while_an_unproven_one_is_not(self):
        self.hold()
        self.hold("runtime:winbox/claude")
        core.lift_verified_logins(self.s, self.ok(core.stamp(at(5))), at(10))
        core.FAULT_HOLDS.update(core.faults_now(self.s, at(10)))
        self.assertNotIn("runtime:studio/claude", core.FAULT_HOLDS)
        self.assertIn("runtime:winbox/claude", core.FAULT_HOLDS)

    def test_the_status_board_reader_parses_channels_and_ignores_the_rest(self):
        md = {"channel.claude": json.dumps({"status": "ok", "since": "x"}), "channel.allocation": "{}", "channel.bad": "{not json", "core.alive": "1"}
        keep = core.mq
        core.mq = lambda *a, **k: md
        try:
            self.assertEqual(core.channel_states(), {"claude": {"status": "ok", "since": "x"}})
        finally:
            core.mq = keep


class CheckerResultToGateAndSeat(unittest.TestCase):
    """checker JSON -> watcher.main -> status board -> allocation gate -> seat hold, nothing mocked in between but the
    CLIs and the board storage."""
    LOGIN_LOST = {"status": "login_expired", "since": "2026-12-08T04:45:24Z", "retry_after": None, "detail": "OAuth session expired"}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="acw-main-"))
        self.keep = {k: getattr(acw, k) for k in ("board_get", "board_set", "run_allocation", "failover", "panel", "notify", "now",
                                                  "collect_facts", "record_quota_readings", "observed_rates", "STATE_DIR", "STATE", "LOG")}
        self.board = {"claude": dict(self.LOGIN_LOST)}
        acw.STATE_DIR, acw.STATE, acw.LOG = str(self.tmp), str(self.tmp / "state.json"), str(self.tmp / "watch.log")
        acw.now = lambda: T
        acw.board_get = lambda: json.loads(json.dumps(self.board))

        def put(name, value):
            self.board[name] = json.loads(json.dumps(value))
            return type("P", (), {"returncode": 0, "stderr": ""})()
        acw.board_set = put
        acw.failover = lambda *a, **k: None
        acw.panel = lambda *a, **k: "skipped"
        acw.notify = lambda *a, **k: None
        acw.collect_facts = lambda board, t, *a, **k: facts(board)
        acw.record_quota_readings = lambda *a, **k: None
        acw.observed_rates = lambda *a, **k: {}
        acw.run_allocation = lambda t, g, c, m=None: acw.publish_allocation(acw.board_get(), t)
        self.s = core_store.Store(self.tmp / "core.db")
        self.addCleanup(self.s.db.close)
        core.FAULT_HOLDS.clear()
        self.addCleanup(core.FAULT_HOLDS.clear)
        self.s.put("fault:runtime:studio/claude", {"kind": "login", "until": core.stamp(at(60)), "at": core.stamp(at(-2)), "why": "401"})

    def tearDown(self):
        for k, v in self.keep.items():
            setattr(acw, k, v)
        os.environ.pop("ACW_FIXTURE", None)

    def run_main(self, claude):
        fx = self.tmp / "checker.json"
        fx.write_text(json.dumps({"ok": True, "channels": [{"channel": "claude", "runtime": "online", "relogin": None, **claude}]}), encoding="utf-8")
        os.environ["ACW_FIXTURE"] = str(fx)
        with contextlib.redirect_stdout(io.StringIO()):
            acw.main()

    def claude_may_be_assigned(self):
        alloc = self.board.get("allocation") or {}
        return any(a["id"] == "Claude" and a.get("assign_now") for a in alloc.get("agents", []))

    def test_keychain_refusal_with_ok_status_clears_nothing(self):
        self.run_main({"status": "ok", "call_seconds": 12.0, "detail": "钥匙串不让这次体检读登录，不把它当成掉线"})
        self.assertEqual(self.board["claude"], self.LOGIN_LOST)                      # login_expired kept, detail not rewritten
        self.assertFalse(self.claude_may_be_assigned())                              # the global gate stays shut
        self.assertEqual(core.lift_verified_logins(self.s, self.board_channels(), at(10)), [])
        self.assertIn("runtime:studio/claude", core.faults_now(self.s, at(10)))      # and the Studio seat stays held

    def test_an_unverified_ok_leaves_other_unhealthy_states_alone_too(self):
        self.board["claude"] = {"status": "quota_exhausted", "since": "x", "retry_after": "2026-12-09T00:00:00Z", "detail": "429"}
        before = dict(self.board["claude"])
        self.run_main({"status": "ok", "call_seconds": 3.0, "verified": False, "detail": ""})
        self.assertEqual(self.board["claude"], before)

    def test_the_panel_does_not_announce_recovery_for_an_unproven_ok(self):
        said = []
        acw.panel = lambda title, body, status: said.append(status) or "x"
        self.run_main({"status": "ok", "call_seconds": 1.0, "detail": "keychain denied"})
        self.assertNotIn("done", said)

    def test_a_real_successful_call_clears_the_gate_and_lifts_the_studio_seat(self):
        self.run_main({"status": "ok", "call_seconds": 4.1})
        self.assertEqual(self.board["claude"]["status"], "ok")
        self.assertIn(core.PROBE_PROOF, self.board["claude"]["detail"])
        self.assertEqual(self.board["claude"]["since"], acw.iso(T))
        self.assertTrue(self.claude_may_be_assigned())                               # the allocation reopened Claude in the same run
        self.assertEqual(core.lift_verified_logins(self.s, self.board_channels(), at(1)), ["runtime:studio/claude"])
        self.assertEqual(core.faults_now(self.s, at(1)), {})

    def test_a_call_that_failed_with_a_login_error_stays_expired(self):
        self.run_main({"status": "login_expired", "call_seconds": 2.0, "detail": "OAuth session expired", "relogin": "claude auth login"})
        self.assertEqual(self.board["claude"]["status"], "login_expired")
        self.assertFalse(self.claude_may_be_assigned())
        self.assertEqual(core.lift_verified_logins(self.s, self.board_channels(), at(10)), [])

    def board_channels(self):
        return {k: v for k, v in self.board.items() if k != "allocation"}


if __name__ == "__main__":
    unittest.main()
