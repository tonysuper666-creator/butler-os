"""The channel watcher (listener/ai-channel-watch) puts a seat's quota error on the right board channel."""
import datetime as dt
import importlib.machinery
import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "listener" / "ai-channel-watch"
_loader = importlib.machinery.SourceFileLoader("ai_channel_watch", str(SCRIPT))
_spec = importlib.util.spec_from_loader("ai_channel_watch", _loader)
acw = importlib.util.module_from_spec(_spec)
_loader.exec_module(acw)


class PoolKey(unittest.TestCase):
    def test_a_minimax_seat_on_a_claude_runtime_reports_to_minimax_not_claude(self):
        # 12-07: Carbon's M4 seats run Claude Code with MiniMax settings; their weekly limit used to stop every Claude seat
        self.assertEqual(acw.pool_key({"name": "Builder-M4-S", "model": "MiniMax-M4"}, "claude"), "minimax")
        self.assertEqual(acw.pool_key({"name": "Builder-MC-S", "model": "minimax/MiniMax-M4"}, "mcode"), "minimax")
        self.assertEqual(acw.pool_key({"name": "Builder-MC-S", "model": ""}, "mcode"), "minimax")

    def test_a_codebuddy_seat_on_a_minimax_model_stays_codebuddy(self):
        # Reviewer-Kimi runs minimax-m4 inside CodeBuddy: its errors are CodeBuddy's quota, never MiniMax's weekly pool
        self.assertEqual(acw.pool_key({"name": "Reviewer-Kimi", "model": "minimax-m4"}, "codebuddy"), "codebuddy")

    def test_other_seats_keep_their_runtime_channel(self):
        self.assertEqual(acw.pool_key({"name": "Builder-Sonnet-W", "model": "claude-sonnet-5-5"}, "claude"), "claude")
        self.assertEqual(acw.pool_key({"name": "Builder-Sol-W", "model": "gpt-6.2-sol"}, "codex"), "codex")
        self.assertEqual(acw.RETRY_HOURS["minimax"], 24)



class MiniMaxGate(unittest.TestCase):
    """channel.minimax follows the live weekly read, whoever wrote the lock."""
    T = dt.datetime(2026, 12, 7, 18, 0, tzinfo=dt.timezone.utc)

    def setUp(self):
        self.keep = (acw.minimax_read_live, acw.board_set)
        self.writes = {}
        acw.board_set = lambda key, val: self.writes.__setitem__(key, val)

    def tearDown(self):
        acw.minimax_read_live, acw.board_set = self.keep

    def live(self, used):
        acw.minimax_read_live = lambda t: {"used_pct": used, "period_end": "2026-12-14T16:28:53Z", "hours_left": 142.5, "as_of": "2026-12-07T18:00:00Z"}

    def test_a_fast_scan_lock_lifts_once_the_live_read_shows_room(self):
        self.live(4.0)
        board = {"minimax": {"status": "quota_exhausted", "retry_after": "2026-12-08T18:00:00Z", "detail": "快查：Builder-M4-S 的任务报额度用完（429）"}}
        acw.minimax_usage_check(board, self.T)
        self.assertEqual(self.writes["minimax"]["status"], "ok")
        self.assertIn("没有用满", self.writes["minimax"]["detail"])

    def test_a_real_exhaustion_is_rewritten_with_the_mark_and_lifts_at_the_new_week(self):
        self.live(100.0)
        board = {"minimax": {"status": "quota_exhausted", "detail": "快查：Builder-M4-S 的任务报额度用完"}}
        acw.minimax_usage_check(board, self.T)
        self.assertEqual((self.writes["minimax"]["status"], self.writes["minimax"]["retry_after"]), ("quota_exhausted", "2026-12-14T16:28:53Z"))
        self.assertIn("MiniMax 周额度到闸", self.writes["minimax"]["detail"])
        self.writes.clear()
        acw.minimax_usage_check({"minimax": {"status": "quota_exhausted", "detail": "MiniMax 周额度到闸：已用 100%"}}, self.T)
        self.assertNotIn("minimax", self.writes)                    # already marked: nothing to rewrite
        self.live(0.0)
        acw.minimax_usage_check({"minimax": {"status": "quota_exhausted", "detail": "MiniMax 周额度到闸：已用 100%"}}, self.T)
        self.assertEqual(self.writes["minimax"]["status"], "ok")
        self.assertIn("新一周", self.writes["minimax"]["detail"])

    def test_an_open_channel_with_room_is_left_alone(self):
        self.live(4.0)
        acw.minimax_usage_check({"minimax": {"status": "ok"}}, self.T)
        self.assertNotIn("minimax", self.writes)


if __name__ == "__main__":
    unittest.main()
