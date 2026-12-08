import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dispatch_shadow as core  # noqa: E402

HOME = "acme/orbitapp"
PANEL = "acme/butler-panel"


class WhichRepository(unittest.TestCase):
    def refs(self, mentions, desc="", top=13):       # the sibling's highest PR number so far
        return core.pr_refs(mentions, mentions + " " + desc, HOME, {PANEL: top})

    def test_a_bare_number_is_the_products(self):
        self.assertEqual(self.refs("修好了，见 PR #612"), [("", 612, True)])

    def test_a_number_right_after_a_siblings_name_is_the_siblings(self):
        self.assertEqual(self.refs("独立验收（butler-panel PR #10）"), [(PANEL, 10, True)])
        self.assertEqual(self.refs("butler-panel 仓库的 #10 等合并"), [(PANEL, 10, True)])
        self.assertEqual(self.refs("面板仓库的 #11 还没合"), [(PANEL, 11, True)])
        self.assertEqual(self.refs("面板仓库 PR #11 已合并，产品这边 #12 还没"), [("", 12, True), (PANEL, 11, True)])

    def test_a_siblings_link_in_the_description_is_looked_up_even_if_nothing_else_mentions_it(self):
        self.assertEqual(self.refs("独立验收：团队规则瘦身", "见 https://github.com/acme/butler-panel/pull/10"), [(PANEL, 10, True)])

    def test_a_bare_repeat_of_a_siblings_number_is_looked_up_in_the_products_too_but_not_trusted(self):
        got = self.refs("独立验收（butler-panel PR #10） 【调度核心】请验收：独立验收 PR #10")
        self.assertEqual(got, [("", 10, False), (PANEL, 10, True)])

    def test_the_products_number_is_kept_when_the_card_says_it_is_the_products(self):
        self.assertEqual(self.refs("产品 PR #11 待验收；butler-panel PR #11 未合并"), [("", 11, True), (PANEL, 11, True)])
        self.assertEqual(self.refs("产品仓库 PR #612 待验收 https://github.com/acme/butler-panel/pull/612"), [("", 612, True), (PANEL, 612, True)])
        self.assertEqual(self.refs("PR #612 https://github.com/acme/orbitapp/pull/612 另见 butler-panel #612"), [("", 612, True), (PANEL, 612, True)])

    def test_somebody_elses_repository_is_never_looked_up_and_changes_nothing(self):
        self.assertEqual(self.refs("PR #612", "https://github.com/tailscale/tailscale/pull/612"), [("", 612, True)])
        self.assertEqual(self.refs("PR #11", "https://github.com/tailscale/tailscale/pull/11"), [("", 11, False), (PANEL, 11, True)])    # 11 is in the sibling's range
        self.assertEqual(self.refs("butler-panel PR #11 待验收", "https://github.com/acme/other-tool/pull/11"), [(PANEL, 11, True)])
        self.assertEqual(self.refs("PR #612", "https://github.com/stranger/butler-panel/pull/612"), [("", 612, True)])
        self.assertEqual(self.refs("PR #11", "https://github.com/stranger/butler-panel/pull/11"), [("", 11, False), (PANEL, 11, True)])

    def test_letter_case_in_a_link_does_not_make_a_second_repository(self):
        self.assertEqual(self.refs("PR #612", "https://github.com/ACME/OrbitApp/pull/612"), [("", 612, True)])
        self.assertEqual(self.refs("验收", "https://github.com/Acme/Butler-Panel/pull/10"), [(PANEL, 10, True)])

    def test_a_longer_name_that_starts_like_the_products_is_not_a_sibling(self):
        self.assertEqual(self.refs("orbitapp-app PR #612 和 butler-panel PR #9"), [("", 612, False), (PANEL, 612, True), (PANEL, 9, True)])
        self.assertEqual(self.refs("butler-panel-card-rules 这份技能要改，见 PR #612"), [("", 612, True)])

    def test_the_owner_may_stand_in_front_of_the_repositorys_name(self):
        self.assertEqual(self.refs("acme/butler-panel PR #11 待验收"), [(PANEL, 11, True)])
        self.assertEqual(self.refs("Acme/Butler-Panel #11"), [(PANEL, 11, True)])
        self.assertEqual(self.refs("acme/orbitapp PR #612 和 butler-panel #612"), [("", 612, True), (PANEL, 612, True)])
        self.assertEqual(self.refs("stranger/butler-panel PR #11 只是参考"), [])
        self.assertEqual(self.refs("PR #612，参考 stranger/some-tool #11"), [("", 612, True)])

    def test_every_number_in_a_list_after_the_name_is_that_repositorys(self):
        self.assertEqual(self.refs("butler-panel 的 #11 和 #12 都还没合并"), [(PANEL, 12, True), (PANEL, 11, True)])
        self.assertEqual(self.refs("butler-panel PR #9、#10，产品仓库 PR #612"), [("", 612, True), (PANEL, 10, True), (PANEL, 9, True)])

    def test_a_note_after_the_number_says_whose_it_is(self):
        self.assertEqual(self.refs("butler-panel 的 #11 和 #12（产品仓库的）"), [("", 12, True), (PANEL, 11, True)])
        self.assertEqual(self.refs("butler-panel 的 #11 和 #12(orbitapp 的) 待验收"), [("", 12, True), (PANEL, 11, True)])
        self.assertEqual(self.refs("butler-panel 的 #11 和 #12 是 acme/orbitapp 的。"), [("", 12, True), (PANEL, 11, True)])
        self.assertEqual(self.refs("PR #11（butler-panel 的）待验收"), [(PANEL, 11, True)])
        self.assertEqual(self.refs("#11 和 #12 都是 butler-panel 的"), [(PANEL, 12, True), (PANEL, 11, True)])
        self.assertEqual(self.refs("butler-panel 的 #11，产品仓库的 #12"), [("", 12, True), (PANEL, 11, True)])
        self.assertEqual(self.refs("butler-panel 的 #11 和 orbitapp 的 #12"), [("", 12, True), (PANEL, 11, True)])

    def test_two_names_side_by_side_own_the_number_together(self):
        for text in ("butler-panel 和 orbitapp 的 #11 都没合并", "butler-panel 与 orbitapp 的 #11", "butler-panel、orbitapp #11",
                     "butler-panel 仓库和产品仓库的 #11", "产品仓库和 acme/butler-panel 仓库的 PR #11"):
            self.assertEqual(self.refs(text), [("", 11, True), (PANEL, 11, True)], text)

    def test_a_number_tied_to_nothing_on_a_card_that_names_a_sibling_is_looked_up_in_both(self):
        self.assertEqual(self.refs("验收 butler-panel 团队规则瘦身 #10"), [("", 10, False), (PANEL, 10, True)])
        self.assertEqual(self.refs("butler-panel 那边的同步改动（#11）还没合"), [("", 11, False), (PANEL, 11, True)])
        self.assertEqual(self.refs("修复连接重试 PR #612", "部署说明见 https://github.com/acme/butler-panel"), [("", 612, False), (PANEL, 612, True)])
        self.assertEqual(self.refs("butler-panel 部署后再验产品 PR #612"), [("", 612, True)])

    def test_other_ways_cards_write_the_siblings_name(self):
        for text in ("Butler 面板的 #11 待验收", "管家面板的 #11", "butler_panel 的 #11", "butler panel 的 #11", "ButlerPanel PR #11", "面板仓库 #11"):
            self.assertEqual(self.refs(text), [(PANEL, 11, True)], text)
        self.assertEqual(self.refs("butler-panel-card-rules 和 butler_panel_sync.py 都要改，见 PR #612"), [("", 612, True)])

    def test_a_number_the_sibling_may_have_is_looked_up_there_however_the_card_names_it(self):
        for text in ("面板的 #11 待验收", "那个调度仓库的 #11 待验收", "PR #11 待验收", "独立验收 [PR #11]"):
            self.assertEqual(self.refs(text), [("", 11, False), (PANEL, 11, True)], text)
        self.assertEqual(self.refs("PR #14 待验收"), [("", 14, True)])                      # the sibling has 13 so far
        self.assertEqual(self.refs("PR #14 待验收", top=14), [("", 14, False), (PANEL, 14, True)])
        self.assertEqual(self.refs("产品 PR #11 待验收"), [("", 11, True)])
        self.assertEqual(core.pr_refs("PR #98 和 PR #612", "PR #98 和 PR #612", HOME), [("", 612, True), ("", 98, False), (PANEL, 98, True)])   # count unknown: 99

    def test_chinese_right_next_to_a_name_or_a_number_does_not_hide_it(self):
        self.assertEqual(self.refs("见butler-panel的#10已合并"), [(PANEL, 10, True)])
        self.assertEqual(self.refs("PR #612已合并"), [("", 612, True)])
        self.assertEqual(self.refs("底色用 #1c1c1e 和 #333，见 PR #612"), [("", 612, True), ("", 333, True)])

    def test_keys_of_the_products_prs_stay_as_they_were(self):
        self.assertEqual(core.pr_key("", 612), "612")
        self.assertEqual(core.pr_key(PANEL, 10), PANEL + "#10")


