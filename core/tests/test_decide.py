"""Rules of decide.py, one by one, then random facts, then whole pieces of work driven to their end."""
from dataclasses import replace
from pathlib import Path
import random
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from decide import IN_FLIGHT, LINES, _able, _own, _plan_need, next_step, plan_round, reworks
from model import Attempt, Hold, Outcome, Relay, ReviewRule, Role, Seat, Stage, Work

B, R, P, REL = Role.BUILD, Role.REVIEW, Role.PLAN, Role.RELEASE
RUNNING, DONE, NOT_DONE, PASS, FAIL, LOST = (Outcome.RUNNING, Outcome.DONE, Outcome.NOT_DONE, Outcome.PASS, Outcome.FAIL,
                                             Outcome.LOST)
RULE = ReviewRule("normal", 1, 50)
DUAL = ReviewRule("dual", 2, 50)
KINDS = tuple(LINES)


def work(*attempts, id="T-1", kind="engineering", value=5, stage=Stage.READY, **kw):
    made = tuple(Attempt(i, role, seat, "fam-" + seat, outcome, *rest, score=60 if role is R else 0)
                 for i, (role, seat, outcome, *rest) in enumerate(attempts, 1))
    kw["caps"] = frozenset(kw.get("caps", ()))
    kw.setdefault("pr_checks", "pass" if kw.get("pr_head") else "none")
    return Work(id, "goal", "title", kind, value, stage, attempts=made, **kw)


def seat(id, *roles, score=60, cost=1.0, success=0.5, free=1, caps=(), family=None, machine="mac1", cash=False, open=True, idle=None):
    return Seat(id, id, family or "fam-" + id, machine, frozenset(roles or (B, R)), score, cost, success, free, frozenset(caps), cash, open, idle)


def step(w, seats=(), rule=RULE, finished=(), others=()):
    return next_step(w, list(seats), rule, finished=set(finished), others=list(others))


APPROVED = ((B, "z", DONE, "h1"), (R, "q", PASS, "h1"))
SEATS = [seat("a"), seat("b"), seat("c"), seat("plan", P, cost=0.1), seat("rel", REL)]


class Waiting(unittest.TestCase):
    def test_order_of_reasons(self):
        w = work((B, "a", RUNNING), owner_stop=True, needs_owner="花钱吗", depends=("T-0",))
        for change, hold in (({}, Hold.OWNER_STOPPED), ({"owner_stop": False}, Hold.NEEDS_OWNER),
                             ({"needs_owner": ""}, Hold.DEPENDS), ({"depends": ()}, Hold.BUSY)):
            w = replace(w, **change)
            self.assertIs(step(w, SEATS).hold, hold)

    def test_finished_dependency_lets_it_start(self):
        self.assertEqual(step(work(depends=("T-0",)), SEATS, finished={"T-0"}).do, "start_build")

    def test_same_file_as_work_in_flight(self):
        for stage in (Stage.BUILD, Stage.REVIEW, Stage.MERGE):
            for mine, theirs in (("touches", "changed"), ("changed", "touches")):
                other = work(id="T-2", stage=stage, **{theirs: ("x.py",)})
                self.assertIs(step(work(**{mine: ("x.py", "y.py")}), SEATS, others=[other]).hold, Hold.BUSY)

    def test_files_are_free_when_nobody_is_on_them(self):
        w = work(touches=("x.py",))
        for other in (work(id="T-2", touches=("x.py",)), work(id="T-2", stage=Stage.BUILD, touches=("z.py",)),
                      work(id="T-2", stage=Stage.RELEASE, merged=True, touches=("x.py",)),
                      work(id="T-2", stage=Stage.MERGE, merged=True, touches=("x.py",)),
                      work(id="T-2", stage=Stage.REVIEW, owner_stop=True, touches=("x.py",)),
                      work(id="T-2", stage=Stage.REVIEW, depends=("T-1",), touches=("x.py",))):
            self.assertEqual(step(w, SEATS, others=[other]).do, "start_build")

    def test_two_in_flight_never_wait_for_each_other(self):
        for sa in (Stage.BUILD, Stage.REVIEW, Stage.MERGE):
            for sb in (Stage.BUILD, Stage.REVIEW, Stage.MERGE):
                a, b = work(id="T-1", stage=sa, touches=("x",)), work(id="T-2", stage=sb, touches=("x",))
                holds = [step(a, SEATS, others=[b]).hold, step(b, SEATS, others=[a]).hold]
                self.assertEqual(sorted(holds, key=str), sorted([None, Hold.BUSY], key=str))

    def test_stopped_work_does_not_keep_its_files(self):
        """连续失败停下的活没人在做：排在后面、改同一处的活同一轮就开工。"""
        bad = [(B, "a", NOT_DONE), (B, "b", NOT_DONE), (P, "plan", DONE, "", "换法"), (B, "a", NOT_DONE), (B, "b", NOT_DONE)]
        stuck, next_ = work(*bad, id="T-1", value=1, stage=Stage.BUILD, replans=1, touches=("x",)), work(id="T-2", value=9, touches=("x",))
        steps = {s.work: s for s in plan_round([next_, stuck], {"engineering": SEATS}, {"T-1": RULE, "T-2": RULE},
                                               finished=set(), limit=3, rooms={"mac1": 3})}
        self.assertIs(steps["T-1"].hold, Hold.KEEPS_FAILING)
        self.assertEqual(steps["T-2"].do, "start_build")

    def test_stopped_work_of_the_same_value_does_not_keep_its_files_whatever_its_number(self):
        """两件都在开发、分数一样：停下的那件编号大还是小，另一件都当轮重派。"""
        bad = [(B, "a", NOT_DONE), (B, "b", NOT_DONE), (P, "plan", DONE, "", "换法"), (B, "a", NOT_DONE), (B, "b", NOT_DONE)]
        for stopped, other in (("T-1", "T-2"), ("T-2", "T-1")):
            works = [work(*bad, id=stopped, stage=Stage.BUILD, replans=1, touches=("x",)),
                     work((B, "a", NOT_DONE), id=other, stage=Stage.BUILD, touches=("x",))]
            steps = {s.work: s for s in plan_round(works, {"engineering": SEATS}, {"T-1": RULE, "T-2": RULE},
                                                   finished=set(), limit=3, rooms={"mac1": 3})}
            with self.subTest(stopped=stopped):
                self.assertIs(steps[stopped].hold, Hold.KEEPS_FAILING)
                self.assertEqual(steps[other].do, "start_build")

    def test_new_work_of_the_same_value_starts_with_the_lowest_number(self):
        works = [work(id=i, touches=("x",)) for i in ("T-2", "T-1")]
        steps = {s.work: s for s in plan_round(works, {"engineering": SEATS}, {"T-1": RULE, "T-2": RULE},
                                               finished=set(), limit=3, rooms={"mac1": 3})}
        self.assertEqual((steps["T-1"].do, steps["T-2"].hold), ("start_build", Hold.BUSY))

    def test_review_and_merge_do_not_wait_for_a_build_on_the_same_files(self):
        other = work((B, "b", RUNNING), id="T-2", value=9, stage=Stage.BUILD, touches=("x",))
        built = work((B, "a", DONE, "h1"), stage=Stage.REVIEW, pr_head="h1", changed=("x",))
        self.assertEqual(step(built, SEATS, others=[other]).do, "start_review")
        passed = replace(built, attempts=(*built.attempts, Attempt(9, R, "q", "f", PASS, "h1")))
        self.assertEqual(step(passed, SEATS, others=[other]).do, "merge")
        clash = replace(passed, pr_mergeable=False)      # both have the change already, waiting would not undo that: rework goes on
        self.assertEqual(step(clash, SEATS, others=[other]).do, "start_build")
        merging = work((B, "b", DONE, "h2"), id="T-2", stage=Stage.MERGE, pr_head="h2", touches=("x",))
        self.assertIs(step(clash, SEATS, others=[merging]).hold, Hold.BUSY)     # minutes away: one conflict to solve, not two
        for halted in (dict(needs_owner="?"), dict(owner_stop=True), dict(depends=("T-0",)), dict(depends=("T-1",))):      # not going anywhere, the last would wait for this one
            self.assertEqual(step(clash, SEATS, others=[replace(merging, **halted)]).do, "start_build", halted)

    def test_the_core_takes_one_at_a_time_reworks_too(self):
        other = work((B, "b", RUNNING), id="T-2", value=9, stage=Stage.BUILD, touches=("core/", "core/loop.py"))
        mine = work((B, "a", DONE, "h1"), (R, "q", FAIL, "h1"), id="T-1", stage=Stage.BUILD, pr_head="h1", touches=("core/", "core/decide.py"))
        self.assertIs(step(mine, SEATS, others=[other]).hold, Hold.BUSY)
        self.assertEqual(step(replace(mine, touches=("core/decide.py",)), SEATS, others=[replace(other, touches=("core/decide.py",))]).do, "start_build")

    def test_the_core_queue_holds_only_work_on_core_files(self):
        """Two cards that only changed the lead modules waited eight hours behind a core change in the core/ queue."""
        core = work((B, "b", RUNNING), id="T-2", value=9, stage=Stage.BUILD, touches=("core/decide.py", "core/"))
        self.assertEqual(step(work(touches=("fleet/goal_lead.py", "core/")), SEATS, others=[core]).do, "start_build")
        self.assertIs(step(work(touches=("core/seats.py", "core/")), SEATS, others=[core]).hold, Hold.BUSY)
        lead = replace(core, touches=("fleet/goal_lead.py", "core/"))      # an old entry still carrying the name holds nothing
        self.assertEqual(step(work(touches=("core/seats.py", "core/")), SEATS, others=[lead]).do, "start_build")
        ios = replace(core, touches=("apple/iOS/",))          # a lead naming only a directory still means the whole of it
        self.assertIs(step(work(touches=("apple/iOS/",)), SEATS, others=[ios]).hold, Hold.BUSY)

    def test_what_others_only_brush_past_is_free(self):
        """2026-12-24: the login fix changed 64 files and waited 13 hours, 9 of them for one worth 68; 39 of 41 could not move.
        Of 15 pairs of open PRs that shared a file, git merged 14."""
        big = work((B, "b", RUNNING), id="T-2", stage=Stage.BUILD, touches=("login.kt",), changed=("login.kt", "app.kt", "tests/test_app.kt"))
        self.assertEqual(step(work(touches=("app.kt",)), SEATS, others=[big]).do, "start_build")
        self.assertIs(step(work(touches=("login.kt",)), SEATS, others=[big]).hold, Hold.BUSY)
        self.assertIs(step(work(touches=("app.kt",)), SEATS, others=[replace(big, touches=())]).hold, Hold.BUSY)        # nobody said what it is about
        for shared in ("docs/a.md", "tests/test_app.kt", "app/src/test/AppTest.kt"):
            both = replace(big, touches=(shared,), changed=())
            self.assertEqual(step(work(touches=(shared,)), SEATS, others=[both]).do, "start_build", shared)

    def test_running_work_keeps_its_files_from_work_further_along(self):
        a = work((B, "a", NOT_DONE), id="T-1", value=9, stage=Stage.REVIEW, touches=("x",))
        b = work((B, "b", RUNNING), id="T-2", stage=Stage.BUILD, touches=("x",))
        self.assertIs(step(a, SEATS, others=[b]).hold, Hold.BUSY)


