"""Replaying actual digest entry point with a temporary ledger and no model/network calls."""
import copy
import json
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch
import shared_chats_digest as d


def iso(delta=0):
    return (datetime.now(timezone.utc) + timedelta(hours=delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


def summary(slug="studio-test", **overrides):
    return dict({"slug": slug, "host": "studio", "family": "test", "title": "fixture",
                 "project": "butler-fleet", "tier": "mainline", "topic": "运行效率",
                 "status": "进行中", "updated_at": iso(), "summarized_at": iso(),
                 "schema": d.SCHEMA, "model": "fixture", "in_progress": ["验证已知问题"],
                 "recent_done": [], "open_questions": [], "boss_decisions": [],
                 "preferences": [], "chore_reminder": ""}, **overrides)


class MasterCache(unittest.TestCase):
    def setUp(self):
        self.ledger = {"seq": 1, "entries": [{"id": "D1", "kind": "decision", "lasting": True,
                       "status": "active", "text": "永远保存有效决策", "quote": "永远保存有效决策",
                       "project": "butler-fleet", "slug": "studio-test", "ts": iso(-1000)}],
                       "cursors": {}}
        self.alerts = {"alerts": []}

    def key(self, rows, **kw):
        return d.master_context_hash(rows, kw.get("chores", []), kw.get("coverage", {}),
                                     kw.get("ledger", self.ledger), kw.get("alerts", self.alerts),
                                     kw.get("archived", []))

    def test_timestamp_churn_is_not_a_semantic_change(self):
        s = summary()
        orig = self.key([s])
        for i in range(100):
            newer = dict(s, summarized_at=str(i), updated_at=iso(-0.5))
            self.assertEqual(self.key([newer]), orig)
        for changed in (dict(s, status="等待老板"), dict(s, in_progress=["已交付"]),
                        dict(s, preferences=["新偏好"]), dict(s, updated_at=iso(-3))):
            self.assertNotEqual(self.key([changed]), orig)

    def test_owner_decision_overturn_and_facts_change_invalidate_even_without_seq_change(self):
        s = summary()
        orig = self.key([s])
        led = copy.deepcopy(self.ledger)
        led["entries"][0]["status"] = "superseded"
        self.assertNotEqual(self.key([s], ledger=led), orig)
        self.assertNotEqual(self.key([s], coverage={"hosts": {"studio": {"ok": True}}}), orig)
        self.assertNotEqual(d._content_hash([orig, {"TON-1": "todo"}]),
                            d._content_hash([orig, {"TON-1": "done"}]))
        self.assertNotEqual(self.key([], archived=[s]), orig)

    def test_cache_does_not_replay_mutations_or_store_non_render_fields(self):
        obj = {"headlines": ["fixture"], "superseded_decisions": [{"id": "D1", "by": "D2"}],
               "alerts": [{"id": "new"}], "_facts": {"TON-1": "done"},
               "projects": {"butler-fleet": {"status": "ok", "arbitrary": "ignored"},
                            "not-a-project": {"status": "ignored"}}}
        payload = d._render_cache_payload(obj)
        self.assertEqual(payload, {"headlines": ["fixture"], "projects": {"butler-fleet": {"status": "ok"}}})
        state = {"master_hash": "a", "master_render_cache": {"fingerprint": "a", "payload": payload, "model": "fixture"}}
        self.assertEqual(d.cached_master(state, "a"), (payload, "fixture"))
        self.assertIsNone(d.cached_master(state, "a", force=True))
        self.assertIsNone(d.cached_master(state, "b"))

    def test_pending_reminders_survive_decay_and_deduplication(self):
        chores = [summary(f"host-{i}", tier="chore", project="chore", updated_at=iso(-120),
                          chore_reminder="需要继续处理同一问题", host=f"host-{i}")
                  for i in range(70)]
        out = d.build_chores_md(chores, [], iso())
        self.assertIn("host-0", out)
        self.assertIn("host-69", out)
        self.assertEqual(out.count("需要继续处理同一问题"), 140)

    def test_real_main_skips_master_on_metadata_only_updates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            st = root / "state"
            out = root / "out"
            chats = root / "chats"
            chats.mkdir()
            st.mkdir()
            file = chats / "studio-test.json"
            facts = {"TON-1": "todo"}
            rows = summary()
            def write_chat(text):
                file.write_text(json.dumps({"slug": "studio-test", "updated_at": iso(),
                                            "messages": [{"role": "assistant", "text": text}]}))
            def classify(chat, known=None, cursor=""):
                return dict(rows), "fixture"
            def synth(*args):
                return {"headlines": ["fixture"], "projects": {}, "preferences": [], "alerts": [],
                        "_facts": dict(facts), "superseded_decisions": []}, "fixture"
            paths = {"SHARED_DIR": root, "CHATS_DIR": chats, "STATE_DIR": st, "DIGEST_OUT_DIR": out,
                     "SUMMARIES_OUT_DIR": out/"summaries", "MEMORY_OUT_DIR": out/"memory",
                     "PROJECTS_OUT_DIR": out/"memory"/"projects", "STATE_FILE": st/"state.json",
                     "HEALTH_FILE": st/"health.json", "LOCK_FILE": st/"digest.lock", "SYNC_BIN": root/"absent",
                     "ALERTS_FILE": st/"alerts.json", "LEDGER_FILE": st/"ledger.json"}
            (st/"ledger.json").write_text(json.dumps(self.ledger))
            with patch.multiple(d, **paths), patch.object(d.sys, "argv", ["digest"]), \
                    patch.object(d, "gather_facts", side_effect=lambda *a: dict(facts)), \
                    patch.object(d, "summarize_and_classify_chat", side_effect=classify), \
                    patch.object(d, "synthesize_structured_memory", side_effect=synth) as master:
                write_chat("first")
                self.assertEqual(d.main(), 0)
                self.assertEqual(master.call_count, 1)
                rows.update(summarized_at=iso(-0.1), updated_at=iso(-0.1))
                write_chat("only a timestamp changed")
                self.assertEqual(d.main(), 0)
                self.assertEqual(master.call_count, 1)
                self.assertIn(rows["updated_at"][:16], (out/"DIGEST.md").read_text())
                rows["in_progress"] = ["实际状态变化"]
                write_chat("progress")
                self.assertEqual(d.main(), 0)
                self.assertEqual(master.call_count, 2)
                facts["TON-1"] = "done"
                write_chat("new fact")
                self.assertEqual(d.main(), 0)
                self.assertEqual(master.call_count, 3)
                saved = json.loads((st/"ledger.json").read_text())
                self.assertEqual(saved["entries"][0]["status"], "active")
                self.assertIn("D1", (out/"memory"/"DECISIONS.md").read_text())


if __name__ == "__main__":
    unittest.main()