class Facts(unittest.TestCase):
    def card(self, title, desc="", comments=()):
        return {"id": "TON-1", "status": "in_review", "title": title, "desc": desc, "comments": [{"text": t} for t in comments], "active": []}

    def run_with(self, cards, state, answers, top=13):
        asked = []

        def fake(cmd, **kw):
            if cmd[2] == "list":            # the sibling's highest PR number
                if top is None:
                    raise core.subprocess.TimeoutExpired(cmd, 40)
                return types.SimpleNamespace(stdout=json.dumps([{"number": top}] if top else []), stderr="", returncode=0)
            n, repo = cmd[3], cmd[cmd.index("--repo") + 1]
            asked.append((repo, int(n)))
            a = answers[(repo, int(n))]
            if a == "timeout":
                raise core.subprocess.TimeoutExpired(cmd, 40)
            if a is None:
                return types.SimpleNamespace(stdout="", stderr="GraphQL: Could not resolve to a PullRequest with the number of %s. (repository.pullRequest)" % n, returncode=1)
            return types.SimpleNamespace(stdout=json.dumps(a), stderr="", returncode=0)

        with mock.patch.object(core, "repo_slug", return_value=HOME), mock.patch.object(core.subprocess, "run", side_effect=fake):
            core.attach_facts(cards, state)
        return asked

    def test_this_repositorys_open_pr_is_not_mistaken_for_the_products_merged_one(self):
        state = {"pr_cache": {"10": {"final": True, "updated_at": "2026-11-29T18:29:00Z", "text": "已合并（11-29 18:29）"}}}
        c = self.card("独立验收（butler-panel PR #10）", comments=["【调度核心】请验收：独立验收 PR #10 并复跑评分"])
        asked = self.run_with([c], state, {(PANEL, 10): {"state": "OPEN", "updatedAt": "2026-12-07T16:45:00Z", "labels": [], "mergeStateStatus": "CLEAN", "isDraft": False}})
        self.assertEqual(asked, [(PANEL, 10)])
        self.assertIn("butler-panel PR #10：未合并", c["facts"])
        self.assertIn("产品仓库同号的那个合并于（11-29 18:29）", c["facts"])
        self.assertNotIn("已合并", c["facts"])
        self.assertEqual(c["open_prs"], [10])
        self.assertEqual(state["pr_cache"]["10"]["text"], "已合并（11-29 18:29）")
        self.assertFalse(state["pr_cache"][PANEL + "#10"]["final"])

    def test_the_products_pr_reads_as_before(self):
        c = self.card("修复连接重试，PR #612")
        asked = self.run_with([c], {}, {(HOME, 612): {"state": "MERGED", "mergedAt": "2026-12-07T10:00:00Z", "updatedAt": "2026-12-07T10:00:00Z"}})
        self.assertEqual(asked, [(HOME, 612)])
        self.assertEqual(c["facts"], "PR #612：已合并（12-07 10:00）")
        self.assertEqual(c["open_prs"], [])


    def test_both_are_told_plainly_when_the_card_names_both(self):
        c = self.card("产品仓库 PR #612 待验收", comments=["另见 https://github.com/acme/butler-panel/pull/612"])
        asked = self.run_with([c], {}, {(HOME, 612): {"state": "OPEN", "updatedAt": "2026-12-07T10:00:00Z", "labels": [], "mergeStateStatus": "CLEAN", "isDraft": False},
                                        (PANEL, 612): {"state": "MERGED", "mergedAt": "2026-11-20T09:00:00Z", "updatedAt": "2026-11-20T09:00:00Z"}})
        self.assertEqual(sorted(asked), [(PANEL, 612), (HOME, 612)])
        self.assertIn("PR #612：未合并", c["facts"])
        self.assertIn("butler-panel PR #612：已合并", c["facts"])
        self.assertEqual(c["open_prs"], [612])

    OPEN = {"state": "OPEN", "updatedAt": "2026-12-07T16:45:00Z", "labels": [], "mergeStateStatus": "CLEAN", "isDraft": False}
    MERGED = {"state": "MERGED", "mergedAt": "2026-11-02T09:00:00Z", "updatedAt": "2026-11-02T09:00:00Z"}

    def closes(self, c):
        return "已合并" in c["facts"] and "：未合并" not in c["facts"]      # the closing rule, as dispatch_shadow reads the facts

    def test_two_names_before_one_number_cannot_close_a_card_whose_sibling_pr_is_open(self):
        c = self.card("butler-panel 和 orbitapp 的 #11 都没合并")
        asked = self.run_with([c], {}, {(HOME, 11): self.MERGED, (PANEL, 11): self.OPEN})
        self.assertEqual(sorted(asked), [(PANEL, 11), (HOME, 11)])
        self.assertIn("butler-panel PR #11：未合并", c["facts"])
        self.assertFalse(self.closes(c))
        self.assertEqual(c["open_prs"], [11])

    def test_a_number_tied_to_nothing_is_the_products_once_the_sibling_is_known_not_to_have_it(self):
        c = self.card("修复连接重试 PR #612，等 butler-panel 部署")
        state = {}
        asked = self.run_with([c], state, {(HOME, 612): {"state": "MERGED", "mergedAt": "2026-12-07T10:00:00Z", "updatedAt": "2026-12-07T10:00:00Z"}, (PANEL, 612): None})
        self.assertEqual(sorted(asked), [(PANEL, 612), (HOME, 612)])
        self.assertEqual(c["facts"], "PR #612：已合并（12-07 10:00）")
        self.assertTrue(self.closes(c))
        self.assertEqual(self.run_with([c], state, {(PANEL, 612): None}), [(PANEL, 612)])      # asked again: it may be opened later
        self.assertEqual(c["facts"], "PR #612：已合并（12-07 10:00）")

    def test_a_number_tied_to_nothing_stays_unsure_while_the_siblings_answer_is_not_in(self):
        c = self.card("验收 butler-panel 团队规则瘦身 #10")
        self.run_with([c], {}, {(HOME, 10): self.MERGED, (PANEL, 10): "timeout"})
        self.assertIn("产品仓库同号的那个合并于", c["facts"])
        self.assertFalse(self.closes(c))

    def test_a_number_tied_to_nothing_reads_as_the_siblings_when_the_sibling_has_it(self):
        c = self.card("验收 butler-panel 团队规则瘦身 #10")
        self.run_with([c], {}, {(HOME, 10): self.MERGED, (PANEL, 10): self.OPEN})
        self.assertIn("butler-panel PR #10：未合并", c["facts"])
        self.assertIn("产品仓库同号的那个合并于", c["facts"])
        self.assertFalse(self.closes(c))
        self.assertEqual(c["open_prs"], [10])

    def test_a_name_nobody_taught_the_program_cannot_close_a_card_whose_sibling_pr_is_open(self):
        for title in ("面板的 #11 待验收", "调度那个仓库的 PR #11 待验收"):
            c = self.card(title)
            asked = self.run_with([c], {}, {(HOME, 11): self.MERGED, (PANEL, 11): self.OPEN})
            self.assertEqual(sorted(asked), [(PANEL, 11), (HOME, 11)], title)
            self.assertIn("butler-panel PR #11：未合并", c["facts"])
            self.assertFalse(self.closes(c), title)
            self.assertEqual(c["open_prs"], [11])

    def test_a_round_that_cannot_count_the_siblings_prs_leaves_room_above_the_last_count(self):
        state = {}
        c = self.card("PR #30 待验收")
        self.assertEqual(self.run_with([c], state, {(HOME, 30): self.MERGED}, top=13), [(HOME, 30)])
        self.assertTrue(self.closes(c))
        self.assertEqual(state["pr_top"], {PANEL: 13})
        c2 = self.card("PR #31 待验收")
        self.assertEqual(sorted(self.run_with([c2], state, {(HOME, 31): self.MERGED, (PANEL, 31): self.OPEN}, top=None)), [(PANEL, 31), (HOME, 31)])
        self.assertFalse(self.closes(c2))
        self.assertEqual(state["pr_top"], {PANEL: 13})
        c3 = self.card("PR #98 待验收")
        self.assertEqual(sorted(self.run_with([c3], {}, {(HOME, 98): self.MERGED, (PANEL, 98): None}, top=None)), [(PANEL, 98), (HOME, 98)])
        self.assertTrue(self.closes(c3))

    def test_an_empty_list_of_the_siblings_prs_is_no_answer(self):
        c = self.card("面板的 #11 待验收")
        state = {}
        asked = self.run_with([c], state, {(HOME, 11): self.MERGED, (PANEL, 11): self.OPEN}, top=0)
        self.assertEqual(sorted(asked), [(PANEL, 11), (HOME, 11)])
        self.assertFalse(self.closes(c))
        self.assertEqual(state["pr_top"], {})
        state = {"pr_top": {PANEL: 13}}
        self.run_with([self.card("PR #612")], state, {(HOME, 612): self.MERGED}, top=9)       # a count that went down is not believed
        self.assertEqual(state["pr_top"], {PANEL: 13})

    def test_a_link_to_somebody_elses_repository_costs_no_call(self):
        c = self.card("调研 tailscale 的做法", desc="https://github.com/tailscale/tailscale/pull/11")
        self.assertEqual(self.run_with([c], {}, {}), [])
        self.assertEqual(c["open_prs"], [])


if __name__ == "__main__":
    unittest.main()