class Building(unittest.TestCase):
    def test_first_start_uses_min_score(self):
        seats = [seat("low", score=34, cost=0.1), seat("mid", score=35, cost=1), seat("high", score=64, cost=2)]
        s = step(work(), seats)
        self.assertEqual((s.do, s.seat, s.carry), ("start_build", "mid", ()))

    def test_one_failure_goes_up_one_tier_with_the_reason(self):
        for need, tier in ((35, 50), (40, 50), (50, 58), (58, 64), (64, 64), (70, 70)):
            seats = [seat("under", score=tier - 1, cost=.1), seat("ok", score=tier)]
            s = step(work((B, "z", NOT_DONE, "", "超时"), min_score=need), seats)
            self.assertEqual((s.do, s.seat, s.carry), ("start_build", "ok", ("超时",)), need)

    def test_one_tier_up_is_above_the_seat_that_gave_up_but_not_after_a_rejection(self):
        seats = [seat("cheap", score=53, cost=.1), seat("strong", score=64, cost=9)]
        s = step(work((B, "cheap", DONE, "h1"), (R, "q", FAIL, "h1", "漏了一处"), pr_head="h1"), seats)
        self.assertEqual((s.seat, s.why), ("cheap", "按打回的意见返工"))      # whoever wrote it may fix it
        for outcome, want in ((NOT_DONE, "strong"), (LOST, "cheap")):
            w = work((B, "cheap", outcome, "", "活太大，上下文装不下"))
            w = replace(w, attempts=(replace(w.attempts[0], score=53.0),))
            self.assertEqual(step(w, [*seats, seat("cheap-2", score=53, cost=.2)]).seat, want if outcome is NOT_DONE else "cheap-2")
        w = work((B, "strong", NOT_DONE, "", "没成"))
        w = replace(w, attempts=(replace(w.attempts[0], score=70.0),))
        self.assertEqual(step(w, [seat("strong", score=70, cost=.1), seat("other", score=64)]).seat, "other")     # no line above it

    def test_every_kind_has_its_own_lines(self):
        for kind, lines in (("engineering", (35, 50, 58, 64)), ("ops", (35, 50, 58, 64)), ("research", (35, 40, 50)),
                            ("docs", (28, 36, 48)), ("lookup", (28, 33, 40))):
            for failed, need in (((), lines[0]), (((B, "z", NOT_DONE),), lines[1])):
                seats = [seat("under", score=need - .1, cost=.1), seat("ok", score=need)]
                self.assertEqual(step(work(*failed, kind=kind), seats).seat, "ok", (kind, need))
                low = step(work(*failed, kind=kind), seats[:1])
                self.assertEqual((low.do, low.seat), ("start_build", "under"))
                self.assertIn("没有够格的，降档派给under", low.why)
            for need, up in zip(lines, lines[1:] + lines[-1:]):
                seats = [seat("under", score=up - .1, cost=.1), seat("ok", score=up)]
                self.assertEqual(step(work((B, "z", NOT_DONE), kind=kind, min_score=need), seats).seat, "ok", (kind, need))
        for role, tries in ((P, [(B, "a", NOT_DONE)] * 2), (REL, APPROVED)):
            w = work(*tries, kind="docs", merged=role is REL, ships=True, pr_head="h1" if role is REL else "")
            self.assertEqual(step(w, [seat("under", role, score=27, cost=.1), seat("ok", role, score=28)]).seat, "ok")

    def test_replanning_keeps_data_boundary_without_needing_the_build_machine(self):
        w = work((B, "a", NOT_DONE, "", "one"), (B, "b", NOT_DONE, "", "two"),
                 caps={"host:test", "trusted"}, kind="research")
        relay, direct = seat("relay", P), seat("direct", P, cost=4, caps={"trusted"})
        self.assertIs(step(w, [relay]).hold, Hold.NO_SEAT)
        result = step(w, [relay, direct])
        self.assertEqual((result.do, result.seat, result.carry), ("start_plan", "direct", ("one", "two")))
        self.assertEqual(step(replace(w, caps=frozenset({"host:test"})), [relay]).seat, "relay")

    def test_passes_count_without_rescoring_and_old_heads_do_not(self):
        w = work((B, "a", DONE, "h1"), (R, "b", PASS, "h1"), (R, "c", PASS, "h1"), pr_head="h1")
        rule = ReviewRule("dual", 2, 58)
        for score in (0, 57.9, float("nan"), float("inf"), 58):
            low = replace(w, attempts=(*w.attempts[:-1], replace(w.attempts[-1], score=score)))
            self.assertEqual(step(low, [], rule).do, "merge")       # 派单时已判过资格，统计票不再按分数复判
        self.assertEqual(step(w, [], replace(rule, min_score=64)).do, "merge")
        old_head = replace(w, attempts=(*w.attempts[:-1], replace(w.attempts[-1], head="h0")))
        self.assertIs(step(old_head, [], rule).hold, Hold.NO_SEAT)
        self.assertEqual(step(old_head, [seat("c", score=58)], rule).seat, "c")
        note = work((B, "a", DONE), (R, "b", PASS), kind="research")
        for score in (0, 39.9, 40, 50):
            recorded = replace(note, attempts=(note.attempts[0], replace(note.attempts[1], score=score)))
            self.assertEqual(step(recorded, []).do, "finish")

    def test_review_identity_cannot_be_blank_or_alias_a_vote_or_author(self):
        for who in ("", " ", "q ", " a", "a", "q", "b "):
            w = work((B, "a", DONE, "h"), (R, "q", PASS, "h"), (R, who, PASS, "h"), pr_head="h")
            self.assertIs(step(w, [], DUAL).hold, Hold.NO_SEAT, who)
        w = work((B, "a ", DONE, "h"), (R, "a", PASS, "h"), pr_head="h")
        self.assertIs(step(w, [seat("a"), seat("a "), seat(" "), seat("q", score=float("inf"))]).hold, Hold.NO_SEAT)

    def test_two_failures_go_to_planning(self):
        s = step(work((B, "a", NOT_DONE, "", "一"), (B, "b", NOT_DONE, "", "二")), SEATS)
        self.assertEqual((s.do, s.seat, s.carry), ("start_plan", "plan", ("一", "二")))

    def test_after_a_replan_counting_starts_again(self):
        old = [(B, "a", NOT_DONE), (B, "b", NOT_DONE), (P, "plan", DONE)]
        low = [seat("low", score=35)]
        self.assertEqual(step(work(*old, replans=1), low).seat, "low")
        again = step(work(*old, (B, "a", NOT_DONE), replans=1), low)
        self.assertEqual((again.do, again.seat), ("start_build", "low"))
        self.assertIn("没有够格的，降档派给low", again.why)
        s = step(work(*old, (B, "a", NOT_DONE), (B, "b", NOT_DONE, "", "还是不行"), replans=1), SEATS)
        self.assertIs(s.hold, Hold.KEEPS_FAILING)
        self.assertIn("还是不行", s.why)

    def test_done_without_a_commit_is_not_done(self):
        self.assertEqual(step(work((B, "a", DONE)), SEATS).do, "start_build")
        self.assertTrue(step(work((B, "a", DONE)), SEATS).carry)

    def test_handing_back_the_same_commit_is_a_failure(self):
        w = work((B, "a", DONE, "h1"), (R, "b", FAIL, "h1", "漏了"), (B, "a", DONE, "h1"), pr_head="h1")
        self.assertEqual(step(w, SEATS).do, "start_plan")


class Reviewing(unittest.TestCase):
    def test_build_done_goes_to_review_by_someone_else(self):
        w = work((B, "a", NOT_DONE), (B, "b", DONE, "h1"), pr_head="h1")
        s = step(w, [seat("a", cost=.1), seat("b", cost=.1), seat("c", cost=9)])
        self.assertEqual((s.do, s.seat), ("start_review", "c"))
        self.assertIs(step(w, [seat("a"), seat("b")]).hold, Hold.NO_SEAT)

    def test_review_line_is_the_same_rung_on_the_board_of_that_kind(self):
        for kind, needs in (("engineering", (35, 50, 58)), ("ops", (35, 50, 58)), ("research", (35, 40, 50)),
                            ("docs", (28, 36, 48)), ("lookup", (28, 33, 40))):
            for line, need in zip((35, 50, 58), needs):
                seats = [seat("under", score=need - .1, cost=.1), seat("ok", score=need)]
                self.assertEqual(step(work((B, "a", DONE, "h1"), kind=kind, pr_head="h1"), seats, ReviewRule("x", 1, line)).seat, "ok", (kind, line))

    def test_dual_review_needs_two_seats(self):
        w = work((B, "a", DONE, "h1"), (R, "b", PASS, "h1"), pr_head="h1")
        self.assertEqual(step(w, [seat("b", cost=.1), seat("c")], DUAL).seat, "c")
        again = replace(w, attempts=w.attempts + (replace(w.attempts[1], id=3),))
        self.assertEqual(step(again, SEATS, DUAL).do, "start_review")
        both = replace(w, attempts=w.attempts + (replace(w.attempts[1], id=3, seat="c"),))
        self.assertEqual(step(both, SEATS, DUAL).do, "merge")

    def test_an_author_s_pass_does_not_count(self):
        self.assertEqual(step(work((B, "a", DONE, "h1"), (R, "a", PASS, "h1"), pr_head="h1"), SEATS).do, "start_review")

    def test_verdicts_on_an_old_commit_do_not_count(self):
        for old in (PASS, FAIL):
            s = step(work((B, "a", DONE, "h1"), (R, "b", old, "h1"), (B, "a", DONE, "h2"), pr_head="h2"), SEATS)
            self.assertEqual(s.do, "start_review")

    def test_a_commit_nobody_handed_in_is_built_before_it_is_reviewed(self):
        """开发断线，提交已经推上去。先派了验收，验完才发现没人交过活，又派开发。"""
        for checks in ("pass", "pending"):
            s = step(work((B, "a", DONE, "h1"), (R, "b", FAIL, "h1", "坏的"), (B, "a", LOST), pr_head="h2", pr_checks=checks), SEATS, DUAL)
            self.assertEqual(s.do, "start_build", checks)
            self.assertIn("没有开发回执", s.why)

    def test_fail_goes_back_to_build_and_counts_once(self):
        w = work((B, "a", DONE, "h1"), (R, "b", FAIL, "h1", "崩溃"), pr_head="h1")
        s = step(w, SEATS)
        self.assertEqual((s.do, s.carry), ("start_build", ("崩溃",)))
        low = step(w, [seat("low", score=49)])
        self.assertEqual((low.do, low.seat), ("start_build", "low"))
        self.assertIn("没有够格的，降档派给low", low.why)
        both = work((B, "a", DONE, "h1"), (R, "b", FAIL, "h1", "一"), (R, "c", FAIL, "h1", "二"), pr_head="h1")
        self.assertEqual((step(both, SEATS).do, step(both, SEATS).carry), ("start_build", ("一；二",)))

    def test_second_rejected_commit_goes_to_planning(self):
        w = work((B, "a", DONE, "h1"), (R, "b", FAIL, "h1", "一"), (B, "a", DONE, "h2"), (R, "b", FAIL, "h2", "二"), pr_head="h2")
        self.assertEqual((step(w, SEATS).do, step(w, SEATS).carry), ("start_plan", ("一", "二")))

    def test_review_that_breaks_down_moves_to_another_seat_then_stops(self):
        tries = [(B, "a", DONE, "h1"), (R, "b", NOT_DONE, "h1"), (R, "c", NOT_DONE, "h1"), (R, "b", NOT_DONE, "h1", "格式不对")]
        seats = [seat("b", cost=.1), seat("c")]
        self.assertEqual(step(work(*tries[:1], pr_head="h1"), seats).seat, "b")
        self.assertEqual(step(work(*tries[:2], pr_head="h1"), seats).seat, "c")
        self.assertEqual(step(work(*tries[:3], pr_head="h1"), seats).seat, "b")
        self.assertIs(step(work(*tries, pr_head="h1"), seats).hold, Hold.KEEPS_FAILING)


