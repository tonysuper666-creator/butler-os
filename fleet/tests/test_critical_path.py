"""TON-2850: the dependency graph decides who goes first, and a card the main session cannot really own goes back to a seat.
Run: python3 -m unittest discover -s fleet/tests   (no network, no Multica)"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dispatch_shadow as core  # noqa: E402


def card(i, actor="agent_build", blocked_by=(), evidence="", next_action="", idle_min=60, **kw):
    label = {"actor": actor, "evidence": evidence, "next_action": next_action, "work": "engineering", "needs": "none", "exits": ["agent"]}
    label.update(kw.pop("label", {}))
    c = {"id": i, "status": "todo", "title": i, "desc": "", "comments": [], "active": [], "runs": [], "blocked_by": list(blocked_by), "blocking": [],
         "metadata": {}, "milestone": "1.5", "priority": None, "idle_min": idle_min, "label": label}
    c.update(kw)
    return c


def waiter(i, on, actor="wait_dep"):
    return card(i, actor=actor, evidence="前置：%s 完成后才能开始" % on, next_action="等 %s 完成后再做" % on)


class TheGraphOrdersTheWork(unittest.TestCase):
    def order(self, cards):
        core.mark_unlocks(cards)
        core.sort_for_dispatch(cards)
        return [c["id"] for c in cards]

    def test_a_card_many_others_wait_behind_goes_before_an_idler_one_even_with_no_link_recorded(self):
        # 12-08: TON-2541 held 15 cards back and counted 0-2 because the waits were written in judgments, not as links
        cards = [card("TON-2001", idle_min=900), card("TON-2002", idle_min=10)] + [waiter("TON-21%02d" % n, "TON-2002") for n in range(3)]
        self.assertEqual(self.order(cards)[:2], ["TON-2002", "TON-2001"])

    def test_the_wait_is_followed_through_other_waiting_cards(self):
        cards = [card("TON-2001", idle_min=900), card("TON-2002", idle_min=10), waiter("TON-2101", "TON-2002"), waiter("TON-2102", "TON-2101"), waiter("TON-2103", "TON-2102")]
        core.mark_unlocks(cards)
        self.assertEqual({c["id"]: c["unlocks"] for c in cards}["TON-2002"], 3)
        order = self.order(cards)
        self.assertLess(order.index("TON-2002"), order.index("TON-2001"))

    def test_recorded_links_still_count_and_never_count_less(self):
        a = card("TON-2001", blocking=["TON-2004", "TON-2005"])
        self.assertEqual(core.unlock_weight(a), 2)
        a["unlocks"] = 5
        self.assertEqual(core.unlock_weight(a), 5)

    def test_version_and_priority_still_come_before_the_graph(self):
        urgent = card("TON-2301", milestone="1.3", idle_min=1)
        cards = [card("TON-2300", milestone="2.0")] + [waiter("TON-21%02d" % n, "TON-2300") for n in range(4)] + [urgent]
        self.assertEqual(self.order(cards)[0], "TON-2301")

    def test_the_roots_are_listed_by_how_many_wait_and_say_whether_anything_moves_them(self):
        cards = [card("TON-2002"), card("TON-2003", actor="owner", exits=["owner"], evidence="等负责人", next_action="负责人到场"),
                 waiter("TON-2101", "TON-2002"), waiter("TON-2102", "TON-2002"), waiter("TON-2103", "TON-2003")]
        cards[0]["runs"] = [{"status": "running", "agent": "Builder-X"}]
        core.mark_unlocks(cards)
        roots = core.critical_roots(cards)
        self.assertEqual([(r["id"], r["unlocks"], r["moving"]) for r in roots], [("TON-2002", 2, True), ("TON-2003", 1, False)])
        self.assertEqual(roots[1]["state"], "等负责人")
        self.assertNotIn("TON-2101", [r["id"] for r in roots])           # a waiting card is never the root


class AMainSessionCardThatIsNotTheirsGoesBackToASeat(unittest.TestCase):
    def main_card(self, **label):
        base = {"evidence": "单测 TestEnrollKeyRejectsTerminal 在 mini 沙箱必败", "next_action": "补齐 SKIP 正则并跑 go test", "work": "engineering", "needs": "prod", "exits": []}
        base.update(label)
        return card("TON-2400", actor="main_session", label=base)

    def test_ordinary_work_is_released_to_a_build_seat_and_a_verification_to_qa(self):
        for work, seat in (("engineering", "agent_build"), ("verify", "agent_qa")):
            c = self.main_card(work=work)
            self.assertEqual(core.release_unprivileged([c]), ["TON-2400"])
            self.assertEqual((c["label"]["actor"], c["label"]["needs"], c["label"]["released_from"]), (seat, "none", "main_session"))
            self.assertEqual(c["model_label"]["actor"], "main_session")        # the model's own judgment is kept

    def test_a_negated_mention_is_not_a_claim(self):
        c = self.main_card(evidence="本卡只改测试脚本，不碰生产和正式签名钥匙", next_action="未触碰生产，跑 go test")
        self.assertEqual(core.release_unprivileged([c]), ["TON-2400"])

    def test_anything_that_names_a_privileged_step_stays_with_the_main_session(self):
        for said in ({"next_action": "在生产窗口同步 origin/main 并复跑"}, {"evidence": "必须由主会话复测"}, {"next_action": "正式签名后上传 TestFlight"},
                     {"next_action": "在 tonii 已登录桌面跑完复测"}, {"next_action": "点 UAC 确认"}):
            c = self.main_card(**said)
            self.assertEqual(core.release_unprivileged([c]), [], said)
            self.assertEqual(c["label"]["actor"], "main_session")

    def test_a_later_production_release_or_owner_step_keeps_it_where_it_is(self):
        for exits in (["prod"], ["agent", "prod"], ["release"], ["owner"]):
            c = self.main_card(exits=exits)
            self.assertEqual(core.release_unprivileged([c]), [], exits)

    def test_the_last_checks_hold_a_core_hold_and_a_failed_judgment_are_left_alone(self):
        held = self.main_card(held_by="last_check")
        pinned = self.main_card()
        pinned["metadata"] = {"core.hold": "x"}
        failed = self.main_card(failed=True)
        self.assertEqual(core.release_unprivileged([held, pinned, failed]), [])

    def test_other_lanes_are_not_touched(self):
        c = card("TON-2", actor="owner", label={"next_action": "做点什么", "exits": []})
        self.assertEqual(core.release_unprivileged([c]), [])
        self.assertEqual(c["label"]["actor"], "owner")


class TheLastChecksQuoteIsReadWithItsNegations(unittest.TestCase):
    def lane(self, said):
        c = card("TON-3", label={"needs": "none"})
        return core.held_work_lane(c, said)

    def test_not_touching_production_does_not_send_the_card_to_the_main_session(self):
        self.assertIsNone(self.lane("不碰生产和正式签名钥匙，只需本机跑通"))
        self.assertIsNone(self.lane("未触碰生产，验证在本机完成"))

    def test_naming_the_main_session_or_production_still_does(self):
        self.assertEqual(self.lane("必须由主会话生产窗口复测，目前未验证"), "main_session")
        self.assertEqual(self.lane("等正式签名后再发版"), "main_session")


class TheReplayHandlesCardsThatWereNotInASeatLane(unittest.TestCase):
    """QA on PR #27: a snapshot with one ordinary card judged main_session crashed replay_shadow (ValueError on before.index)."""

    def snapshot(self, tmp):
        import json
        row = {"id": "TON-2400", "title": "补齐 SKIP 正则", "status": "todo", "idle_min": 5, "active": [], "blocking": [],
               "label": {"actor": "main_session", "evidence": "单测必败", "next_action": "补正则并跑 go test", "work": "engineering", "needs": "prod", "exits": []}}
        seat = {"id": "TON-2401", "title": "已在工位", "status": "todo", "idle_min": 5, "active": [], "blocking": [],
                "label": {"actor": "agent_build", "evidence": "", "next_action": "做", "work": "engineering", "needs": "none", "exits": ["agent"]}}
        path = Path(tmp) / "snap.json"
        path.write_text(json.dumps({"queues": {"main_session": [row], "agent_build": [seat]}}, ensure_ascii=False), encoding="utf-8")
        return path

    def test_a_released_card_has_no_old_rank_and_the_replay_still_reports(self):
        import tempfile
        import replay_shadow
        with tempfile.TemporaryDirectory() as tmp:
            cards = replay_shadow.load(self.snapshot(tmp))
            res = replay_shadow.replay(cards)
            self.assertEqual(res["freed"], ["TON-2400"])
            self.assertEqual({r["id"]: r["was"] for r in res["rows"]}["TON-2400"], None)
            self.assertEqual({r["id"]: r["was"] for r in res["rows"]}["TON-2401"], 1)
            self.assertEqual(res["moved_up"], 0)

    def test_the_command_exits_zero_and_says_the_card_had_no_earlier_rank(self):
        import contextlib
        import io
        import tempfile
        import replay_shadow
        with tempfile.TemporaryDirectory() as tmp:
            path = self.snapshot(tmp)
            out = io.StringIO()
            old = sys.argv
            sys.argv = ["replay_shadow.py", str(path)]
            try:
                with contextlib.redirect_stdout(out):
                    code = replay_shadow.main()
            finally:
                sys.argv = old
        self.assertEqual(code, 0)
        self.assertIn("TON-2400", out.getvalue())
        self.assertIn("(none)", out.getvalue())


if __name__ == "__main__":
    unittest.main()
