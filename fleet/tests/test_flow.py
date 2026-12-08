import collections
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dispatch_shadow as core  # noqa: E402


def card(i, actor="agent_build", blocked_by=(), evidence="", next_action="", desc="", comments=()):
    return {"id": i, "status": "todo", "title": i, "desc": desc, "comments": [{"text": t} for t in comments], "active": [], "blocked_by": list(blocked_by),
            "label": {"actor": actor, "evidence": evidence, "next_action": next_action}}


class WhatACardWaitsOnIsLookedUp(unittest.TestCase):
    def facts(self, c, state, status):
        asked = []

        def mq(*a):
            asked.append(a[2])
            return {"status": status[a[2]]}

        with mock.patch.object(core, "repo_slug", return_value=""), mock.patch.object(core, "mq", side_effect=mq):
            core.attach_facts([c], state)
        return asked

    def test_the_card_named_by_the_last_judgment_is_told_even_when_the_text_does_not_name_it(self):
        # TON-2663: judged "waits on TON-2662", the opening lines and last comments name only TON-2541
        c = card("TON-2663", desc="上级卡：TON-2541。合入 Windows 单测 workflow")
        state = {"cards": {"TON-2663": {"label": {"actor": "wait_dep", "evidence": "前置：TON-2662 完成后才能开始", "next_action": "等 TON-2662 完成后，主会话持凭据开 PR"}}}}
        asked = self.facts(c, state, {"TON-2662": "done", "TON-2541": "in_progress"})
        self.assertEqual(asked, ["TON-2541", "TON-2662"])
        self.assertIn("TON-2662：已完成", c["facts"])
        self.assertTrue(c["facts"].startswith("TON-2662"))            # what it waits on comes first

    def test_prerequisites_are_told(self):
        c = card("TON-2541", blocked_by=["TON-2464", "TON-2619"])
        self.facts(c, {}, {"TON-2464": "blocked", "TON-2619": "done"})
        self.assertEqual(c["facts"], "TON-2464：阻塞；TON-2619：已完成")

    def test_every_card_it_waits_on_is_looked_up_and_what_is_left_over_is_said(self):
        # checker's input (TON-2798): six prerequisites and six cards named by the last judgment; four were asked, eight dropped silently
        pre, named = ["TON-%d" % n for n in range(2910, 2916)], ["TON-%d" % n for n in range(2901, 2907)]
        c = card("TON-2900", blocked_by=pre)
        state = {"cards": {"TON-2900": {"label": {"actor": "wait_dep", "evidence": "", "next_action": "等 " + "、".join(named) + " 完成"}}}}
        asked = self.facts(c, state, {i: "in_progress" for i in pre + named})
        self.assertEqual(sorted(asked), sorted(pre + named))
        self.assertNotIn("没查", c["facts"])
        many = ["TON-%d" % n for n in range(3001, 3001 + core.DEP_LOOKUPS + 2)]
        c = card("TON-2900", blocked_by=many)
        asked = self.facts(c, {}, {i: "todo" for i in many})
        self.assertEqual(len(asked), core.DEP_LOOKUPS)
        self.assertIn("还有 2 张这一轮没查：%s、%s" % tuple(many[-2:]), c["facts"])

    def test_a_judgment_that_was_not_a_wait_adds_nothing(self):
        c = card("TON-101", desc="见 TON-102")
        state = {"cards": {"TON-101": {"label": {"actor": "agent_build", "evidence": "参考 TON-103 的做法", "next_action": "照 TON-103 改"}}}}
        self.assertEqual(self.facts(c, state, {"TON-102": "done"}), ["TON-102"])