class GrokWalk(unittest.TestCase):
    """only three low-score seats left; a low-score reviewer's PASS counts and work walks to merge."""
    LOW = [seat("low-1", B, score=24.7, family="low"),
           seat("low-2", R, score=24.7, family="low"),
           seat("low-3", R, score=24.7, family="low")]

    def walk(self, rule):
        w = work(id="G-1")
        first = step(w, self.LOW, rule)
        self.assertEqual(first.do, "start_build")
        self.assertIn("没有够格的，降档派给", first.why)
        builder = next(s for s in self.LOW if s.id == first.seat)
        w = replace(w, stage=Stage.REVIEW, pr_head="h1", pr_checks="pass",
                    attempts=(Attempt(1, B, builder.id, builder.family, DONE, "h1"),))
        reviewers = []
        for _ in range(rule.reviewers + 2):
            nxt = step(w, self.LOW, rule)
            if nxt.do == "merge":
                break
            self.assertEqual(nxt.do, "start_review")
            self.assertIn("没有够格的，降档派给", nxt.why)
            who = next(s for s in self.LOW if s.id == nxt.seat)
            self.assertNotEqual(who.id, builder.id)
            self.assertNotIn(who.id, reviewers)
            reviewers.append(who.id)
            w = replace(w, attempts=w.attempts + (Attempt(len(w.attempts) + 1, R, who.id, who.family, PASS, "h1", score=who.score),))
        self.assertEqual(step(w, self.LOW, rule).do, "merge")
        self.assertEqual(len(reviewers), rule.reviewers)

    def test_only_grok_single_review_walks_from_start_to_merge(self):
        self.walk(RULE)

    def test_only_grok_dual_review_walks_from_start_to_merge(self):
        self.walk(DUAL)

    def test_downgraded_review_pass_counts_for_merge(self):
        low = [seat("b1", score=60), seat("q45", R, score=45)]
        w = work((B, "b1", DONE, "h1"), pr_head="h1")
        w = replace(w, attempts=w.attempts + (Attempt(2, R, "q45", "X", Outcome.PASS, "h1", score=45),))
        got = step(w, low)
        self.assertEqual((got.do, got.seat), ("merge", ""))

    def test_two_low_score_reviewers_walk_to_merge_and_never_requeue_same_seat(self):
        low = [seat("b1", score=60), seat("q45", R, score=45), seat("q44", R, score=44)]
        w = work((B, "b1", DONE, "h1"), pr_head="h1")
        first = step(w, low, DUAL)
        self.assertEqual((first.do, first.seat), ("start_review", "q45"))
        w = replace(w, attempts=w.attempts + (Attempt(2, R, "q45", "X", Outcome.PASS, "h1", score=45),))
        for _ in range(2):
            again = step(w, low, DUAL)
            self.assertEqual((again.do, again.seat), ("start_review", "q44"))
        w = replace(w, attempts=w.attempts + (Attempt(3, R, "q44", "X", Outcome.PASS, "h1", score=44),))
        self.assertEqual(step(w, low, DUAL).do, "merge")


class Lost(unittest.TestCase):
    """The channel, the quota or the machine broke. That says nothing about the work."""
    CUT = (B, "a", LOST, "", "额度用尽")
    # what came before the step, then the step it leads to
    STEPS = ((B, "start_build", ()), (R, "start_review", ((B, "z", DONE, "h1"),)),
             (P, "start_plan", ((B, "z", NOT_DONE), (B, "z", NOT_DONE))), (REL, "release", APPROVED))

    def facts(self, role):
        return {"pr_head": "h1"} if role is R else {"pr_head": "h1", "merged": True, "ships": True} if role is REL else {}

    def test_a_lost_build_does_not_go_up_a_tier_and_is_no_reason_to_carry(self):
        s = step(work(self.CUT, min_score=35), [seat("strong", cost=9), seat("same", score=35)])
        self.assertEqual((s.do, s.seat, s.carry), ("start_build", "same", ()))

    def test_a_real_failure_still_counts_with_lost_ones_around_it(self):
        s = step(work(self.CUT, (B, "b", NOT_DONE, "", "一"), self.CUT, min_score=35), [seat("same", score=35), seat("up", score=50)])
        self.assertEqual((s.seat, s.carry), ("up", ("一",)))
        s = step(work((B, "b", NOT_DONE, "", "一"), self.CUT, (B, "b", NOT_DONE, "", "二")), SEATS)
        self.assertEqual((s.do, s.carry), ("start_plan", ("一", "二")))

    def test_a_lost_build_does_not_hide_the_verdict_on_the_commit_before_it(self):
        w = work((B, "a", DONE, "h1"), (R, "b", FAIL, "h1", "一"), self.CUT, pr_head="h1")
        self.assertEqual((step(w, SEATS).do, step(w, SEATS).carry), ("start_build", ("一",)))

    def test_every_step_moves_to_another_seat_and_stops_after_three_in_a_row(self):
        for role, do, before in self.STEPS:
            seats, facts = [seat("a", role, cost=.1), seat("b", role)], self.facts(role)
            tried = []
            for _ in range(3):
                s = step(work(*before, *((role, i, LOST, "", "断了") for i in tried), **facts), seats)
                self.assertEqual(s.do, do)
                tried.append(s.seat)
            self.assertEqual(tried, ["a", "b", "a"], role)
            w = work(*before, *((role, i, LOST, "", "断了") for i in tried), **facts)
            s = step(w, seats)
            self.assertIs(s.hold, Hold.NO_SEAT, role)
            self.assertIn("渠道连续出错，等恢复", s.why)
            self.assertIn("断了", s.why)
            # 断过的几家正歇着、一个空位都没有，等的还是渠道；还有一家没断、只是没空，就照实说等它
            down = [replace(x, free=0, open=False) for x in seats]
            self.assertIn("渠道连续出错，等恢复", step(w, down).why)
            other = replace(seat("c", role), family="没断过的一家", free=0, open=False)
            self.assertNotIn("渠道连续出错", step(w, [*down, other]).why)
            self.assertEqual((step(replace(w, channel_back=True), seats).do, step(replace(w, channel_back=True), seats).seat), (do, "b"), role)

    def test_the_only_seat_is_tried_again(self):
        self.assertEqual(step(work(self.CUT), [seat("a")]).seat, "a")

    def test_three_in_a_row_is_over_all_steps_and_an_answer_starts_it_again(self):
        built, cut = (B, "a", DONE, "h1"), (R, "b", LOST, "h1")
        self.assertIs(step(work(built, cut, (B, "c", LOST), cut, pr_head="h1"), SEATS[:3]).hold, Hold.NO_SEAT)
        self.assertEqual(step(work(built, cut, cut, (R, "c", NOT_DONE, "h1"), cut, pr_head="h1"), SEATS).do, "start_review")

    def test_three_lost_go_on_with_a_family_that_has_not_broken(self):
        """几家同一阵子用完：别家空着有额度，不许停下等；断过的那家换个工位号也还是断过。"""
        broke = [(B, s, LOST, "", "429") for s in ("wb", "muse", "cb")]
        seats = [seat("wb", cost=.1), seat("muse", cost=.1), seat("cb", cost=.1), seat("cb-2", cost=.1, family="fam-cb"), seat("codex", cost=5)]
        for n in (2, 3):
            s = step(work(*broke[:n], *broke[2:]), seats)
            self.assertEqual((s.do, s.seat), ("start_build", "codex"))
        # Registered builders all broke: a qualified seat of another post is still better than waiting.
        s = step(work(*broke), [*seats[:4], seat("qa", R)])
        self.assertEqual((s.do, s.seat), ("start_build", "qa"))
        # Everybody good enough broke: wait, do not hand it to somebody below the line.
        w = work(*broke)
        self.assertIn("能接的几家都断过", step(w, [*seats[:4], seat("weak", score=20)]).why)
        self.assertEqual(step(replace(w, channel_back=True), seats[:4]).do, "start_build")
        # They ran out and are resting: then the one below the line does take it.
        self.assertEqual(step(w, [replace(s, open=False, free=0) for s in seats[:4]] + [seat("weak", score=20)]).seat, "weak")

    def test_a_review_that_could_not_run_goes_to_every_other_qualified_seat_first(self):
        """登记做验收又够格的只有一个：它跑不了，就换别的够格工位，别三次都派给它。"""
        seats, tried = [seat("qa", R, cost=.1), seat("x", B, cost=3), seat("y", B, cost=4)], []
        for outcome in (NOT_DONE, LOST):
            tried = []
            for _ in range(3):
                tried.append(step(work((B, "a", DONE, "h1"), *((R, i, outcome, "h1", "跑不了") for i in tried), pr_head="h1"), seats).seat)
            self.assertEqual(tried, ["qa", "x", "y"], outcome)

    def test_a_seat_that_cannot_review_this_work_stays_last_after_the_next_build(self):
        w = work((B, "a", DONE, "h1"), (R, "qa", NOT_DONE, "h1", "这台机器没有界面"), (R, "x", FAIL, "h1", "按钮没反应"), (B, "a", DONE, "h2"), pr_head="h2")
        self.assertEqual(step(w, [seat("qa", R, cost=.1), seat("x", R, cost=3)]).seat, "x")
        self.assertEqual(step(w, [seat("qa", R, cost=.1)]).seat, "qa")       # nobody else: still allowed

    def test_lost_reviews_neither_add_to_nor_wipe_out_reviews_that_broke_down(self):
        bad, cut = (R, "b", NOT_DONE, "h1", "格式不对"), (R, "c", LOST, "h1")
        self.assertEqual(step(work((B, "a", DONE, "h1"), bad, cut, bad, cut, pr_head="h1"), SEATS).do, "start_review")
        self.assertIs(step(work((B, "a", DONE, "h1"), bad, cut, bad, cut, bad, pr_head="h1"), SEATS).hold, Hold.KEEPS_FAILING)

    def test_steps_without_a_seat_do_not_wait_for_a_channel(self):
        done = ((B, "a", DONE, "h1"), (R, "b", PASS, "h1"), *[(B, "c", LOST)] * 3)
        self.assertEqual(step(work(*done, pr_head="h1")).do, "merge")
        self.assertEqual(step(work(*done, pr_head="h1", merged=True)).do, "finish")

    def test_merged_after_a_replan_that_kept_the_code(self):
        """12-22：检查偶发失败，重新规划的结论是「不改代码，重跑」，重跑过了就合并，规划之后的那一单没有交活。"""
        round_ = (*APPROVED, (R, "ci", FAIL, "h1", "合并前的检查没过"), (P, "plan", DONE, "h1"), (B, "z", LOST, "h1"))
        self.assertEqual(step(work(*round_, pr_head="h1", merged=True)).do, "finish")
        # 合进去的不是交付过的那个提交。原来断言一直等；但合并以后不会再派开发，回执等不来，改成叫主管
        self.assertEqual(step(work(*round_, pr_head="h2", merged=True)).cause, "merged_unclean")
        refused = (*round_, (R, "q2", FAIL, "h1", "真缺陷"))
        for s, why in ((step(work(*round_, pr_head="h1", merged=True, pr_checks="fail")), "合并前的检查没过"),
                       (step(work(*refused, pr_head="h1", merged=True)), "真缺陷")):      # 主干上已经是坏的，等不来，得有人接手
            self.assertEqual((s.hold, s.cause, s.carry), (Hold.KEEPS_FAILING, "merged_unclean", (why,)))
            self.assertIn(why, s.why)
        red = work(*round_, (R, "ci", FAIL, "h1"), pr_head="h1", merged=True, pr_checks="pending")
        self.assertIs(step(red).hold, Hold.DEPENDS)         # 合并以后有人重跑检查：等它跑完，先不叫主管
        self.assertEqual(step(replace(red, pr_checks="fail")).cause, "merged_unclean")
        self.assertEqual(step(work(*round_, pr_head="h1", merged=True), SEATS, DUAL).do, "start_review")   # 要两位的，少一位照样补
        nobody = ((R, "q", PASS, "h1"), (P, "plan", DONE, "h1"), (B, "z", LOST, "h1"))
        self.assertEqual(step(work(*nobody, pr_head="h1", merged=True)).cause, "merged_unclean")      # 从来没人交过活，同上

    def test_whoever_was_cut_off_while_building_still_may_not_review(self):
        w = work((B, "b", LOST), (B, "a", DONE, "h1"), pr_head="h1")      # it may have pushed part of the change
        self.assertEqual(step(w, [seat("b", cost=.1), seat("c")]).seat, "c")


