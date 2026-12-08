#!/usr/bin/env python3
"""Unit tests for fleet/beads.py (crash-recovery Beads & exponential time-decay memory)."""
from __future__ import annotations

import datetime as dt
import pathlib
import sys
import unittest

FLEET_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(FLEET_DIR) not in sys.path:
    sys.path.insert(0, str(FLEET_DIR))

import beads  # noqa: E402

T0 = dt.datetime(2026, 12, 8, 8, 0, tzinfo=dt.timezone.utc)


class BeadCheckpointAndDecayTest(unittest.TestCase):
    def test_optimistic_lease_conflict_and_crash_recovery_takeover(self):
        store = beads.BeadStore(":memory:")
        self.addCleanup(store.close)

        c1 = store.claim(
            "TON-3001", "Builder-Sol-M", ttl_sec=600, branch="ton-3001/fix", head_sha="aaa1111",
            lease_id="L901", run_id="run_abc_1", now=T0,
        )
        self.assertTrue(c1["ok"])
        self.assertFalse(c1["resumed"])
        self.assertEqual(c1["bead"]["lease_id"], "L901")

        rec = beads.parse_structured_receipt_shadow("交付 PR #25，head `fc5b42d`\nPRE-PR-CHECK: PASS\nRUN_OUTCOME: OK")
        self.assertEqual(rec, {"shadow_only": True, "run_outcome": "OK", "pre_pr_check": "PASS", "pr": 25, "head_sha": "fc5b42d"})
        self.assertIsNone(beads.parse_structured_receipt_shadow("普通讨论评论，不含结构化回执标记"))

        store.checkpoint(
            "TON-3001",
            "Builder-Sol-M",
            step_done="已完成解析器重构与 12 项单测",
            next_step="运行 tools/pre_pr_check.py 并提交 PR",
            head_sha="bbb2222",
            artifacts=["fleet/parser.py", "fleet/tests/test_parser.py"],
            ttl_sec=600,
            now=T0 + dt.timedelta(minutes=2),
        )

        # Competing agent during active lease is refused
        conflict = store.claim("TON-3001", "Builder-Neon-S", now=T0 + dt.timedelta(minutes=5))
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["conflict_agent"], "Builder-Sol-M")
        with self.assertRaises(PermissionError):
            store.checkpoint(
                "TON-3001",
                "Builder-Neon-S",
                step_done="越权覆盖",
                next_step="无",
                now=T0 + dt.timedelta(minutes=5),
            )

        # Once the first agent crashes and lease expires (>10m), rescuing agent seamlessly inherits the bead!
        rescue = store.claim("TON-3001", "Builder-Neon-S", now=T0 + dt.timedelta(minutes=15))
        self.assertTrue(rescue["ok"])
        self.assertTrue(rescue["resumed"])
        self.assertEqual(rescue["previous_agent"], "Builder-Sol-M")
        self.assertEqual(rescue["bead"]["head_sha"], "bbb2222")
        self.assertEqual(rescue["bead"]["epoch"], 2)

        capsule = store.handoff_capsule("TON-3001")
        self.assertIn("已完成解析器重构与 12 项单测", capsule)
        self.assertIn("bbb2222", capsule)
        self.assertIn("tools/pre_pr_check.py", capsule)

        done = store.complete("TON-3001", "Builder-Neon-S", summary="PR #99 已提", head_sha="ccc3333", now=T0 + dt.timedelta(minutes=20))
        self.assertEqual(done["state"], "completed")
        self.assertEqual([e["kind"] for e in store.events("TON-3001")], ["claim", "checkpoint", "reclaim", "complete"])

    def test_exponential_decay_never_erodes_owner_decisions_or_redlines(self):
        entries = [
            {"kind": "redline", "text": "[D770] 不调整 Windows 自动登录且不重启", "at": "2026-01-01T00:00:00Z"},
            {"kind": "decision", "text": "[D1956] 测试机自家包系统弹窗全自动化", "at": "2026-10-01T00:00:00Z"},
            {"kind": "note", "text": "临时排查日志 A", "at": "2026-12-08T07:00:00Z"},
            {"kind": "note", "text": "临时排查日志  A", "at": "2026-12-08T07:30:00Z"},  # duplicate whitespace
            {"kind": "note", "text": "关联活跃卡 TON-2836 的阶段记录", "at": "2026-12-05T08:00:00Z"},  # 72h old (1 half-life)
            {"kind": "chore", "text": "两个月前的过期杂项", "at": "2026-10-01T00:00:00Z"},
        ]
        ranked = beads.decay_rank_memories(
            entries,
            now=T0,
            half_life_hours=72.0,
            active_cards=frozenset({"TON-2836"}),
            min_score=0.10,
        )
        texts = [r["text"] for r in ranked]
        # Permanent redline & decision stay at top despite being months old
        self.assertTrue(texts[0].startswith("[D770]"))
        self.assertTrue(texts[1].startswith("[D1956]"))
        self.assertGreaterEqual(ranked[1]["retention_score"], 1.0)
        # Duplicate collapsed to 1 entry
        self.assertEqual(sum(1 for t in texts if "临时排查日志" in t), 1)
        # 2-month-old chore decayed below min_score=0.10 and was pruned
        self.assertFalse(any("两个月前的过期杂项" in t for t in texts))
        # Active card boost raised 72h-old TON-2836 note above 0.50 (0.5 * 1.35 = 0.675)
        ton_entry = next(r for r in ranked if "TON-2836" in r["text"])
        self.assertAlmostEqual(ton_entry["retention_score"], 0.675, places=2)


if __name__ == "__main__":
    unittest.main()