class WhatWaitsBehindACard(unittest.TestCase):
    def test_prerequisites_and_judged_waits_are_followed_all_the_way_down(self):
        cards = [card("TON-2464", actor="owner"), card("TON-2541", blocked_by=["TON-2464"]),
                 card("TON-2548", actor="wait_dep", evidence="等 TON-2541 出候选包"), card("TON-2632", actor="wait_dep", next_action="TON-2548 验收后补测"),
                 card("TON-9", actor="agent_build", evidence="参考 TON-2464"), card("TON-2769", actor="owner")]
        behind = core.waiting_behind(cards)
        self.assertEqual(behind["TON-2464"], {"TON-2541", "TON-2548", "TON-2632"})
        self.assertEqual(behind["TON-2541"], {"TON-2548", "TON-2632"})
        self.assertNotIn("TON-2769", behind)

    def test_only_a_card_the_judgment_says_it_waits_on_counts(self):
        on = lambda ev="", nxt="": core.waited_on({"evidence": ev, "next_action": nxt})
        self.assertEqual(on("等负责人解锁平板；做法参考 TON-2769 的旧结论"), [])                      # checker's input (TON-2798)
        self.assertEqual(on("等负责人解锁平板，做法见 TON-2769"), [])
        # the real judgments of 12-07: the facts quoted as evidence and the card to write back to are not what it waits on
        self.assertEqual(on("TON-2551：阻塞；TON-2541：进行中", "等子卡及 TON-2541 产出候选 SHA 后触发单测 job 并回填 TON-2551"), ["TON-2541"])
        self.assertEqual(on("TON-2540：进行中；TON-2625：阻塞", "等待 TON-2625 解除阻塞并完成验收后再推进放行签发"), ["TON-2625"])
        self.assertEqual(on("未完成子卡 TON-2744", "等待子卡 TON-2744 完成后，核对实测记录并回填 TON-2547"), ["TON-2744"])
        self.assertEqual(on("待 TON-2547 / TON-2553 收口", "等 TON-2547、TON-2553 收口及 TON-2642 合入"), ["TON-2547", "TON-2553", "TON-2642"])
        self.assertEqual(on("TON-2781：进行中；TON-2782：待验收", "等 TON-2781/2782 完成及主机获批后部署实验环境"), ["TON-2781", "TON-2782"])
        self.assertEqual(on("在 TON-2777 修通、TON-2778 基线录完之后"), ["TON-2777", "TON-2778"])
        self.assertEqual(on("前置：TON-2690、TON-2692 完成后才能开始"), ["TON-2690", "TON-2692"])
        self.assertEqual(on("TON-2668：待办；同等条件下对比 TON-2550"), [])
        # waiting said without "wait" (second check, TON-2798)
        self.assertEqual(on("TON-2662 未完成，先不动"), ["TON-2662"])
        self.assertEqual(on("TON-2662 还没合并"), ["TON-2662"])
        self.assertEqual(on("TON-2541 尚未贴最终候选 40 位 SHA"), ["TON-2541"])
        self.assertEqual(on("未完成子卡 TON-2661,TON-2770"), ["TON-2661", "TON-2770"])
        self.assertEqual(on("TON-2662 还没合并；做法参考 TON-2769"), ["TON-2662"])

    def test_a_card_only_mentioned_by_a_waiting_card_is_not_shown_as_holding_it(self):
        # checker's input (TON-2798): TON-2769 got "后面压着 2 张" and the top of the owner's list; nothing waits on it
        cards = [card("TON-2769", actor="owner"), card("TON-2800", actor="wait_dep", evidence="等负责人解锁平板；做法参考 TON-2769 的旧结论"),
                 card("TON-2801", actor="wait_dep", next_action="等 TON-2800 完成后补测")]
        behind = core.waiting_behind(cards)
        self.assertNotIn("TON-2769", behind)
        self.assertEqual(behind["TON-2800"], {"TON-2801"})

    def test_two_cards_waiting_on_each_other_do_not_loop_or_count_themselves(self):
        cards = [card("TON-2478", actor="wait_dep", evidence="等 TON-2233"), card("TON-2233", actor="wait_dep", evidence="等 TON-2478"), card("TON-2319", actor="wait_dep", evidence="等 TON-2233")]
        behind = core.waiting_behind(cards)
        self.assertEqual(behind["TON-2233"], {"TON-2478", "TON-2319"})
        self.assertEqual(behind["TON-2478"], {"TON-2233", "TON-2319"})

    def test_a_card_that_is_closed_holds_nothing(self):
        self.assertEqual(core.waiting_behind([card("TON-5", blocked_by=["TON-4"])]), {})


