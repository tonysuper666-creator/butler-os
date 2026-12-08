"""Signal transport compatibility: idle subscribers do not alter active cancellation."""
import threading
import unittest
from unittest.mock import patch
import relay_common as rc


class IdleSignals(unittest.TestCase):
    def test_cursor_and_wake_are_reused_then_reconnects_after_failure(self):
        calls = []
        replies = iter([
            {"ok": True, "cursor": "boot:0", "wakes": {}},
            {"ok": True, "cursor": "boot:1", "wakes": {"sol-62": 123}},
            OSError("temporary connection loss"),
            {"ok": True, "cursor": "newboot:0", "wakes": {"sol-62": 456}},
        ])

        def fetch(cursor, wait):
            calls.append((cursor, wait))
            data = next(replies)
            if isinstance(data, Exception):
                raise data
            return data

        sub = rc._IdleSignalSubscriber(fetch)
        self.assertEqual(sub._poll(), 0)
        self.assertEqual(sub._poll(), 0)
        self.assertEqual(sub.snapshot[1], {"sol-62": 123})
        self.assertGreater(sub._poll(), 0)
        self.assertEqual(sub.cursor, "")
        self.assertEqual(sub._poll(), 0)
        self.assertEqual(sub.snapshot[1], {"sol-62": 456})
        self.assertEqual(calls, [("", 0), ("boot:0", 25000), ("boot:1", 25000), ("", 0)])

    def test_legacy_server_uses_immediate_paced_requests(self):
        calls = []
        sub = rc._IdleSignalSubscriber(lambda cursor, wait:
            calls.append((cursor, wait)) or {"ok": True, "wakes": {"carbon": 1}})
        for _ in range(2):
            self.assertGreater(sub._poll(), 0)
        self.assertEqual(calls, [("", 0), ("", 0)])
        self.assertEqual(sub.snapshot[1], {"carbon": 1})

    def test_concurrent_channels_share_one_subscriber(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []
        def fetch(cursor, wait):
            calls.append((cursor, wait))
            entered.set()
            release.wait(2)
            return {"ok": True, "cursor": "boot:0"}
        sub = rc._IdleSignalSubscriber(fetch)
        try:
            sub.read()
            self.assertTrue(entered.wait(2))
            worker = sub.thread
            for _ in range(10):
                sub.read()
            self.assertIs(sub.thread, worker)
            self.assertEqual(len(calls), 1)
        finally:
            sub.stop.set()
            release.set()
            sub.thread.join(2)

    def test_active_stop_and_steer_use_immediate_transport(self):
        with patch.object(rc, "_request_signal_snapshot", return_value={
            "ok": True, "aborts": {"sol-62": 100}, "steers": {"carbon": 101}
        }) as request:
            self.assertEqual(rc.check_turn_signal("sol-62", 100), "abort")
            self.assertEqual(rc.check_turn_signal("carbon", 100), "steer")
            self.assertEqual(rc.check_turn_signal("sol-62", 101), "")
        self.assertEqual([c.args for c in request.call_args_list], [(), (), ()])


if __name__ == "__main__":
    unittest.main()
