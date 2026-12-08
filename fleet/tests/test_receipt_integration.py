"""Production caller + exact Multica provenance, not a second scheduler."""
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import beads
import core_store
import dispatch_shadow as core

T = dt.datetime(2026, 12, 8, 8, 0, tzinfo=dt.timezone.utc)
CID = "TON-1"
WHO = "Builder-Sol"
ROSTER = {"by_id": {"agent-id": WHO}, "agents": {WHO: {"vendor": "codex"}}}
TEXT = "PR #42，commit abc1234\nPRE-PR-CHECK: PASS\nRUN_OUTCOME: PARTIAL"


class ReceiptIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = core_store.Store(Path(self.tmp.name) / "core.db")
        self.addCleanup(self.s.db.close)
        self.lid = self.s.issue(CID, WHO, "studio", "engineering", "fp", T)
        self.s.mark(self.lid, "failed", T, comment_id="trigger", run_id="run", reason="timeout")
        self.prev = self.s.leases_of(CID)[0]
        self.comment = {"id": "reply", "source_task_id": "run", "parent_id": "trigger",
                        "author_id": "agent-id", "author_type": "agent",
                        "created_at": "2026-12-08T08:01:00Z", "content": TEXT}
        self.run = {"id": "run", "agent": WHO, "trigger": "trigger", "status": "failed"}
        self.card = {"id": CID, "runs": [self.run],
                     "receipt_rows": beads.receipt_rows([self.comment], ROSTER["by_id"])}

    def test_keeps_same_core_lease_across_restart_and_does_not_close_card(self):
        other = core_store.Store(Path(self.tmp.name) / "core.db")
        self.addCleanup(other.db.close)
        prev = other.leases_of(CID)[0]
        hint = beads.receipt_handoff(self.card, prev)
        self.assertIn("PR #42", hint)
        self.assertIn("abc1234", hint)
        self.assertIn("不能把该回执当作 CI", hint)
        self.assertEqual(other.leases_of(CID), [prev])
        next_id = other.issue(CID, "Builder-Neon", "winbox", "engineering", "fp", T)
        self.assertIsNotNone(next_id)
        self.assertIsNone(other.issue(CID, "Builder-Other", "studio", "engineering", "fp", T))

    def test_unbound_or_stale_claims_are_not_handoff_evidence(self):
        for key, value in (("author_type", "member"), ("author_id", "someone-else"),
                           ("source_task_id", "fake"), ("parent_id", "different"),
                           ("created_at", "2026-12-08T07:59:00Z")):
            with self.subTest(key=key):
                rows = beads.receipt_rows([dict(self.comment, **{key:value})], ROSTER["by_id"])
                self.assertEqual(beads.receipt_handoff(dict(self.card, receipt_rows=rows), self.prev), "")
        self.assertEqual(beads.receipt_handoff(dict(self.card, id="TON-2"), self.prev), "")
        self.assertEqual(beads.receipt_handoff(dict(self.card, runs=[]), self.prev), "")
        self.assertEqual(beads.receipt_handoff(dict(self.card, runs=[dict(self.run, agent="other")]), self.prev), "")

    def test_latest_receipt_does_not_mix_fields_across_replies(self):
        second = dict(self.comment, id="later", created_at="2026-12-08T08:02:00Z",
                      content="RUN_OUTCOME: FAILED")
        c = dict(self.card, receipt_rows=beads.receipt_rows([self.comment, second], ROSTER["by_id"]))
        hint = beads.receipt_handoff(c, self.prev)
        self.assertIn("FAILED", hint)
        self.assertNotIn("abc1234", hint)
        self.assertNotIn("PR #42", hint)

    def test_checkpoint_survives_later_failed_terminal_receipt(self):
        CP = "cafe1234"
        a = dict(self.comment, content=f"CHECKPOINT_HEAD: {CP}")
        b = dict(self.comment, id="end", created_at="2026-12-08T08:02:00Z",
                 content="RUN_OUTCOME: FAILED")
        c = dict(self.card, receipt_rows=beads.receipt_rows([a, b], ROSTER["by_id"]))
        hint = beads.receipt_handoff(c, self.prev)
        self.assertIn(CP, hint)
        self.assertIn("FAILED", hint)
        self.assertNotIn("PASS", hint)
        self.assertEqual(beads.receipt_rows([dict(a, content="CHECKPOINT_HEAD: invalid")], ROSTER["by_id"]), [])
        self.assertEqual(beads.receipt_handoff(c, dict(self.prev, id=None)), "")

    def test_gather_cards_collects_provenance_before_clipping_and_reuses_cache(self):
        row = {"id": "uuid", "identifier": CID, "title": "fixture",
               "last_activity_at": "2026-12-08T08:02:00Z", "status": "todo", "description": ""}
        raw = {"id": "run", "agent_id": "agent-id", "trigger_comment_id": "trigger",
               "status": "failed", "created_at": "2026-12-08T08:00:00Z"}
        calls = []
        def mq(*args):
            calls.append(args[:3])
            if args[:2] == ("issue", "list"):
                return {"issues": [row] if args[args.index("--status")+1] == "todo" else []}
            if args[:3] == ("issue", "comment", "list"):
                # Long comment plus subsequent chatter: neither clip nor last-3 can retain it.
                return {"comments": [dict(self.comment, content="x"*5000+"\n"+TEXT)] +
                        [dict(id=str(i), author_type="member", created_at=f"2026-12-08T08:01:1{i}Z", content="ok") for i in range(4)]}
            return [raw]
        with mock.patch.object(core, "mq", side_effect=mq), mock.patch.object(core, "project_id", return_value="project"):
            card = core.gather_cards(ROSTER, {})[0]
            self.assertIn("PR #42", beads.receipt_handoff(card, self.prev))
            self.assertNotIn("PR #42", str(card["comments"]))
            calls.clear()
            cached = core.gather_cards(ROSTER, {"cards": {CID: card}})[0]
            self.assertEqual(cached["receipt_rows"], card["receipt_rows"])
            self.assertNotIn(("issue","comment","list"), calls)
            self.assertIn(("issue","runs",CID), calls)  # fresh run authority never replaced by cached receipts


if __name__ == "__main__":
    unittest.main()