class Finishing(unittest.TestCase):
    PASSED = ((B, "a", DONE, "h1"), (R, "b", PASS, "h1"))

    def test_enough_reviews_merge(self):
        for mergeable in (True, None):
            self.assertEqual(step(work(*self.PASSED, pr_head="h1", pr_mergeable=mergeable)).do, "merge")

    def test_conflict_is_a_build_but_not_a_failure(self):
        s = step(work(*self.PASSED, pr_head="h1", pr_mergeable=False), [seat("low", score=35)])
        self.assertEqual((s.do, s.seat, s.carry), ("start_build", "low", ()))
        self.assertIn("冲突", s.why)
        self.assertIn("main", s.why)
        solved = work(*self.PASSED, (B, "a", DONE, "h2"), (R, "b", FAIL, "h2", "一"), pr_head="h2")
        self.assertEqual((step(solved, SEATS).do, step(solved, SEATS).carry), ("start_build", ("一",)))

    def test_conflict_survives_other_build_reasons_and_names_main(self):
        w = work((B, "a", DONE, "h1"), (R, "b", FAIL, "h1", "缺团队项目"), pr_head="h1", pr_mergeable=False)
        s = step(w, SEATS)
        self.assertEqual((s.do, s.carry), ("start_build", ("缺团队项目",)))
        for text in ("冲突", "main"):
            self.assertIn(text, s.why)
        red = work((B, "a", DONE, "h1"), pr_head="h1", pr_checks="fail", pr_mergeable=False)
        s = step(red, SEATS)
        self.assertEqual((s.do, s.carry), ("start_build", ("合并前的检查没过",)))
        for text in ("检查没过", "冲突", "main"):
            self.assertIn(text, s.why)

    def test_conflict_does_not_override_replanning_or_stopping(self):
        twice = work((B, "a", DONE, "h1"), (R, "b", FAIL, "h1", "一"), (B, "a", DONE, "h2"),
                     (R, "b", FAIL, "h2", "二"), pr_head="h2", pr_mergeable=False)
        s = step(twice, SEATS)
        self.assertEqual((s.do, s.carry), ("start_plan", ("一", "二")))
        stopped = work((B, "a", DONE, "h1"), (R, "b", FAIL, "h1", "一"), (B, "a", DONE, "h2"),
                       (R, "b", FAIL, "h2", "二"), pr_head="h2", pr_mergeable=False, replans=1)
        s = step(stopped, SEATS)
        self.assertIs(s.hold, Hold.KEEPS_FAILING)
        self.assertEqual(s.hold.value, "连续失败")
        self.assertIn("换过做法又两次没成", s.why)

    def test_failed_checks_are_one_failure_and_nobody_reviews(self):
        for reviews in ((), ((R, "b", PASS, "h1"),)):
            w = work((B, "a", DONE, "h1"), *reviews, pr_head="h1", pr_checks="fail")
            s = step(w, SEATS)
            self.assertEqual((s.do, s.carry), ("start_build", ("合并前的检查没过",)))
            self.assertIn("检查没过", s.why)
            low = step(w, [seat("low", score=49)])                                  # one tier up, downgraded
            self.assertEqual((low.do, low.seat), ("start_build", "low"))
            self.assertIn("没有够格的，降档派给low", low.why)
        both = work((B, "a", DONE, "h1"), (R, "b", FAIL, "h1", "崩溃"), pr_head="h1", pr_checks="fail")
        self.assertEqual((step(both, SEATS).do, step(both, SEATS).carry), ("start_build", ("崩溃；合并前的检查没过",)))

    def test_failed_checks_add_up_with_other_failures(self):
        ci = (R, "ci", FAIL, "h1", "合并前的检查没过")      # how the ledger keeps them
        once = work((B, "a", DONE, "h1"), ci, pr_head="h1", pr_checks="fail")
        self.assertEqual(step(once, SEATS).carry, ("合并前的检查没过",))
        for rest, head, second in ((((B, "a", NOT_DONE, "", "超时"),), "h1", "超时"),
                                   (((B, "a", DONE, "h1"),), "h1", "交回的还是上次那个提交，没有新改动"),
                                   (((B, "a", DONE, "h2"),), "h2", "合并前的检查没过")):
            for kept in ((ci,), ()) if head == "h1" else ((ci,),):
                s = step(work((B, "a", DONE, "h1"), *kept, *rest, pr_head=head, pr_checks="fail"), SEATS)
                self.assertEqual((s.do, s.carry), ("start_plan", ("合并前的检查没过", second)))

    def test_failed_checks_are_charged_to_the_right_round(self):
        by_hand = work((B, "a", DONE, "h1"), pr_head="h9", pr_checks="fail")        # nobody reported this commit
        self.assertEqual(step(by_hand, SEATS).carry, ("合并前的检查没过",))
        again = work((B, "a", DONE, "h1"), (P, "plan", DONE), (B, "a", DONE, "h1"), pr_head="h1", pr_checks="fail")
        self.assertEqual(step(again, SEATS).carry[-1], "合并前的检查没过")

    def test_checks_that_pass_when_run_again_are_forgiven(self):
        # the machine timed out, the seat ran the checks again, the same commit went green.
        w = work((B, "z", DONE, "h1"), (R, "q", PASS, "h1"), (R, "ci", FAIL, "h1"), (B, "z", DONE, "h1"), pr_head="h1")
        self.assertEqual(step(w, SEATS).do, "merge")
        self.assertEqual(step(replace(w, merged=True), SEATS).do, "finish")
        # It is no failure later either: a conflict afterwards is an ordinary first try.
        self.assertIn("冲突", step(replace(w, pr_mergeable=False), SEATS).why)
        self.assertEqual(step(replace(w, pr_mergeable=False), SEATS).carry, ())

    def test_only_the_rerun_of_that_commit_is_forgiven(self):
        red = ((B, "z", DONE, "h1"), (R, "ci", FAIL, "h1"))
        self.assertEqual(step(work(*red, pr_head="h1", pr_checks="fail"), SEATS).do, "start_build")
        # A reviewer's rejection of the same commit stands, and handing it in unchanged after that still counts.
        w = work(*red, (B, "z", DONE, "h1"), (R, "q", FAIL, "h1"), (B, "z", DONE, "h1"), pr_head="h1")
        self.assertEqual(step(w, SEATS).do, "start_plan")
        # Rejected before it went red: handing in the same commit again is no answer to the reviewer.
        w = work((B, "z", DONE, "h1"), (R, "q", FAIL, "h1", "漏了"), (R, "ci", FAIL, "h1"), (B, "z", DONE, "h1"), pr_head="h1")
        self.assertEqual(step(w, SEATS).do, "start_plan")
        # A round that gave up is a failure, whatever the checks say.
        w = work((B, "z", DONE, "h1"), (R, "ci", FAIL, "h1"), (B, "y", NOT_DONE, "h1", "没做成"), (R, "q", FAIL, "h1"), pr_head="h1")
        self.assertIn("没做成", str(step(w, SEATS).carry))
        # A lost round in between changes nothing.
        w = work(*red, (B, "y", LOST), (B, "y", DONE, "h1"), (R, "q", PASS, "h1"), pr_head="h1")
        self.assertEqual(step(w, SEATS).do, "merge")
        # Red on an older commit was a real round.
        w = work(*red, (B, "z", DONE, "h2"), (R, "q", FAIL, "h2"), pr_head="h2")
        self.assertEqual(step(w, SEATS).do, "start_plan")

    def test_running_checks_do_not_stop_a_review_but_stop_the_merge(self):
        self.assertEqual(step(work(*self.PASSED[:1], pr_head="h1", pr_checks="pending"), SEATS).do, "start_review")
        s = step(work(*self.PASSED, pr_head="h1", pr_checks="pending"), SEATS)
        self.assertIs(s.hold, Hold.BUSY)
        self.assertIn("检查还在跑", s.why)

    def test_checks_that_never_started_send_nobody_to_push_a_commit(self):
        """检查没登记是手续，由程序去催。提交没变，照常验收，验够了等着。"""
        self.assertEqual(step(work(*self.PASSED[:1], pr_head="h1", pr_checks="none"), SEATS).do, "start_review")
        s = step(work(*self.PASSED, pr_head="h1", pr_checks="none"), SEATS)
        self.assertIs(s.hold, Hold.BUSY)
        self.assertIn("检查还没登记", s.why)

    def test_external_merge_must_still_have_independent_approval(self):
        for ship in (True, False):
            w = work(*self.PASSED, pr_head="h1", merged=True, ships=ship)
            self.assertEqual(step(w, SEATS, DUAL).do, "start_review")
            self.assertEqual(step(replace(w, pr_checks="fail"), SEATS).cause, "merged_unclean")
            for facts in (dict(pr_checks="pending"), dict(pr_head=""), dict(pr_checks="none")):
                self.assertIs(step(replace(w, **facts), SEATS).hold, Hold.DEPENDS)
            # 没有开发回执、回执被作废（账本读成断掉的开发）、或回执是别的提交的：原来断言一直等，没人会来补，改成叫主管
            voided = (replace(w.attempts[0], outcome=LOST), *w.attempts[1:])
            for facts in (dict(pr_head="h2"), dict(attempts=()), dict(attempts=w.attempts[1:]), dict(attempts=voided)):
                s = step(replace(w, **facts), SEATS)
                self.assertEqual((s.hold, s.cause, s.carry), (Hold.KEEPS_FAILING, "merged_unclean", ("合进去的提交没有有效的开发回执",)))
                for checks in ("pending", "rerun"):         # 检查还在跑：等有了结果一起说，只叫一次
                    self.assertIs(step(replace(w, **facts, pr_checks=checks), SEATS).hold, Hold.DEPENDS)
            for who, result in (("a", PASS), ("b", PASS), ("c", FAIL), ("c", PASS)):
                current = work(*self.PASSED, (R, who, result, "h1"), pr_head="h1", merged=True, ships=ship)
                s = step(current, SEATS, DUAL)
                if result is FAIL:
                    self.assertEqual((s.hold, s.cause), (Hold.KEEPS_FAILING, "merged_unclean"))
                elif who != "c":
                    self.assertEqual(s.do, "start_review")
                else:
                    self.assertEqual(s.do, "release" if ship else "finish")

    def test_release_then_finish(self):
        w = work(*self.PASSED, pr_head="h1", merged=True, ships=True)
        self.assertEqual((step(w, SEATS).do, step(w, SEATS).seat), ("release", "rel"))
        self.assertEqual(step(replace(w, released=True), SEATS).do, "finish")
        self.assertEqual(step(replace(w, ships=False), SEATS).do, "finish")

    def test_a_release_is_not_repeated_before_it_shows_up(self):
        self.assertIs(step(work(*self.PASSED, (REL, "rel", DONE), merged=True, ships=True), SEATS).hold, Hold.DEPENDS)
        w = work(*self.PASSED, (REL, "rel", LOST), merged=True, ships=True, release_wait="核对渠道")
        self.assertIs(step(w, SEATS).hold, Hold.DEPENDS)

    def test_code_without_a_known_pr_is_never_finished(self):
        self.assertIs(step(work(*self.PASSED), SEATS).hold, Hold.DEPENDS)

    def test_documents_without_a_pr_finish_after_review(self):
        for kind in ("docs", "research"):
            self.assertEqual(step(work((B, "a", DONE), kind=kind), SEATS).do, "start_review")
            self.assertEqual(step(work((B, "a", DONE), (R, "b", PASS), kind=kind), SEATS).do, "finish")
            redone = [(B, "a", DONE), (R, "b", FAIL, "", "缺来源"), (B, "a", DONE)]
            self.assertEqual(step(work(*redone, kind=kind), SEATS).do, "start_review")
            self.assertEqual(step(work(*redone[:2], (B, "a", NOT_DONE), kind=kind), SEATS).do, "start_plan")


class Relayed(unittest.TestCase):
    """A release handed on step by step: the recipe says who, the usual rules do the rest."""
    def at(self, *attempts, relay=Relay("do this", R, 55), **kw):
        return step(work(*attempts, merged=True, ships=True, relay=relay, **kw), [*SEATS, seat("low", R, score=50, cost=0.1)])

    def test_only_a_seat_fit_for_the_step(self):
        got = self.at(relay=Relay("do this", R, 55, barred=frozenset({"a"})))
        self.assertEqual((got.do, got.seat, got.why), ("release", "b", "do this"))
        self.assertEqual(self.at(relay=Relay("do this", R, 55, only="c")).seat, "c")
        low = self.at(relay=Relay("do this", R, 55, only="low"))
        self.assertEqual((low.do, low.seat), ("release", "low"))
        self.assertIn("没有够格的，降档派给low", low.why)
        self.assertIs(self.at(relay=Relay("do this", R, 55, frozenset({"mac"}))).hold, Hold.NO_SEAT)

    def test_the_one_who_did_it_before_completes_it_when_still_fit(self):
        self.assertEqual(self.at(relay=Relay("do this", R, 55, prefer="c")).seat, "c")
        self.assertEqual(self.at(relay=Relay("do this", R, 55, prefer="low")).seat, "a")

    def test_a_fixed_order_beats_cost(self):
        self.assertEqual(self.at(relay=Relay("do this", R, 55)).seat, "a")
        self.assertEqual(self.at(relay=Relay("do this", R, 55, first=("c", "a"))).seat, "c")
        self.assertEqual(self.at(relay=Relay("do this", R, 55, barred=frozenset({"c"}), first=("c", "b"))).seat, "b")
        self.assertEqual(self.at((REL, "c", LOST), relay=Relay("do this", R, 55, first=("c", "b"))).seat, "b")

    def test_waits_or_ends(self):
        self.assertEqual(self.at(relay=Relay(hold="等渠道")).why, "等渠道")
        self.assertEqual(self.at(released=True).do, "finish")
        self.assertIs(self.at((REL, "a", RUNNING)).hold, Hold.BUSY)

    def test_failures_count_within_the_round_only(self):
        tries = [(REL, s, NOT_DONE) for s in "abc"]
        self.assertIs(self.at(*tries).hold, Hold.KEEPS_FAILING)
        self.assertEqual(self.at(*tries, relay=Relay("do this", R, 55, since=3)).seat, "a")
        self.assertEqual(self.at(tries[0]).seat, "b")

    def test_spare_seats_are_used_only_when_no_other_fits_in_their_order(self):
        w = work(merged=True, ships=True, relay=Relay("do this", R, 55, spare=("c", "b")))
        self.assertEqual(step(w, [seat("a", cost=10), seat("b", cost=1), seat("c", cost=1)]).seat, "a")
        self.assertEqual(step(w, [seat("b", cost=0.1), seat("c", cost=10)]).seat, "c")
        self.assertEqual(step(w, [seat("b", cost=0.1)]).seat, "b")

    def test_off_means_the_old_way(self):
        w = work(*Finishing.PASSED, pr_head="h1", merged=True, ships=True)
        self.assertEqual(step(w, SEATS).seat, "rel")
        self.assertEqual(step(replace(w, relay=Relay("do this", R, 55)), SEATS).why, "do this")