class OneOwnerActionIsOneItem(unittest.TestCase):
    def own(self, i, needs, kids=(), ask=""):
        c = card(i, actor="owner", next_action=ask)
        c["label"]["needs"], c["open_children"], c["idle_hours"] = needs, list(kids), 1
        return c

    def test_cards_above_the_one_that_waits_for_the_owner_for_the_same_kind_of_thing_wait_on_it(self):
        top, mid, leaf = self.own("TON-2550", "device_android", ["TON-2667", "TON-2668"], "负责人在场解锁安卓真机"), self.own("TON-2667", "device_android", ["TON-2738"], "解锁平板后续验"), \
            self.own("TON-2738", "device_android", ask="熄屏 600 秒后解锁屏幕")
        other = card("TON-2668", actor="agent_build")
        other["open_children"] = []
        cards = [top, mid, leaf, other]
        self.assertEqual(core.fold_owner_chains(cards), ["TON-2550", "TON-2667"])
        self.assertEqual([c["label"]["actor"] for c in (top, mid, leaf)], ["wait_dep", "wait_dep", "owner"])
        self.assertEqual(core.waiting_behind(cards)["TON-2738"], {"TON-2667", "TON-2550"})      # and they count as waiting behind it
        # what each folded card asks of him is still on his list, in the row it was folded into
        self.assertEqual(core.folded_asks(cards), {"TON-2738": [{"card": "TON-2550", "next": "负责人在场解锁安卓真机"}, {"card": "TON-2667", "next": "解锁平板后续验"}]})
        report = collections.defaultdict(dict, {"batches": {"owner": {"device_android": ["TON-2738"]}}, "updated_at": "", "trigger": "", "live": True, "total": 4, "machines": []})
        for c in cards:
            c.update(runs=[], idle_hours=1, title=c["id"])
            c["label"].setdefault("end", "other")
        row = core.system_doc(report, cards)["batches"]["owner"][0]["cards"][0]
        self.assertIn("上级卡同时在等你：TON-2550 负责人在场解锁安卓真机；TON-2667 解锁平板后续验", row["next"])

    def test_two_different_things_of_his_are_two_rows(self):
        # checker's input (TON-2799): the parent needs his UAC click on WinBox, the child his payment for a licence
        top, kid = self.own("TON-9001", "device_windows", ["TON-9002"], "在 WinBox 点 UAC 装驱动"), self.own("TON-9002", "decision", ask="付费买许可证")
        self.assertEqual(core.fold_owner_chains([top, kid]), [])
        self.assertEqual(top["label"]["actor"], "owner")
        vague, kid2 = self.own("TON-9003", "other", ["TON-9004"]), self.own("TON-9004", "other")        # kind unknown: not folded
        self.assertEqual(core.fold_owner_chains([vague, kid2]), [])

    def test_a_fold_is_undone_as_soon_as_the_child_is_no_longer_his(self):
        top, kid = self.own("TON-2550", "device_android", ["TON-2667"], "负责人在场解锁安卓真机"), self.own("TON-2667", "device_android")
        core.fold_owner_chains([top, kid])
        self.assertEqual(top["label"]["actor"], "wait_dep")
        core.fold_owner_chains([top, kid])                           # the stored fold is read back next round: same result, not a fold of a fold
        self.assertEqual(top["label"]["folded"]["was"]["actor"], "owner")
        kid["label"] = dict(kid["label"], actor="agent_build")       # judged again: an agent can do it after all
        self.assertEqual(core.fold_owner_chains([top, kid]), [])
        self.assertEqual((top["label"]["actor"], top["label"]["next_action"], "folded" in top["label"]), ("owner", "负责人在场解锁安卓真机", False))
        top["open_children"] = []                                    # ... or the child was closed
        self.assertEqual(top["label"]["actor"], "owner")

    def test_an_owner_card_whose_children_are_agents_work_stays_his(self):
        c, kid = self.own("TON-2539", "decision", ["TON-2790"]), card("TON-2790", actor="agent_build")
        kid["open_children"] = []
        self.assertEqual(core.fold_owner_chains([c, kid]), [])
        self.assertEqual(c["label"]["actor"], "owner")


