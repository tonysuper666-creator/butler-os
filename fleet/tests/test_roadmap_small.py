#!/usr/bin/env python3
"""Small coverage for roadmap.focus_rank, due_end, and render.
Synthetic data only; no network, no live state."""
import datetime as dt
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("DISPATCH_NO_DEVICES", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import roadmap as rmap  # noqa: E402


class FocusRank(unittest.TestCase):
    def test_a_focus_directive_puts_the_named_card_first(self):
        card = {"id": "TON-10"}
        ds = [{"effect": "focus", "match": {"cards": ["TON-10"]}}]
        self.assertEqual(rmap.focus_rank(card, "2.0", ds), 0)

    def test_a_focus_milestone_puts_its_cards_first_and_a_hold_does_not(self):
        card = {"id": "TON-11"}
        focus = [{"effect": "focus", "match": {"milestones": ["2.0"]}}]
        hold = [{"effect": "hold", "match": {"cards": ["TON-11"]}}]
        self.assertEqual(rmap.focus_rank(card, "2.0", focus), 0)
        self.assertEqual(rmap.focus_rank(card, "1.5", focus), 1)
        self.assertEqual(rmap.focus_rank(card, "2.0", hold), 1)
        self.assertEqual(rmap.focus_rank(card, "2.0", []), 1)


class DueEnd(unittest.TestCase):
    def test_due_is_the_end_of_that_calendar_day_where_the_owner_lives(self):
        end = rmap.due_end("2026-12-08")
        self.assertEqual(end, dt.datetime(2026, 12, 8, 23, 59, 59, tzinfo=rmap.OWNER_TZ))
        self.assertEqual(end.utcoffset(), dt.timedelta(hours=8))

    def test_a_later_due_is_a_later_instant(self):
        self.assertLess(rmap.due_end("2026-12-08"), rmap.due_end("2026-12-12"))


class Render(unittest.TestCase):
    def test_header_names_the_roadmap_card_and_the_goal(self):
        text = "\n".join(rmap.render({"goal": "2.0 发出后可以放手"}, [], [], []))
        self.assertIn("TON-2295", text)
        self.assertIn("2.0 发出后可以放手", text)

    def test_status_words_current_path_directives_and_orphans(self):
        assessed = [
            {"name": "1.5 四端对齐", "due": "2026-12-08", "risk": "done", "why": "签发卡已完成",
             "done": 1, "total": 1, "criteria_met": 0, "criteria": [], "lanes": {}},
            {"name": "2.0 可以放手", "due": "2026-12-12", "risk": "at_risk", "why": "有验收指标没有工单承接",
             "done": 0, "total": 1, "criteria_met": 0,
             "criteria": [{"id": "G2", "text": "一周没人管一切照常", "state": "没有工单承接"}],
             "lanes": {"agent_build": 1},
             "critical": [{"id": "TON-2318", "title": "签发", "lane": "agent_build", "idle_hours": 2, "blocks": 1}]},
        ]
        ds = [{"id": "D1", "at": "2026-12-06T04:00:00Z", "text": "前端暂停迭代，其余照常"}]
        text = "\n".join(rmap.render({"goal": "g"}, assessed, ds, [{"id": "TON-99"}]))
        self.assertIn("**已完成**", text)
        self.assertIn("**有风险**", text)
        self.assertIn("主线现在在 2.0 可以放手", text)
        self.assertIn("`TON-2318`", text)
        self.assertIn("没有工单承接的验收指标：G2 一周没人管一切照常", text)
        self.assertIn("负责人现行指示", text)
        self.assertIn("D1", text)
        self.assertIn("`TON-99`", text)


if __name__ == "__main__":
    unittest.main()