class Picking(unittest.TestCase):
    REVIEW = work((B, "a", DONE, "h1"), pr_head="h1")

    def test_cheapest_per_success(self):
        seats = [seat("x", cost=1, success=0.2), seat("y", cost=3, success=0.9), seat("z", cost=0.2, success=0)]
        self.assertEqual(step(work(), seats).seat, "y")

    def test_role_caps_and_slots(self):
        rule = ReviewRule("high", 1, 58, caps=frozenset({"mac"}))
        bad = [seat("nocap", cost=0.1), seat("full", cost=0.1, free=0, caps=["mac"])]
        self.assertIs(step(self.REVIEW, bad, rule).hold, Hold.NO_SEAT)
        self.assertEqual(step(self.REVIEW, bad + [seat("ok", caps=["mac", "ios"])], rule).seat, "ok")
        self.assertEqual(step(self.REVIEW, bad + [seat("builder", B, caps=["mac"])], rule).seat, "builder")

    def test_the_seat_must_have_what_the_work_needs(self):
        ios, rule = {"platform:apple", "xcode"}, ReviewRule("high", 1, 50, caps=frozenset({"sim"}))
        for tries, kw, role, needs in (((), {}, B, ios), (self.REVIEW.attempts, {"pr_head": "h1"}, R, ios | {"sim"}),
                                       (work(*APPROVED).attempts, {"merged": True, "ships": True, "pr_head": "h1"}, REL, ios)):
            w = replace(work(caps=ios, **kw), attempts=tuple(tries))
            lacking = [seat(f"no-{c}", role, cost=.1, caps=needs - {c}) for c in needs]
            self.assertIs(step(w, lacking, rule).hold, Hold.NO_SEAT)
            self.assertEqual(step(w, lacking + [seat("ok", role, caps=needs)], rule).seat, "ok")
        planning = work((B, "a", NOT_DONE), (B, "b", NOT_DONE), caps=ios)
        self.assertEqual(step(planning, [seat("plan", P)]).seat, "plan")

    def test_a_capability_nobody_has_is_named(self):
        w = work(caps=("xcode", "platform:apple"))
        self.assertIn("都不具备 xcode，", step(w, [seat("a", caps=["platform:apple"]), seat("b")]).why)
        self.assertIn("同时具备 platform:apple、xcode，", step(w, [seat("a", caps=["platform:apple"]), seat("b", caps=["xcode"])]).why)
        for role, tries, kw, other in ((R, self.REVIEW.attempts, {"pr_head": "h1"}, REL),
                                       (REL, work(*APPROVED).attempts, {"merged": True, "ships": True, "pr_head": "h1"}, B)):
            s = step(replace(w, attempts=tuple(tries), **kw, pr_checks="pass"), [seat("a", role), seat("b", other, caps=w.caps)])
            self.assertIn("都不具备 platform:apple、xcode，", s.why)
        full = seat("a", caps=w.caps, free=0)           # somebody has it but is busy: that is waiting for a slot
        for got in (step(w, [full]), round_of([w], [replace(full, free=1)], rooms={"mac1": 0})["T-1"]):
            self.assertIs(got.hold, Hold.NO_SEAT)
            self.assertIn("有空位", got.why)
            self.assertNotIn("都不具备", got.why)
        self.assertNotIn("都不具备", step(w, []).why)    # the list could not be read: say nothing about capabilities

    def test_subscription_before_cash_within_one_price_band(self):
        def at(id, total, success=.5, **kw):
            return seat(id, cost=total * success, success=success, **kw)
        cash = at("c", 1.01, .9, cash=True)
        for w in (work(), self.REVIEW):
            self.assertEqual(step(w, [cash, at("s", 1.18, family="fam-a")]).seat, "s")      # even from the author's family
            self.assertEqual(step(w, [cash, at("s", 1.25)]).seat, "c")                      # a dearer band stays dearer
        self.assertEqual(step(self.REVIEW, [cash, at("d", 1.18, cash=True, family="fam-a")]).seat, "c")

    def test_idle_quota_goes_first_then_the_one_with_most_left_per_hour(self):
        cash, big = seat("cash", cost=.001, success=.9, cash=True), seat("big", cost=.5, success=.9, idle=81 / 406)
        soon, free = seat("soon", cost=.5, success=.3, idle=60 / 37), seat("free", cost=.001, success=.9, idle=0.0)
        for order in ([cash, big, soon, free], [free, soon, big, cash]):
            self.assertEqual(step(work(), order).seat, "soon")
            self.assertEqual(step(work(), [s for s in order if s is not soon]).seat, "big")
            self.assertEqual(step(work(), [s for s in order if s in (cash, free)]).seat, "free")
        self.assertEqual(step(work(), [cash, seat("weak", score=34, idle=9.0)]).seat, "cash")       # the line still holds
        pool = [seat("dear", cost=5, success=.9, idle=1.0, family="f"), seat("cheap", cost=.5, idle=1.0, family="f")]
        self.assertEqual(step(work(), pool).seat, "cheap")                                          # one pool: burn less of it
        self.assertEqual(step(self.REVIEW, [seat("own", idle=9.0, family="fam-a"), big]).seat, "big")

    def test_about_equal_cost_prefers_another_family_then_the_surer_seat(self):
        def at(id, total, success=0.5, **kw):
            return seat(id, cost=total * success, success=success, **kw)
        same, other, surer = at("b", 1.01, .9, family="fam-a"), at("c", 1.18), at("d", 1.15, .6)
        for seats in ([same, other, surer], [surer, other, same]):
            self.assertEqual(step(self.REVIEW, seats).seat, "d")
            self.assertEqual(step(work(), seats).seat, "b")             # families do not matter for a build
        self.assertEqual(step(self.REVIEW, [same, other]).seat, "c")
        self.assertEqual(step(self.REVIEW, [same, at("c", 1.25)]).seat, "b")        # more than 20% dearer
        self.assertEqual(step(work(), [other, at("z", 1.1)]).seat, "z")             # all else equal: cheaper, then id
        self.assertEqual(step(work(), [at("z", 1.1), at("b2", 1.1)]).seat, "b2")

    def test_preferences_never_go_round_in_circles(self):
        rng = random.Random(20)
        for w in (work(), self.REVIEW):
            for _ in range(2000):
                three = [seat(i, cost=rng.uniform(.4, .8), success=rng.choice((.4, .5, .6)), family=rng.choice(("fam-a", "x")), cash=rng.random() < .5, idle=rng.choice((None, None, 0.0, 1.0))) for i in "bcd"]
                best = step(w, three).seat
                for s in three:                 # the best of three also wins every pair, in any order
                    if s.id != best:
                        pair = [s, next(t for t in three if t.id == best)]
                        self.assertEqual({step(w, pair).seat, step(w, pair[::-1]).seat}, {best})


class AbilityAndDowngrade(unittest.TestCase):
    """roles by ability, registered seats first for build/review, cheapest for plan, then downgrade."""

    def test_build_and_review_prefer_their_registered_seat_then_others(self):
        builder, qa = seat("builder", B, cost=10), seat("qa", R, cost=0.1)
        self.assertEqual(step(work(), [builder, qa]).seat, "builder")
        review = work((B, "a", DONE, "h1"), pr_head="h1")
        self.assertEqual(step(review, [builder, qa]).seat, "qa")
        borrowed = step(review, [seat("b", B, score=60), seat("lowqa", R, score=40)])
        self.assertEqual((borrowed.do, borrowed.seat), ("start_review", "b"))

    def test_plan_has_no_post_order_and_takes_the_cheapest_total_cost(self):
        w = work((B, "z", NOT_DONE), (B, "z", NOT_DONE))
        got = step(w, [seat("arch", P, cost=10), seat("cheap", B, cost=0.1, score=58)])
        self.assertEqual((got.do, got.seat), ("start_plan", "cheap"))
        self.assertEqual(_plan_need(work(kind="engineering")), 50)
        self.assertEqual(_plan_need(work(kind="engineering"), True), 58)
        self.assertEqual((_plan_need(work(kind="research")), _plan_need(work(kind="research"), True)), (40, 50))
        hard = step(w, [seat("cheap", B, score=50, cost=0.1), seat("strong", B, score=58, cost=5)])
        self.assertEqual((hard.do, hard.seat), ("start_plan", "strong"))

    def test_busy_qualified_seats_wait_instead_of_downgrading(self):
        busy, low = seat("high", B, score=60, free=0), seat("low", B, score=20)
        for seats in ([busy, low], [low, busy]):
            got = step(work(), seats)
            self.assertIs(got.hold, Hold.NO_SEAT)
            self.assertIn("够分的都在忙，等空位", got.why)
        review = work((B, "author", DONE, "h1"), pr_head="h1")
        got = step(review, [seat("q-high", R, score=60, free=0), seat("q-low", R, score=20)], ReviewRule("normal", 1, 50))
        self.assertIs(got.hold, Hold.NO_SEAT)
        self.assertIn("够分的都在忙，等空位", got.why)
        plan = work((B, "a", NOT_DONE), (B, "b", NOT_DONE))
        got = step(plan, [seat("p-high", B, score=60, free=0), seat("p-low", B, score=20)])
        self.assertIs(got.hold, Hold.NO_SEAT)
        self.assertIn("够分的都在忙，等空位", got.why)
        release = work(*APPROVED, pr_head="h1", merged=True, ships=True, min_score=58)
        got = step(release, [seat("rel", REL, score=60, free=0)])
        self.assertIs(got.hold, Hold.NO_SEAT)
        self.assertIn("够分的都在忙，等空位", got.why)

    def test_no_quota_qualified_seats_downgrade(self):
        got = step(work(), [seat("closed", B, score=60, free=0, open=False), seat("low", B, score=20)])
        self.assertEqual((got.do, got.seat), ("start_build", "low"))
        self.assertIn("没有够格的，降档派给low", got.why)
        review = work((B, "author", DONE, "h1"), pr_head="h1")
        got = step(review, [seat("q-closed", R, score=60, free=0, open=False), seat("q-low", R, score=20)],
                   ReviewRule("normal", 1, 50))
        self.assertEqual((got.do, got.seat), ("start_review", "q-low"))
        self.assertIn("没有够格的，降档派给q-low", got.why)
        release = work(*APPROVED, pr_head="h1", merged=True, ships=True, min_score=58)
        got = step(release, [seat("rel", REL, score=60, free=0, open=False), seat("low", B, score=20)])
        self.assertIs(got.hold, Hold.NO_SEAT)
        self.assertIn("没额度或不在线", got.why)

    def test_partly_busy_and_partly_no_quota_qualified_waits(self):
        busy, dry, low = seat("busy", B, score=60, free=0), seat("dry", B, score=70, free=0, open=False), seat("low", B, score=20)
        for seats in ([busy, dry, low], [dry, busy, low]):
            got = step(work(), seats)
            self.assertIs(got.hold, Hold.NO_SEAT)
            self.assertIn("够分的都在忙，等空位", got.why)

    def test_downgrade_skips_busy_highest_and_takes_next_free(self):
        got = step(work(), [seat("top", B, score=34, free=0), seat("next", B, score=33), seat("low", B, score=20)])
        self.assertEqual((got.do, got.seat), ("start_build", "next"))
        self.assertIn("没有够格的，降档派给next", got.why)

    def test_release_seats_only_release_and_never_downgrade(self):
        rel = seat("rel", REL, score=70, cost=0.1)
        others = [seat("a", B, score=90), seat("b", R, score=90)]
        release = work(*APPROVED, pr_head="h1", merged=True, ships=True, min_score=58)
        self.assertEqual(step(release, [*others, rel]).seat, "rel")
        self.assertIs(step(replace(release, min_score=58), [seat("rel", REL, score=50)]).hold, Hold.NO_SEAT)
        for w in (work(), work((B, "a", DONE, "h1"), pr_head="h1"),
                  work((B, "z", NOT_DONE), (B, "z", NOT_DONE))):
            self.assertIs(step(w, [rel]).hold, Hold.NO_SEAT)

    def test_nobody_qualified_picks_highest_score_with_capability_slot_and_bar(self):
        w = work(caps={"xcode"})
        seats = [seat("low", B, score=20, cost=0.1, caps=["xcode"]),
                 seat("mid", B, score=30, cost=100, caps=["xcode"]),
                 seat("closed", B, score=80, free=0, open=False, caps=["xcode"]),
                 seat("nocap", B, score=90),
                 seat("rel", REL, score=99, caps=["xcode"])]
        got = step(w, seats)
        self.assertEqual((got.do, got.seat), ("start_build", "mid"))
        self.assertIn("没有够格的，降档派给mid（要 35 分，差 5 分）", got.why)
        trusted = step(work(caps={"trusted"}), [seat("relaypost", B, score=80), seat("deep", B, score=10, caps=["trusted"])])
        self.assertEqual((trusted.do, trusted.seat), ("start_build", "deep"))
        self.assertIn("没有够格的，降档派给deep（要 35 分，差 25 分）", trusted.why)
        self.assertIn("都不具备 trusted，", step(work(caps={"trusted"}), [seat("relaypost", B, score=80)]).why)

    def test_downgraded_review_never_uses_the_author(self):
        w = work((B, "author", DONE, "h1"), pr_head="h1")
        self.assertIs(step(w, [seat("author", B, score=99)]).hold, Hold.NO_SEAT)
        got = step(w, [seat("author", B, score=99), seat("other", R, score=10)])
        self.assertEqual((got.do, got.seat), ("start_review", "other"))
        self.assertIn("没有够格的，降档派给other", got.why)

    def test_plan_downgrades_after_two_failures_using_hard_line(self):
        w = work((B, "a", NOT_DONE, "", "一"), (B, "b", NOT_DONE, "", "二"))
        got = step(w, [seat("weak", B, score=40)])
        self.assertEqual((got.do, got.seat), ("start_plan", "weak"))
        self.assertIn("没有够格的，降档派给weak（要 58 分，差 18 分）", got.why)