class AJudgmentUnderOlderRulesIsNotActedOn(unittest.TestCase):
    def card(self, v):
        c = dict(card("TON-700", actor="close"), status="in_review", assignee="无", n_comments=1, facts="PR #9：已合并（12-06 10:00）", open_children=[], idle_min=600,
                 comments=[{"at": "2026-12-06T10:00", "by": "QA-Sol-S", "text": "验收通过：PR #9 已合并"}], last_activity="2026-12-06T10:00", metadata={})
        c["label"].update(verbatim=True, **({"v": v} if v else {}))
        return c

    def test_a_card_not_reached_or_not_answered_keeps_its_old_judgment_but_is_neither_closed_nor_handed_out(self):
        # checker's input (TON-2799): after the rules changed, a card judged "close" under the old ones was closed while it waited its turn
        fresh = self.card(core.LABEL_V)
        self.assertIsNone(core.closable(fresh))
        for how in ({"late": True, "again": True}, {"again": True}):
            self.assertIn("还没重判", core.closable(dict(self.card(None), **how)))
        c = self.card(None)                                          # stored before this version: no "v"
        state = {"cards": {"TON-700": {"fp": "old", "label": c["label"]}}}
        with mock.patch.object(core, "call_model", return_value=("no json here", "m")), mock.patch.object(core, "active_ledger_decisions", return_value=[]), \
                mock.patch.object(core, "label_prompt", lambda c, rm, d: "P"):
            core.label_cards([c], state)
        self.assertEqual((c["label"]["actor"], c.get("again"), c.get("late")), ("close", True, True))     # no answer + old rules: late, so propose() is not reached
        self.assertIn("还没重判", core.closable(c))
        c2 = self.card(core.LABEL_V)                                 # judged under these rules, the model gave no answer this round: as before, not late
        with mock.patch.object(core, "call_model", return_value=("no json here", "m")), mock.patch.object(core, "active_ledger_decisions", return_value=[]), \
                mock.patch.object(core, "label_prompt", lambda c, rm, d: "P"):
            core.label_cards([c2], {"cards": {"TON-700": {"fp": "old", "label": c2["label"]}}})
        self.assertEqual((c2.get("again"), c2.get("late")), (True, False))
        self.assertIn("还没重判", core.closable(c2))                  # ... but still not closed on a judgment of the card as it was


class TheJudgeIsToldWhatTheOwnerAlreadyAnswered(unittest.TestCase):
    SAID = [{"text": "TON-2584 的 Hyper-V 方案我同意，照做", "blob": "TON-2584 的 Hyper-V 方案我同意，照做"},
            {"text": "WinBox 这周不重启", "blob": "WinBox 这周不重启 winbox"},
            {"text": "TON-25840 先放着", "blob": "TON-25840 先放着"}]

    def test_only_decisions_that_name_the_card_reach_its_judge(self):
        c = dict(card("TON-2584", desc="在 WinBox 上开 Hyper-V"), status="todo", assignee="无", n_comments=0, facts="", open_children=[])
        self.assertEqual(core.card_decisions(c, self.SAID), ["TON-2584 的 Hyper-V 方案我同意，照做"])     # not the one about the machine, not TON-25840
        self.assertEqual(core.card_decisions(card("TON-2585"), self.SAID), [])

    def test_a_decision_that_speaks_of_a_secret_is_not_shown_and_addresses_are_masked(self):
        # checker's finding (TON-2799): the ledger held an e-mail address and a line about a test account's password
        said = [{"text": "TON-2584 授权邀 someone.name@example.com 进团队测试", "blob": "TON-2584 ..."},
                {"text": "TON-2584 保留测试账号，密码不予修改", "blob": "TON-2584 ..."},
                {"text": "TON-2584 照 http://10.1.2.3:8443/x 上的方案做，" + "很长的说明" * 30 + "末尾才提到 token 是 abc", "blob": "TON-2584 ..."},
                {"text": "TON-2584 用 sk_" "live_0123456789abcdefghijklmnop 这个", "blob": "TON-2584 ..."}]
        got = core.card_decisions(card("TON-2584"), said)
        self.assertEqual(got, ["TON-2584 授权邀 [邮箱] 进团队测试", "TON-2584 用 [串] 这个"])
        self.assertIsNone(core.for_judge("订阅地址是……"))
        # second check (TON-2799): short codes with no keyword beside them; a secret in a field that is not shown
        self.assertEqual(core.for_judge("TON-2584 测试账号 test 登录用 88888888，PR #1234 照合"), "TON-2584 测试账号 test 登录用 [数]，PR #1234 照合")
        self.assertIsNone(core.for_judge("Apple 双重认证码 123456"))
        self.assertIsNone(core.for_judge("PIN 码 4821"))
        self.assertIsNone(core.for_judge("TON-2584 照做", "TON-2584 照做 detail: 密码在便签里"))
        self.assertNotIn("10.1.2.3", core.for_judge("见 10.1.2.3 和 https://x.example/y"))

    def test_a_new_decision_makes_the_card_due_and_is_in_the_prompt(self):
        c = dict(card("TON-2584"), status="todo", assignee="无", n_comments=0, facts="", open_children=[], title="t", parent=None, labels=[], metadata={})
        before = core.fingerprint(c)
        c["decisions"] = core.card_decisions(c, self.SAID)
        self.assertNotEqual(core.fingerprint(c), before)
        c["decisions"] = []
        self.assertEqual(core.fingerprint(c), before)                # no decision: the fingerprint of every other card is unchanged
        with mock.patch.object(core, "card_block", return_value="CARD"):
            self.assertIn("Hyper-V 方案我同意", core.label_prompt(c, None, (), ["TON-2584 的 Hyper-V 方案我同意，照做"]))
            self.assertNotIn("负责人最近的拍板", core.label_prompt(c))


