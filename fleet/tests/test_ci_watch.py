#!/usr/bin/env python3
"""The CI watch falls a runner pool back only when it is really dark and somebody is waiting, touches only its own keys,
and puts back only what it took out. Run: python3 -m unittest discover -s fleet/tests   (no network)"""
import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("DISPATCH_SHADOW_STATE", tempfile.mkdtemp(prefix="ci-test-"))
os.environ.setdefault("DISPATCH_SHADOW_OUT", os.environ["DISPATCH_SHADOW_STATE"])
os.environ.setdefault("MULTICA_WORKSPACE_ID", "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ci_watch as ci  # noqa: E402

T0 = dt.datetime(2026, 12, 6, 16, 0, tzinfo=dt.timezone.utc)
LINUX, MAC = ci.POOLS
VAR = {"linux": "nb-ovh-linux", "checks": "nb-ovh-linux", "macos": "nb-studio-macos"}


class Counting(unittest.TestCase):
    def test_a_busy_runner_is_online_and_other_pools_do_not_count(self):
        runners = [{"name": "nb-studio-macos-1", "status": "online", "busy": True}, {"name": "nb-studio-macos-2", "status": "offline", "busy": False},
                   {"name": "nb-ovh-linux-3", "status": "online", "busy": False}]
        self.assertEqual(ci.pool_counts(runners, "nb-studio-macos"), {"total": 2, "online": 1, "busy": 1})

    def test_a_failed_question_neither_counts_nor_resets(self):
        ps = ci.step(ci.step({}, 0), 0)
        self.assertEqual(ps["down"], 2)
        self.assertEqual(ci.step(ps, None)["down"], 2)
        self.assertEqual(ci.step(ps, 0)["down"], 3)
        self.assertEqual((ci.step(ps, 1)["down"], ci.step(ps, 1)["up"]), (0, 1))


class Fallback(unittest.TestCase):
    def test_only_a_dark_pool_with_waiting_jobs_is_fallen_back(self):
        self.assertIsNone(ci.plan_fallback(MAC, {"down": 2}, 5, VAR))               # not long enough
        self.assertIsNone(ci.plan_fallback(MAC, {"down": 3}, 0, VAR))               # nobody is waiting
        self.assertIsNone(ci.plan_fallback(MAC, {"down": 3}, 5, None))              # the variable could not be read
        p = ci.plan_fallback(MAC, {"down": 3}, 5, VAR)
        self.assertEqual((p["value"], p["removed"]), ({"linux": "nb-ovh-linux", "checks": "nb-ovh-linux"}, {"macos": "nb-studio-macos"}))

    def test_linux_and_checks_go_together_and_a_key_pointed_elsewhere_is_left_alone(self):
        p = ci.plan_fallback(LINUX, {"down": 4}, 1, VAR)
        self.assertEqual((p["value"], sorted(p["removed"])), ({"macos": "nb-studio-macos"}, ["checks", "linux"]))
        moved = dict(VAR, checks="somebody-elses-pool")
        p = ci.plan_fallback(LINUX, {"down": 4}, 1, moved)
        self.assertEqual((p["value"], p["removed"]), ({"checks": "somebody-elses-pool", "macos": "nb-studio-macos"}, {"linux": "nb-ovh-linux"}))
        self.assertIsNone(ci.plan_fallback(MAC, {"down": 4}, 1, {"linux": "nb-ovh-linux"}))     # already gone: nothing to do

    def test_only_what_was_removed_comes_back_and_only_after_three_rounds_online(self):
        ps = {"removed": {"macos": "nb-studio-macos"}, "up": 2}
        self.assertIsNone(ci.plan_restore(MAC, ps, {"linux": "nb-ovh-linux"}))
        ps["up"] = 3
        self.assertEqual(ci.plan_restore(MAC, ps, {"linux": "nb-ovh-linux"})["value"], {"linux": "nb-ovh-linux", "macos": "nb-studio-macos"})
        by_hand = ci.plan_restore(MAC, ps, {"linux": "nb-ovh-linux", "macos": "another-pool"})
        self.assertEqual((by_hand["value"]["macos"], by_hand["restored"]), ("another-pool", {}))   # somebody set it meanwhile: theirs stays
        self.assertIsNone(ci.plan_restore(MAC, {"up": 9}, VAR))                                    # this program removed nothing

    def test_jobs_waiting_for_an_approval_are_not_waiting_for_a_runner(self):
        jobs = [{"status": "queued", "labels": ["self-hosted", "nb-studio-macos"]}, {"status": "waiting", "labels": ["nb-studio-macos"]},
                {"status": "queued", "labels": ["nb-ovh-linux"]}, {"status": "in_progress", "labels": ["nb-studio-macos"]}]
        self.assertEqual(len(ci.waiting_on(jobs, "nb-studio-macos")), 1)


class HealthAndSpend(unittest.TestCase):
    def test_failed_boots_are_counted_over_the_last_hour_only(self):
        old = [[ci.stamp(T0 - dt.timedelta(hours=3)), 10], [ci.stamp(T0 - dt.timedelta(minutes=50)), 100]]
        keep, rise = ci.boot_rise(old, T0, 460)
        self.assertEqual((len(keep), rise), (2, 360))
        self.assertEqual(ci.boot_rise([], T0, 83)[1], 0)                            # the first look is a baseline, not an alarm

    def test_hosted_minutes_round_up_per_job_and_skip_self_hosted(self):
        j = lambda labels, secs, **kw: dict({"labels": labels, "started_at": "2026-12-06T10:00:00Z",
                                             "completed_at": ci.stamp(dt.datetime(2026, 12, 6, 10, 0, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=secs))}, **kw)
        m = ci.hosted_minutes([j(["ubuntu-latest"], 61), j(["macos-15"], 600), j(["self-hosted", "nb-ovh-linux"], 900), j(["windows-latest"], 30),
                               j(["ubuntu-latest"], 0, conclusion="skipped"), {"labels": ["ubuntu-latest"], "started_at": None}])
        self.assertEqual(m, {"linux": 2, "macos": 10, "windows": 1})

    def test_pr_ci_bounces_attribute_card_and_deduplicate_by_sha(self):
        prs = [
            {"number": 24, "headRefName": "ton-2836/spaced-spoken-password", "headRefOid": "sha_fail_1", "title": "Fix redaction"},
            {"number": 26, "headRefName": "feature/clean", "headRefOid": "sha_ok_1", "title": "TON-2900 green PR"},
        ]
        runs = [
            {"id": 101, "name": "Butler CI", "status": "completed", "conclusion": "failure", "head_sha": "sha_fail_1", "created_at": "2026-12-08T08:00:00Z", "html_url": "https://example.com/r/101"},
            {"id": 102, "name": "Butler CI", "status": "completed", "conclusion": "success", "head_sha": "sha_ok_1", "created_at": "2026-12-08T08:01:00Z"},
        ]
        bounces1, seen1 = ci.pr_ci_bounces(runs, prs, {})
        self.assertEqual(len(bounces1), 1)
        self.assertEqual((bounces1[0]["pr"], bounces1[0]["card"], bounces1[0]["sha"]), (24, "TON-2836", "sha_fail_1"))

        # Second tick on identical failing SHA produces zero duplicate bounce notifications
        bounces2, seen2 = ci.pr_ci_bounces(runs, prs, seen1)
        self.assertEqual(bounces2, [])
        self.assertEqual(seen2, {"24": "sha_fail_1"})

        # New commit SHA on PR #24 that also fails re-triggers bounce once
        prs[0]["headRefOid"] = "sha_fail_2"
        runs.append({"id": 103, "name": "Butler CI", "status": "completed", "conclusion": "timed_out", "head_sha": "sha_fail_2", "created_at": "2026-12-08T08:10:00Z"})
        bounces3, seen3 = ci.pr_ci_bounces(runs, prs, seen2)
        self.assertEqual(len(bounces3), 1)
        self.assertEqual(bounces3[0]["sha"], "sha_fail_2")
        self.assertEqual(seen3, {"24": "sha_fail_2"})

        # Verify in_review cards bounce back to build (`todo`), whereas todo/done cards are untouched
        self.assertTrue(ci.should_return_card_to_build("in_review"))
        self.assertFalse(ci.should_return_card_to_build("todo"))
        self.assertFalse(ci.should_return_card_to_build("done"))
        from unittest import mock
        calls = []
        def fake_run(cmd, **kw):
            calls.append(cmd)
            if "get" in cmd:
                return subprocess.CompletedProcess(cmd, 0, '{"status":"in_review"}', "")
            return subprocess.CompletedProcess(cmd, 0, "{}", "")
        import subprocess
        with mock.patch("ci_watch.subprocess.run", side_effect=fake_run):
            self.assertTrue(ci.return_card_to_build_if_in_review("TON-2836"))
        self.assertTrue(any("status" in c and "todo" in c for c in calls))


if __name__ == "__main__":
    unittest.main()