def round_of(works, seats, limit=99, rule=RULE, finished=(), rooms=None, given=1):
    rooms = {s.machine: 99 for s in seats} if rooms is None else rooms
    seats = seats if isinstance(seats, dict) else {kind: seats for kind in KINDS}
    return {s.work: s for s in plan_round(works, seats, {w.id: rule for w in works}, finished=set(finished), limit=limit, rooms=rooms, given=given)}


class Round(unittest.TestCase):
    def test_value_first_and_slots_run_out(self):
        got = round_of([work(id="T-1", value=1), work(id="T-2", value=9)], [seat("a", free=1)])
        self.assertEqual(list(got), ["T-2", "T-1"])
        self.assertEqual((got["T-2"].do, got["T-1"].hold), ("start_build", Hold.NO_SEAT))

    def test_the_last_slot_goes_to_what_is_worth_more_started_or_not(self):
        """2026-12-24: new work worth 950 lost every slot to reworks for hours; it lost even to one worth 1."""
        for new, old, first in ((950, 650, "T-2"), (1000, 650, "T-2"), (950, 1, "T-2"), (650, 950, "T-1"), (650, 650, "T-1")):
            rework = work((B, "a", DONE, "h1"), (R, "r", FAIL, "h1"), id="T-1", value=old, stage=Stage.BUILD, pr_head="h1")
            got = round_of([rework, work(id="T-2", value=new)], SEATS, limit=1)
            self.assertEqual([i for i in got if got[i].do], [first], (new, old))

    @staticmethod
    def begun(id, last, value=5, **kw):
        w = work((B, "a", NOT_DONE), id=id, value=value, stage=Stage.BUILD, **kw)
        return replace(w, attempts=(replace(w.attempts[0], id=last),))

    def test_nothing_waits_forever(self):
        """One slot a round for ever, always more than enough to do: new work worth most starts at once, and all that was started gets its turns.
        Ledger ids skip (a red check is recorded again and again) and finished work drops out: neither may upset the turns."""
        for skip in (1, 2, 3, 4):
            for ends in (False, True):
                with self.subTest(skip=skip, ends=ends):
                    self.keep_going(skip, ends)

    def keep_going(self, skip, ends):
        started = [self.begun(f"T-{n}", n, value=[1, 300, 650][n % 3]) for n in range(1, 13)]
        works, turns, n = {w.id: w for w in started}, {w.id: 0 for w in started}, 12
        works["T-50"] = work(id="T-50", value=950)
        works |= {f"T-{k}": work(id=f"T-{k}", value=700) for k in range(60, 90)}
        order = []
        for _ in range(120):
            got = [s for s in round_of(works.values(), [seat("b", free=1)], given=len(order)).values() if s.do]
            self.assertEqual(len(got), 1)
            n, id = n + skip, got[0].work
            order.append(id)
            turns[id] = turns.get(id, 0) + 1
            works[id] = self.begun(id, n, works[id].value)          # it comes back with more to do, every time
            red = works["T-1"]                                      # one whose checks are red: that is no turn it got
            works["T-1"] = replace(red, attempts=(*[a for a in red.attempts if a.seat != "ci"], Attempt(n + 1, R, "ci", "", FAIL, "h", "red")))
            if ends and turns[id] == 2 and id not in ("T-50", *(w.id for w in started)):
                del works[id]                                       # or it is finished after two turns
        self.assertLess(order.index("T-50"), 2)
        self.assertTrue(all(2 <= turns[w.id] <= 5 for w in started), turns)      # a third of 120, over twelve
        self.assertAlmostEqual(sum(turns[w.id] for w in started), 120 // 3, delta=4)     # the other two thirds go by worth
        self.assertGreaterEqual(turns["T-50"], 60)

    def test_what_others_wait_for_goes_as_early_as_they_would(self):
        """2026-12-24: work worth 950 waited for the files of one worth 380, which itself came last for a slot."""
        mine = work(id="T-1", value=950, touches=("a.py",))
        holds = self.begun("T-2", 2, 380, touches=("a.py", "b.py"))
        other = self.begun("T-3", 1, 900)
        got = round_of([mine, holds, other], [seat("b", free=1)])
        self.assertEqual([i for i in got if got[i].do], ["T-2"])
        self.assertIn("T-2", got["T-1"].why)
        needs = replace(mine, touches=(), depends=("T-4",))         # the same for work it was told to wait for, over more than one step
        far = work(id="T-4", value=10, touches=("c.py",))
        got = round_of([needs, far, self.begun("T-5", 2, 20, touches=("c.py",)), other], [seat("b", free=1)])
        self.assertEqual([i for i in got if got[i].do], ["T-5"])
        got = round_of([needs, far, other], [seat("b", free=1)])
        self.assertEqual([i for i in got if got[i].do], ["T-4"])
        got = round_of([replace(needs, owner_stop=True), far, other], [seat("b", free=1)])
        self.assertEqual([i for i in got if got[i].do], ["T-3"])    # what he stopped presses nobody

    def test_new_work_next_in_line_does_not_hold_up_what_was_started(self):
        mine, holds = work(id="T-1", value=950, touches=("a.py",)), self.begun("T-2", 2, 1, touches=("a.py",))
        got = round_of([mine, holds], SEATS)
        self.assertEqual((got["T-1"].hold, got["T-2"].do), (Hold.BUSY, "start_build"))
        busy = work((B, "c", RUNNING), id="T-3", value=2, stage=Stage.BUILD, touches=("b.py",))
        got = round_of([replace(mine, touches=("a.py", "b.py")), holds, busy], SEATS)
        self.assertEqual((got["T-1"].hold, got["T-2"].do), (Hold.BUSY, "start_build"))         # it waits for both, and neither waits for it
        got = round_of([replace(mine, touches=("a.py", "b.py")), holds, busy, self.begun("T-4", 1, 900)], [seat("b", free=1)])
        self.assertEqual([i for i in got if got[i].do], ["T-2"])                                # each of those it waits for counts for as much
        old = work((B, "a", DONE, "h1"), id="T-1", value=950, touches=("a.py",), changed=("a.py",), pr_head="h1", pr_mergeable=False)
        got = round_of([old, holds], [seat("b", free=1)], limit=0) | round_of([old, holds], [seat("b", free=0)])
        self.assertNotIn("T-1", got["T-2"].why)                    # not started, but with a branch from before: it waits for nobody, so nobody waits for it
        stuck = work((B, "a", DONE), *[(R, "r", NOT_DONE)] * 3, id="T-2", kind="ops", value=1, stage=Stage.REVIEW, touches=("a.py",))
        got = round_of([mine, stuck], SEATS)
        self.assertEqual((got["T-1"].do, got["T-2"].hold), ("start_build", Hold.KEEPS_FAILING))    # nobody is on the files of one that stopped

    def test_urgency_goes_all_the_way_down_and_nobody_waits_in_a_ring(self):
        top, far = work(id="T-1", value=950, depends=("T-2",)), self.begun("T-9", 1, 900)
        chain = [top, work(id="T-2", value=10, depends=("T-3",)), work(id="T-3", value=20, depends=("T-4",)), work(id="T-4", value=5)]
        got = round_of([*chain, far], [seat("b", free=1)])
        self.assertEqual([i for i in got if got[i].do], ["T-4"])
        ring = [top, work(id="T-2", value=5, depends=("T-3",)), work(id="T-3", value=380, touches=("a.py",)), self.begun("T-4", 3, 5, touches=("a.py",))]
        for given in range(3):
            got = round_of(ring, SEATS, given=given)
            self.assertEqual((got["T-3"].hold, got["T-4"].do), (Hold.BUSY, "start_build"))
        got = round_of([work(id="T-1", value=9, depends=("T-2",)), work(id="T-2", value=8, depends=("T-1",))], SEATS)       # a ring somebody wrote down still ends the count
        self.assertEqual({s.hold for s in got.values()}, {Hold.DEPENDS})

    def test_a_missed_slot_says_who_got_it(self):
        two = [work(id="T-1", value=9), work(id="T-2", value=5)]
        self.assertIn("空位给了 T-1", round_of(two, [seat("a", free=1)])["T-2"].why)
        self.assertIn("空位给了 T-1", round_of(two, [seat("a"), seat("b")], rooms={"mac1": 1})["T-2"].why)
        self.assertIn("机器名额满了：mac1", round_of(two, [seat("a"), seat("b")], rooms={"mac1": 0})["T-2"].why)
        self.assertIn("工位都占着", round_of(two, [seat("a", free=0)])["T-1"].why)

    def test_a_lead_is_asked_before_the_rest(self):
        lead, busy = work(id="T-1", kind="lead", value=1, wake_key="k"), work(id="T-2", value=900)
        got = round_of([busy, lead], {kind: [seat("b", free=1, score=99)] for kind in (*KINDS, "lead")}, rooms={"mac1": 1})
        self.assertEqual([i for i in got if got[i].do], ["T-1"])

    def test_a_release_gets_the_last_slot_before_everything_else(self):
        """2026-12-24: a Mac release (value 100) waited 40 minutes on a full machine while new work worth 500 to 900 took every slot that opened."""
        ship = work(id="T-1", value=100, stage=Stage.READY, relay=Relay("build it", B, 35), merged=True, ships=True)
        built = replace(Picking.REVIEW, id="T-2", value=900, stage=Stage.REVIEW)
        got = round_of([built, work(id="T-3", value=900), ship], [seat("a", free=1), seat("r", R, free=1)], rooms={"mac1": 1})
        self.assertEqual((list(got)[0], got["T-1"].seat, got["T-2"].hold, got["T-3"].hold), ("T-1", "a", Hold.NO_SEAT, Hold.NO_SEAT))
        held = replace(ship, relay=Relay(hold="waits for the night"))
        got = round_of([built, held], [seat("r", R, free=1)], rooms={"mac1": 1})
        self.assertEqual((got["T-1"].hold, got["T-2"].seat), (Hold.DEPENDS, "r"))       # one that cannot go now takes nobody's slot

    def test_files_taken_this_round(self):
        got = round_of([work(id="T-1", value=1, touches=("x",)), work(id="T-2", value=9, touches=("x",))], SEATS)
        self.assertEqual((got["T-2"].do, got["T-1"].hold), ("start_build", Hold.BUSY))

    def test_one_that_waits_is_next_for_its_files(self):
        """2026-12-24: research on new models (720) waited 8 hours for 8 files while work worth 600 and 380 came later and took them in turn."""
        on_a = work((B, "z", RUNNING), id="T-0", value=1, stage=Stage.BUILD, touches=("a",))
        big, small, free = work(id="T-1", value=720, touches=("a", "b")), work(id="T-2", value=380, touches=("b",)), work(id="T-3", value=1, touches=("c",))
        got = round_of([on_a, small, free, big], SEATS + [seat("spare", free=3)])
        self.assertEqual((got["T-1"].hold, got["T-2"].hold, got["T-3"].do), (Hold.BUSY, Hold.BUSY, "start_build"))
        self.assertIn("T-1", got["T-2"].why)
        got = round_of([small, free, big], SEATS + [seat("spare", free=3)], finished={"T-0"})
        self.assertEqual((got["T-1"].do, got["T-2"].hold), ("start_build", Hold.BUSY))
        # every seat that could take it is full: the one worth less, which another seat could take, still does not go first
        hard = replace(big, min_score=60)
        got = round_of([small, hard], [seat("good", score=64, free=0), seat("plain", score=40)])
        self.assertEqual((got["T-1"].hold, got["T-2"].hold), (Hold.NO_SEAT, Hold.BUSY))
        # nobody has what it needs, for who knows how long: it keeps no files
        got = round_of([small, replace(big, caps=frozenset({"tpu"}))], [seat("plain", score=40)])
        self.assertEqual((got["T-1"].hold, got["T-2"].do), (Hold.NO_SEAT, "start_build"))

    def test_a_shared_document_holds_nobody_back(self):
        """2026-12-24: three studies waited for a fourth because all four would end in the same page."""
        page = "docs/后端改造步骤.md"
        got = round_of([work(id="T-1", value=9, touches=(page,)), work(id="T-2", value=1, touches=(page,)), work(id="T-3", touches=(page, "x"))], SEATS + [seat("spare", free=3)])
        self.assertEqual({s.do for s in got.values()}, {"start_build"})
        got = round_of([work(id="T-1", value=9, touches=(page, "x")), work(id="T-2", value=1, touches=(page, "x"))], SEATS)
        self.assertIs(got["T-2"].hold, Hold.BUSY)

    def test_a_full_machine_has_no_free_seats(self):
        works = [work(id=f"T-{i}", value=9 - i) for i in range(4)]
        seats = [seat("a", free=2), seat("b", free=2), seat("w", cost=5, free=1, machine="win1")]
        rooms = {"mac1": 2, "win1": 3}
        got = round_of(works, seats, rooms=rooms)
        self.assertEqual([got[w.id].seat for w in works], ["a", "a", "w", ""])      # b is free, its machine is not
        self.assertIs(got["T-3"].hold, Hold.NO_SEAT)
        self.assertEqual(rooms, {"mac1": 2, "win1": 3})                         # the caller's facts are untouched

    def test_each_kind_picks_from_its_own_list_but_slots_are_shared(self):
        seats = {"engineering": [seat("grok", score=30), seat("opus", score=70, cost=5)],
                 "lookup": [seat("grok", score=40), seat("opus", score=60, cost=5)]}
        code, look, more = work(id="T-1", value=9), work(id="T-2", value=5, kind="lookup"), work(id="T-3", value=1, kind="lookup")
        got = round_of([code, look], seats, rooms={"mac1": 9})
        self.assertEqual((got["T-1"].seat, got["T-2"].seat), ("opus", "grok"))
        got = round_of([code, look, more], seats, rooms={"mac1": 9})
        self.assertIs(got["T-3"].hold, Hold.NO_SEAT)                    # opus went to the code, grok to T-2
        self.assertIs(round_of([work(kind="docs")], seats, rooms={"mac1": 9})["T-1"].hold, Hold.NO_SEAT)

    def test_a_machine_nobody_listed_takes_nothing(self):
        self.assertIs(round_of([work()], [seat("a")], rooms={"win1": 1})["T-1"].hold, Hold.NO_SEAT)

    def test_limit_counts_only_steps_that_need_a_seat(self):
        passed = [work(*Finishing.PASSED, id=f"M-{i}", pr_head="h1") for i in range(3)]
        got = round_of(passed + [work(id="T-1", value=9), work(id="T-2", value=1)], SEATS, limit=1)
        self.assertEqual([got[f"M-{i}"].do for i in range(3)], ["merge"] * 3)
        self.assertEqual((got["T-1"].do, got["T-2"].hold), ("start_build", Hold.NO_SEAT))

    def test_full_hands_say_so_and_never_stop_a_lead(self):
        lead = work(id="L-1", kind="lead", value=1, wake_key="w1")
        lists = {"lead": [seat("boss", Role.PLAN)], "engineering": []}      # nothing left to hand out: the other seats are not even read
        got = round_of([work(id="T-1", value=9), lead], lists, limit=0, rooms={"mac1": 9})
        self.assertEqual((got["L-1"].do, got["L-1"].seat), ("start_plan", "boss"))
        self.assertIn("到上限了", got["T-1"].why)


class DesignChecklist(unittest.TestCase):
    def test_4_quota_gone_another_family_carries_on(self):
        w = work((B, "z", NOT_DONE, "h1", "一"), (B, "a", LOST, "h1", "额度用尽"), pr_head="h1", min_score=35)
        for free in (0, 1):         # its slot may still look open
            s = step(w, [seat("a", cost=0.1, free=free), seat("b", score=50)])
            self.assertEqual((s.do, s.seat, s.carry), ("start_build", "b", ("一",)))

    def test_5_bad_reply_is_one_failure_and_never_sent_twice(self):
        self.assertIs(step(work((B, "a", RUNNING)), SEATS).hold, Hold.BUSY)
        self.assertEqual(step(work((B, "a", NOT_DONE, "", "格式不对")), SEATS).carry, ("格式不对",))
        for reason in ("超时", "机器掉线"):
            s = step(work((B, "a", LOST, "", reason)), SEATS)
            self.assertEqual((s.do, s.seat, s.carry), ("start_build", "b", ()))

    def test_7_one_platform_waiting_for_release_does_not_stop_others(self):
        ios = work(*Finishing.PASSED, id="IOS", value=9, stage=Stage.RELEASE, pr_head="h1", merged=True, ships=True, touches=("x",))
        got = round_of([ios, work(id="MAC", touches=("x",))], [seat("a")])
        self.assertEqual((got["IOS"].hold, got["MAC"].do), (Hold.NO_SEAT, "start_build"))

    def test_8_every_finished_step_leads_to_the_next(self):
        w, seen = work((B, "a", DONE, "h1"), pr_head="h1", ships=True), []
        for change in ({"attempts": work(*Finishing.PASSED).attempts}, {"merged": True}, {"released": True}, {}):
            seen.append(step(w, SEATS).do)
            w = replace(w, **change)
        self.assertEqual(seen, ["start_review", "merge", "release", "finish"])

    def test_10_no_work_means_no_steps(self):
        self.assertEqual(plan_round([], {"engineering": SEATS}, {}, finished=set(), limit=9, rooms={"mac1": 9}), [])


MACHINES = ("mac1", "mbp", "win1")


def random_facts(rng):
    ids = [f"S-{i}" for i in range(rng.randint(1, 6))]
    seats = [seat(i, *rng.sample(list(Role), rng.randint(1, 4)), score=rng.choice((30, 35, 50, 58, 64, 80)),
                  cost=rng.choice((0.5, 1, 2.5)), success=rng.choice((0, 0.3, 0.9)), free=rng.randint(0, 2),
                  caps=rng.sample(["mac", "win"], rng.randint(0, 2)), family=rng.choice("xyz"),
                  machine=rng.choice(MACHINES), cash=rng.random() < .5) for i in ids]
    seats = {kind: [replace(s, score=rng.choice((25, 28, 36, 50, 64, 80)), success=rng.choice((0, .3, .9))) for s in seats
                    if rng.random() < .9] for kind in KINDS}
    works, heads, files = [], ("", "h1", "h2"), ("p", "q", "r")
    for i in range(rng.randint(0, 6)):
        attempts = [(rng.choice(list(Role)), rng.choice(ids), rng.choice([DONE, NOT_DONE, PASS, FAIL, LOST] * 3 + [RUNNING]),
                     rng.choice(heads), "r") for _ in range(rng.randint(0, 7))]
        pr_head = rng.choice(heads)
        if rng.random() < .3:           # reviewed work, which pure chance hardly ever makes
            attempts, pr_head = [(B, ids[0], DONE, "h1"), (R, "u", PASS, "h1"), (R, "v", PASS, "h1")], "h1"
        works.append(work(
            *attempts, id=f"T-{i}", kind=rng.choice(KINDS), caps=rng.sample(["mac", "win"], rng.choice((0, 0, 1, 2))), value=rng.randint(0, 3),
            stage=rng.choice(list(Stage)[:5]), ships=rng.random() < .5, depends=("T-0",) if rng.random() < .15 else (),
            touches=tuple(rng.sample(files, rng.randint(0, 2))), changed=tuple(rng.sample(files, rng.randint(0, 1))),
            min_score=rng.choice((0, 0, 35, 50)), replans=rng.randint(0, 1), owner_stop=rng.random() < .1,
            needs_owner="?" if rng.random() < .1 else "", pr_head=pr_head, pr_mergeable=rng.choice((True, False, None)),
            pr_checks=rng.choice(("pass", "pass", "fail", "pending", "none")),
            merged=rng.random() < .2, released=rng.random() < .1, channel_back=rng.random() < .3))
    rules = {w.id: rng.choice((RULE, DUAL, ReviewRule("high", 1, 58, caps=frozenset({"mac"})))) for w in works}
    return works, seats, rules, {"T-0"} if rng.random() < .5 else set(), rng.randint(0, 5), {m: rng.randint(0, 3) for m in MACHINES}


class RandomFacts(unittest.TestCase):
    def test_2000_random_rounds(self):
        rng, seen, filled, merges, needed, downgrades = random.Random(5337), set(), 0, 0, 0, 0
        for n in range(2000):
            works, seats, rules, finished, limit, rooms = random_facts(rng)
            steps = plan_round(works, seats, rules, finished=finished, limit=limit, rooms=rooms)
            self.assertEqual(steps, plan_round(works[::-1], {k: v[::-1] for k, v in seats.items()}, rules, finished=finished, limit=limit, rooms=rooms), n)
            by_id, seat_by_id, used = {w.id: w for w in works}, {(k, s.id): s for k, v in seats.items() for s in v}, []
            self.assertEqual(sorted(s.work for s in steps), sorted(by_id), n)
            started, waiting, out = [], [], set()
            for s in steps:
                seen.add(s.do or s.hold)
                w = by_id[s.work]
                self.assertTrue(s.why, n)
                if s.hold:
                    self.assertIsInstance(s.hold, Hold, n)
                    if w.stage in IN_FLIGHT and "改到同一处" in s.why:        # started work never waits for new work that is only next in line
                        ahead = by_id[re.search(r"和 (\S+) 改到同一处", s.why)[1]]
                        self.assertTrue(ahead.stage in IN_FLIGHT or ahead.id in out or RUNNING in [a.outcome for a in ahead.attempts], n)
                    waiting += [w] if w.stage is Stage.READY and "改到同一处" in s.why else []
                    continue
                self.assertFalse(w.owner_stop or w.needs_owner or set(w.depends) - finished, n)
                self.assertNotIn(RUNNING, [a.outcome for a in w.attempts], n)
                if s.do == "merge":
                    self.assertEqual(w.pr_checks, "pass", n)
                    merges += 1
                if w.pr_checks == "fail" and w.pr_head:
                    self.assertNotEqual(s.do, "start_review", n)
                if s.do in ("merge", "finish"):
                    self.assertEqual(s.seat, "", n)
                    continue
                used.append(s.seat)
                out.add(w.id)
                role = {"start_build": B, "start_review": R, "start_plan": P, "release": REL}[s.do]
                chosen = seat_by_id[w.kind, s.seat]             # it really is on the list of this kind
                self.assertTrue(_able(chosen, role), n)
                self.assertTrue(role is REL or REL not in chosen.roles or role in chosen.roles, n)
                self.assertTrue(role is P or w.caps <= chosen.caps, n)
                if role is P and "trusted" in w.caps:
                    self.assertIn("trusted", chosen.caps, n)
                if chosen.score < LINES[w.kind][0]:
                    self.assertIn("没有够格的，降档派给", s.why, n)
                    downgrades += 1
                needed += bool(w.caps) and role is not P
                if s.do == "start_review":
                    self.assertNotIn(s.seat, [a.seat for a in w.attempts if a.role is B], n)
                    self.assertLessEqual(rules[w.id].caps, chosen.caps, n)
                if s.do == "start_build":
                    if not w.pr_head:
                        self.assertFalse([o for o in started if _own(w) & _own(o)], n)
                        if w.stage is Stage.READY:              # nothing worth less slips in before one that waits for the same files
                            self.assertFalse([o for o in waiting if _own(w) & _own(o)], n)
                    started.append(w)
            self.assertLessEqual(len(used), limit, n)
            for s in seat_by_id.values():
                self.assertLessEqual(used.count(s.id), s.free, n)
            machine = {s.id: s.machine for s in seat_by_id.values()}
            for m, room in rooms.items():
                taken = sum(machine[i] == m for i in used)
                self.assertLessEqual(taken, room, n)
                filled += 0 < taken == room
        self.assertGreater(filled, 100)     # the limit really was reached, not just never tested
        self.assertGreater(merges, 100)
        self.assertGreater(needed, 100)
        self.assertGreater(downgrades, 0)
        self.assertEqual(seen, {*Hold, "start_build", "start_review", "start_plan", "merge", "release", "finish"})


    def test_work_that_was_only_ever_lost_is_never_replanned(self):
        rng, held, sent = random.Random(5374), 0, 0
        for n in range(3000):
            attempts, head = [], ""
            for i in range(rng.randint(1, 12)):
                role = rng.choice((B, B, R, P, REL)) if head else B
                if role is P or rng.random() < .7:
                    attempts.append((role, rng.choice("abc"), LOST, rng.choice(("", head)), "断了"))
                else:
                    head = f"h{i}" if role is B else head
                    attempts.append((role, rng.choice("abc"), PASS if role is R else DONE, head))
            w = work(*attempts, kind=rng.choice(KINDS), pr_head=head, channel_back=rng.random() < .5, replans=rng.randint(0, 1),
                     pr_mergeable=rng.choice((True, False, None)), pr_checks=rng.choice(("pass", "pending", "none")),
                     merged=rng.random() < .2, ships=rng.random() < .5)
            s = step(w, [seat(i, *Role, score=LINES[w.kind][0], cost=rng.choice((1, 2)), family="fam-" + f) for i, f in zip("abcde", "abcab")], ReviewRule("low", 1, 35))
            self.assertNotEqual(s.do, "start_plan", n)
            self.assertIsNot(s.hold, Hold.KEEPS_FAILING, n)
            self.assertEqual(s.carry, (), n)
            # every seat here is on the lowest line, so one tier up would find nobody
            self.assertTrue(s.do or s.hold is Hold.DEPENDS or "渠道连续出错" in s.why or "跑完再合并" in s.why, (n, s.why))
            held += "渠道连续出错" in s.why
            sent += bool(s.seat)
        self.assertGreater(held, 100)
        self.assertGreater(sent, 100)


class GoalRework(unittest.TestCase):
    def _stuck(self):
        return work((P, "plan", DONE, "", "旧做法"), (B, "a", DONE, "h1"), (R, "q", PASS, "h1"), (R, "q2", FAIL, "h1", "一"),
                    (B, "b", DONE, "h2"), (R, "q", PASS, "h2"), (R, "q2", FAIL, "h2", "二"), replans=1)

    def test_rework_resets_failures_and_hands_new_approach_with_old_reasons(self):
        w = self._stuck()
        stuck = step(w, SEATS)
        self.assertEqual((stuck.hold, stuck.cause), (Hold.KEEPS_FAILING, "build_failures"))
        self.assertEqual(stuck.carry, ("一", "二"))
        lead = Attempt(len(w.attempts) + 1, P, "lead", "lead", DONE, "", "新做法：先收窄甲；怎么拆：不拆；先验：乙")
        rw = replace(w, replans=2, attempts=w.attempts + (lead,))
        self.assertEqual(reworks(rw), 1)
        got = step(rw, SEATS)
        self.assertEqual((got.do, got.why), ("start_build", "按新做法重做"))
        self.assertEqual(got.carry, ("一", "二"))
        # One new failure adds to the carried reasons; two new failures stop again.
        one = replace(rw, attempts=rw.attempts + (Attempt(20, B, "a", "f", DONE, "h3"), Attempt(21, R, "q", "f", FAIL, "h3", "三")))
        got = step(one, SEATS)
        self.assertEqual(got.do, "start_build")
        self.assertEqual(got.carry, ("一", "二", "三"))
        two = replace(one, attempts=one.attempts + (Attempt(22, B, "b", "f", DONE, "h4"), Attempt(23, R, "q", "f", FAIL, "h4", "四")))
        stuck = step(two, SEATS)
        self.assertEqual((stuck.hold, stuck.cause, stuck.carry), (Hold.KEEPS_FAILING, "build_failures", ("三", "四")))
        self.assertEqual(reworks(two), 1)

    def test_the_same_problem_three_times_stops_whatever_the_approach(self):
        """BE-07：同一个问题打回三次就停，换做法不清零；每次问题都不一样的不算。"""
        def told(*same):
            w = work((B, "a", DONE, "h1"), (R, "q", FAIL, "h1", "黑屏"), (B, "a", DONE, "h2"), (R, "q", FAIL, "h2", "还黑屏"),
                     (P, "lead", DONE, "", "新做法"), (B, "a", DONE, "h3"), (R, "q", FAIL, "h3", "仍黑屏"), (R, "q2", FAIL, "h3", "仍黑屏"), pr_head="h3")
            return replace(w, attempts=tuple(replace(a, same_as=dict(same).get(a.id, 0)) for a in w.attempts))
        self.assertEqual(step(told(), SEATS).do, "start_build")
        self.assertEqual(step(told((7, 2)), SEATS).do, "start_build")                       # twice
        self.assertEqual(step(told((7, 2), (8, 7)), SEATS).do, "start_build")               # two reviewers, one commit
        s = step(told((4, 2), (7, 4)), SEATS)                                               # a chain counts as one problem
        self.assertEqual((s.hold, s.cause, s.carry), (Hold.KEEPS_FAILING, "same_problem", ("黑屏", "还黑屏", "仍黑屏")))

    def test_step_failure_carries_every_missed_reason_and_structured_cause(self):
        w = work((B, "a", DONE, "h1"), (R, "q", NOT_DONE, "", "一"), (R, "q2", NOT_DONE, "", "二"),
                 (R, "q", NOT_DONE, "", "三"))
        got = step(w, SEATS)
        self.assertEqual((got.hold, got.cause), (Hold.KEEPS_FAILING, "step_failures"))
        self.assertEqual(got.carry, ("三", "二", "一"))
        self.assertIn("这一步连续 3 次没跑成", got.why)
        lead = Attempt(len(w.attempts) + 1, P, "lead", "lead", DONE, "", "新做法：甲；怎么拆：乙；先验：丙")
        rw = replace(w, replans=1, attempts=w.attempts + (lead,))
        got = step(rw, SEATS)
        self.assertEqual((got.do, got.why), ("start_build", "按新做法重做"))
        self.assertEqual(got.carry, ("三", "二", "一"))


class DrivenToTheEnd(unittest.TestCase):
    """Apply every step the way the loop would. Nothing may circle for ever or wait on a deadlock."""

    def checks_move(self, w, rng, n):
        """Between rounds the checks go on, and the ledger keeps a failure as a FAIL on that commit. Channels recover."""
        w = replace(w, channel_back=w.channel_back or rng.random() < .3)
        if w.pr_checks == "none" and w.pr_head and rng.random() < .7:       # the loop nudges them, nobody is sent
            w = replace(w, pr_checks="pending")
        if w.pr_checks == "pending" and rng.random() < .7:
            w = replace(w, pr_checks=rng.choice(("pass", "pass", "pass", "fail")))
            if w.pr_checks == "fail":
                w = replace(w, attempts=w.attempts + (Attempt(-n, R, "ci", "", FAIL, w.pr_head, "合并前的检查没过"),))
        return w

    def advance(self, w, s, rng, n, seats):
        if s.do == "finish":
            return replace(w, stage=Stage.DONE)
        if s.do == "merge":
            return replace(w, merged=True, stage=Stage.RELEASE) if rng.random() < .8 else replace(w, pr_mergeable=False)
        role = {"start_build": B, "start_review": R, "start_plan": P, "release": REL}[s.do]
        if rng.random() < .3:
            return replace(w, attempts=w.attempts + (Attempt(n, role, s.seat, "f", LOST, "", "断了"),), channel_back=False)
        good = {B: DONE, R: PASS, P: DONE, REL: DONE}[role]
        outcome = good if rng.random() < .6 else NOT_DONE
        if role is R and outcome is NOT_DONE and rng.random() < .7:
            outcome = FAIL
        head, change = w.pr_head, {}
        if role is B:
            change = {"stage": Stage.BUILD}
            if outcome is DONE and w.kind == "engineering":
                head = w.pr_head if w.pr_head and rng.random() < .2 else f"h{n}"
                change = {"stage": Stage.REVIEW, "pr_head": head, "pr_mergeable": w.pr_mergeable if head == w.pr_head else None,
                          "pr_checks": w.pr_checks if head == w.pr_head else rng.choice(("pending", "pending", "pending", "none"))}
        if outcome is DONE and role is P:
            change = {"replans": w.replans + 1}
        if outcome is DONE and role is REL:
            change = {"released": True}
        rating = next(candidate.score for candidate in seats if candidate.id == s.seat)
        return replace(w, attempts=w.attempts + (Attempt(n, role, s.seat, "f", outcome, head, "没成", rating),), **change)

    def test_all_work_ends(self):
        for seed in range(300):
            rng, n, ended = random.Random(seed), 0, {}
            seats = [seat(i, *roles, score=80) for i, roles in (("a", (B, R)), ("b", (B, R)), ("c", (R,)), ("d", (R,)), ("e", (R,)), ("p", (P,)), ("r", (REL,)))]
            open_ = {f"T-{i}": work(id=f"T-{i}", kind=rng.choice(("engineering", "docs")), value=rng.randint(0, 2), ships=rng.random() < .5,
                                    touches=(rng.choice("xyz"),)) for i in range(5)}
            for _ in range(300):
                open_ = {i: self.checks_move(w, rng, n) for i, w in open_.items()}
                acted = any(w.pr_checks == "pending" or w.pr_checks == "none" and w.pr_head for w in open_.values())
                rules = {i: RULE for i in open_}
                for s in plan_round(list(open_.values()), {"engineering": seats, "docs": seats}, rules, finished=set(ended), limit=3, rooms={"mac1": 2}):
                    n += 1
                    acted = acted or "渠道连续出错" in s.why        # it will recover, see checks_move
                    if s.do:
                        acted = True
                        open_[s.work] = self.advance(open_[s.work], s, rng, n, seats)
                    if s.do == "finish" or s.hold is Hold.KEEPS_FAILING:    # the goal layer takes a stuck one away
                        ended[s.work] = open_.pop(s.work)
                        acted = True
                if not open_:
                    break
                self.assertTrue(acted, f"seed {seed}: everything waits")
            self.assertFalse(open_, f"seed {seed}: still going after 300 rounds")


if __name__ == "__main__":
    unittest.main()