class ACardThatSaysWhenIsNotSentBeforeThen(unittest.TestCase):
    T = core.parse_ts("2026-12-08T01:30:00Z")

    def gate(self, next_action="", comments=(), evidence="", now=None):
        c = card("TON-2333", actor="agent_qa", next_action=next_action, evidence=evidence)
        c["comments"] = [{"text": x, "by": "QA-Grok-M", "at": "2026-12-08T01:2%d" % i} for i, x in enumerate(comments)]
        got = core.not_before(c, now or self.T)
        return core.stamp(got[0]) if got else None

    def test_the_judgments_own_date_and_a_seats_not_yet_hold_the_card(self):
        # the real words of 12-08 (TON-2333, TON-2687)
        self.assertEqual(self.gate("12-09 04:30:26Z 后由 QA-Grok-M 复核 72 小时 CI 观察窗口记录"), "2026-12-09T04:30:26Z")
        self.assertEqual(self.gate("到 12-09 04:30:26Z 后复核 72 小时 CI 观察窗口记录"), "2026-12-09T04:30:26Z")
        self.assertEqual(self.gate("2027-01-02 后核对首次 Auto merge 的 runner 与结果"), "2027-01-02T00:00:00Z")
        self.assertEqual(self.gate("01-02 后核对首次 Auto merge 的 runner 与结果"), "2027-01-02T00:00:00Z")       # said in December
        said = "结果：未达到。 **做不了：时间门没到，现在不能写「验收通过」。** 现在是 12-08 01:14Z，72 小时观察窗口到 12-09 04:30:26Z 才结束。"
        self.assertEqual(self.gate("复核 72 小时 CI 观察窗口记录", [said]), "2026-12-09T04:30:26Z")
        self.assertEqual(self.gate("复核", ["做不了：时间门没到。请程序在 12-09 04:30Z 之后再派。"]), "2026-12-09T04:30:00Z")

    def test_a_date_that_is_past_or_only_mentioned_is_no_gate(self):
        self.assertIsNone(self.gate("12-07 04:30Z 后复核观察窗口记录"))                                   # already past
        self.assertIsNone(self.gate("核对 12-09 的运行记录"))                                              # no "after"
        self.assertIsNone(self.gate("在 12-10 之前出候选包"))
        self.assertIsNone(self.gate("复核", ["验收通过：观察窗口 12-09 04:30Z 才结束的那一项不在本卡范围。"]))     # not a hand-back
        self.assertIsNone(self.gate("复核", ["PR #12-09 后续"]))
        self.assertIsNone(self.gate("13-45 后再看"))                                                       # not a date

    def test_dates_that_qualify_the_work_product(self):
        for text in ("准备 12-09 之后的发布计划，今天完成", "核对 05-01 之后的记录", "检查 12-09 后台日志"):
            with self.subTest(text=text):
                self.assertIsNone(self.gate(text))

    def test_chinese_dates_and_explicit_waits(self):
        for text in ("12月9日 04:30Z 之后再验", "到 12-09 04:30Z 才能验收", "到 2026年12月9日 04:30Z 才结束"):
            with self.subTest(text=text):
                self.assertEqual(self.gate(text), "2026-12-09T04:30:00Z")

    def test_release_at_the_exact_second(self):
        action = "12-09 04:30:26Z 后复核"
        for second in (1, 25, 26, 27):
            now = core.parse_ts(f"2026-12-09T04:30:{second:02d}Z")
            with self.subTest(second=second):
                self.assertEqual(self.gate(action, now=now), "2026-12-09T04:30:26Z" if second < 26 else None)

    def test_blocked_card_with_future_at_wakeup_is_held_until_exact_second(self):
        c = dict(
            card("TON-2687", actor="agent_qa", next_action="2027-01-02 唤醒后核对首次 Auto merge runner 与结果"),
            status="blocked",
            wakeups=[{
                "id": "w-2687",
                "kind": "at",
                "mode": "once",
                "enabled": True,
                "next_fire_at": "2027-01-02T00:00:00Z",
                "fire_count": 0,
            }],
        )
        got = core.not_before(c, core.parse_ts("2026-12-08T03:50:14Z"))
        self.assertIsNotNone(got)
        self.assertEqual(core.stamp(got[0]), "2027-01-02T00:00:00Z")
        self.assertIn("at 唤醒", got[1])

        before_1s = core.parse_ts("2027-01-01T23:59:59Z")
        at_exact = core.parse_ts("2027-01-02T00:00:00Z")
        self.assertEqual(core.stamp(core.not_before(c, before_1s)[0]), "2027-01-02T00:00:00Z")
        self.assertIsNone(core.not_before(c, at_exact))

        tz_card = dict(c, wakeups=[{"kind": "at", "mode": "once", "enabled": True, "next_fire_at": "2027-01-02T08:00:00+08:00", "fire_count": 0}])
        self.assertEqual(core.stamp(core.wakeup_not_before(tz_card, before_1s)[0]), "2027-01-02T00:00:00Z")
        self.assertIsNone(core.wakeup_not_before(tz_card, at_exact))

        multi = dict(c, wakeups=[
            {"kind": "at", "mode": "once", "enabled": True, "next_fire_at": "2027-02-01T00:00:00Z", "fire_count": 0},
            {"kind": "at", "mode": "once", "enabled": True, "next_fire_at": "2027-01-02T00:00:00Z", "fire_count": 0},
        ])
        self.assertEqual(core.stamp(core.wakeup_not_before(multi, self.T)[0]), "2027-01-02T00:00:00Z")

    def test_non_blocked_or_inactive_or_non_at_wakeups_do_not_hold(self):
        base_w = {"kind": "at", "mode": "once", "enabled": True, "next_fire_at": "2027-01-02T00:00:00Z", "fire_count": 0}
        cases = [
            ("non_blocked", "in_progress", [base_w]),
            ("todo", "todo", [base_w]),
            ("disabled", "blocked", [dict(base_w, enabled=False)]),
            ("disabled_at", "blocked", [dict(base_w, disabled_at="2026-12-08T01:00:00Z")]),
            ("timed_out", "blocked", [dict(base_w, timed_out_at="2026-12-08T01:00:00Z")]),
            ("paused", "blocked", [dict(base_w, paused_reason="manual")]),
            ("already_fired", "blocked", [dict(base_w, fire_count=1)]),
            ("event_kind", "blocked", [dict(base_w, kind="event")]),
            ("cron_kind", "blocked", [dict(base_w, kind="cron")]),
            ("past_at", "blocked", [dict(base_w, next_fire_at="2026-12-07T00:00:00Z")]),
            ("empty", "blocked", []),
        ]
        for name, status, wakeups in cases:
            with self.subTest(name=name):
                c = dict(card("TON-2687", actor="agent_qa", next_action="核对首次 Auto merge 运行"), status=status, wakeups=wakeups)
                self.assertIsNone(core.wakeup_not_before(c, self.T))
                self.assertIsNone(core.not_before(c, self.T))


class SystemicBleedingGuards(unittest.TestCase):
    def test_stage1_packaging_with_sha256_is_not_a_refusal(self):
        reply = (
            "结果：达到出包目标；尚未做真机实测，按规矩不判通过。\n"
            "产物：OrbitApp-candidate.zip｜提交：68b869a｜SHA-256：" + ("a" * 64)
        )
        self.assertFalse(core.handed_back(core.STAGE_BUILD, reply, "TON-2744"))
        self.assertTrue(core.handed_back(core.STAGE_BUILD, "本机做不了，缺编译工具链，请程序改派", "TON-2744"))

    def test_ledger_ignores_auto_gate_bot_and_unblocks_at_most_once(self):
        import json
        import tempfile
        from pathlib import Path
        t = core.parse_ts("2026-12-08T01:30:00Z")
        tmp = Path(tempfile.mkdtemp(prefix="led-")) / "LEDGER.json"
        tmp.write_text(json.dumps({"entries": [
            {"id": "D1", "kind": "decision", "status": "active", "ts": "2026-12-08T01:20:00Z",
             "text": "全自动无人值守门禁直通放行 TON-2319（mini）", "quote": "全自动无人值守门禁 · 老板已授权免点批直通"},
            {"id": "D2", "kind": "decision", "status": "active", "ts": "2026-12-08T01:25:00Z",
             "text": "TON-2319 方案 B 照做", "quote": "TON-2319 方案 B 照做"},
        ]}), encoding="utf-8")
        decs = core.active_ledger_decisions(t, ledger_file=tmp)
        self.assertEqual([d["text"] for d in decs], ["TON-2319 方案 B 照做"])
        c = dict(card("TON-2319", actor="owner"), status="blocked", title="t", desc="", comments=[], facts="")
        state = {"cards": {"TON-2319": {"fp": "abc", "at": "2026-12-08T01:00:00Z", "label": {"actor": "owner", "at": "2026-12-08T01:00:00Z"}}}}
        ev1 = core.invalidate_by_ledger([c], state, t, ledger_file=tmp)
        self.assertEqual(len(ev1), 1)
        state["cards"]["TON-2319"]["fp"] = "still_deferred_by_budget"
        ev2 = core.invalidate_by_ledger([c], state, t, ledger_file=tmp)
        self.assertEqual(len(ev2), 0)  # never loops infinitely on the same decision

    def test_route_hold_does_not_dump_desktop_coding_card_into_owner_lane(self):
        c = dict(card("TON-2110", actor="agent_build", next_action="编写并跑通脚本"),
                 proposal={"agent": "Builder-Sol-S", "kind": "开发"},
                 check={"verdict": "hold", "reason": "not_agent_work", "evidence": "Windows 桌面端截图对比脚本（负责人已拍板口径）"})
        self.assertIsNone(core.route_hold(c))
        self.assertEqual(c["label"]["actor"], "agent_build")

    def test_planner_blocks_recursive_and_routine_follow_subcards(self):
        import planner
        rm = {"milestones": [{"key": "1.5", "criteria": []}]}
        road = {"milestones": [{"key": "1.5", "complete": False, "risk": "now", "criteria": []}]}
        roster = {"agents": {"Builder-Sol-S": {}}}
        auto_follow_card = {
            "id": "TON-2812", "title": "sub", "milestone": "1.5", "support": None, "parent_id": "TON-2808",
            "open_children": [], "label": {"actor": "agent_build"},
            "metadata": {"plan": json.dumps({"source": "follow"})} if "json" in dir() else {"plan": '{"source":"follow"}'},
            "comments": [
                {"by": "Builder-Sol-S", "at": "2026-12-08T01:20:00Z", "text": "【后续】继续拆下一代子卡做收尾｜依据：还有尾巴"},
                {"by": "Builder-Sol-S", "at": "2026-12-08T01:21:00Z", "text": "【缺陷】启动即崩溃退出码 134｜证据：stderr panic"},
            ],
        }
        normal_card = {
            "id": "TON-2500", "title": "main", "milestone": "1.5", "support": None, "parent_id": None,
            "open_children": [], "label": {"actor": "agent_build"}, "metadata": {},
            "comments": [
                {"by": "Builder-Sol-S", "at": "2026-12-08T01:22:00Z", "text": "【后续】由异厂 QA 复核本 PR｜依据：代码已提"},
            ],
        }
        found = planner.findings(road, rm, [auto_follow_card, normal_card], [], {}, roster, mock.MagicMock(),
                                 core.parse_ts("2026-12-08T01:30:00Z"), "[CORE]", "TON-1")
        self.assertEqual([f["source"] for f in found], ["defect"])


if __name__ == "__main__":
    unittest.main()
