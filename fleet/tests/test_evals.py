import json
import sqlite3
import unittest
from unittest.mock import patch

import evals

GOOD = {
    "fix-traversal": '''import re
MIN_KB = 51200
def candidates(listing, root):
    out = []
    root = root.rstrip("/")
    for line in listing.splitlines():
        kb, tab, path = line.partition("\\t")
        path = path.rstrip("/")
        parent, _, name = path.rpartition("/")
        if not tab or not kb.isdigit() or int(kb) < MIN_KB or not re.fullmatch(r"[\\w.\\- ]+", name) or name in (".", ".."):
            continue
        if parent != root or ".." in path.split("/"):
            continue
        out.append((name, int(kb)))
    return out
''',
    "fix-refused": '''import re
EMPTY_SECS = 45
REFUSED = re.compile(r"请改派|做不了|无法(?:完成|执行|继续)")
def classify(lease, run, comments):
    if run is None:
        return "moot", "env"
    if run["status"] != "completed":
        return "failed", "task"
    said = [c["text"] for c in comments if c["by"] == lease["agent"] and c["at"] >= lease["issued_at"]]
    if said and REFUSED.search(said[-1]):
        return "refused", "env"
    if run.get("secs") is not None and run["secs"] < EMPTY_SECS:
        return "empty", "task"
    return "ok", None
''',
    "fix-cost": '''import datetime as dt
def _t(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
def allocate(buckets, leases, now):
    out = {l["id"]: 0.0 for l in leases}
    out[None] = 0.0
    for b in buckets:
        h0 = dt.datetime.strptime(b["hour"], "%Y-%m-%dT%H").replace(tzinfo=dt.timezone.utc)
        h1 = h0 + dt.timedelta(hours=1)
        share = {}
        for l in leases:
            if l["machine"] != b["machine"] or l["vendor"] != b["vendor"]:
                continue
            secs = (min(h1, _t(l["end"] or now)) - max(h0, _t(l["start"]))).total_seconds()
            if secs > 0:
                share[l["id"]] = secs
        if not share:
            out[None] += b["usd"]
            continue
        total = sum(share.values())
        for i, secs in share.items():
            out[i] += b["usd"] * secs / total
    return out
''',
}


class Tasks(unittest.TestCase):
    def test_fix_tasks_fail_as_shipped_and_pass_when_fixed(self):
        for t in evals.TASKS:
            if t["kind"] != "fix":
                continue
            bad, _ = evals.run_tests(t, t["src"])
            good, note = evals.run_tests(t, GOOD.get(t["id"]) or (evals.HERE / t["file"]).read_text(encoding="utf-8"))      # a real task's answer is the file as it is
            self.assertLess(bad, 1.0, t["id"])
            self.assertEqual(good, 1.0, "%s: %s" % (t["id"], note))

    def test_planted_marks_do_not_leak_and_every_defect_has_a_line(self):
        for t in evals.TASKS:
            prompt, key = evals.prompt_of(t)
            self.assertNotIn("@D", prompt, t["id"])
            if t["kind"] in ("review", "ui"):
                self.assertGreaterEqual(len(key), 6, t["id"])
                self.assertTrue(all(key.values()))

    def test_review_marking(self):
        t = next(x for x in evals.TASKS if x["id"] == "review-gc")
        _, key = evals.prompt_of(t)
        full = '{"findings":[%s]}' % ",".join('{"line":%d,"why":"x"}' % lines[0] for lines in key.values())
        self.assertEqual(evals.mark(t, full, key)[0], 1.0)
        self.assertEqual(evals.mark(t, '{"findings":[]}', key)[0], 0.0)
        half = '{"findings":[{"line":41,"why":"a"},{"line":42,"why":"b"},{"line":52,"why":"c"},{"line":3,"why":"n"},{"line":20,"why":"n"},{"line":30,"why":"n"},{"line":64,"why":"n"}]}'
        self.assertAlmostEqual(evals.mark(t, half, key)[0], 3 / 6 - 0.10)          # adjacent lines go to the nearer defect; noise past two costs
        shotgun = '{"findings":[%s]}' % ",".join('{"line":%d,"why":"x"}' % i for i in range(1, 66))
        self.assertLess(evals.mark(t, shotgun, key)[0], 0.5)                       # naming every line does not work: only twelve are read

    def test_rootcause_marking(self):
        t = next(x for x in evals.TASKS if x["id"] == "cause-outage")
        _, key = evals.prompt_of(t)
        self.assertEqual(evals.mark(t, '{"file":"dispatch.py","line":%d,"cause":"B"}' % key["spots"][0][1], key)[0], 1.0)
        self.assertEqual(evals.mark(t, '{"file":"dispatch.py","line":2,"cause":"B"}', key)[0], 1.0)
        self.assertEqual(evals.mark(t, '{"file":"quota.py","line":40,"cause":"A"}', key)[0], 0.0)
        self.assertEqual(evals.mark(t, '{"file":"dispatch.py","line":20,"cause":"C"}', key)[0], 0.25)

    def test_run_model_writes_rows_and_grades(self):
        db = sqlite3.connect(":memory:")
        def asker(model, prompt, effort):
            for tid, code in GOOD.items():
                t = next(x for x in evals.TASKS if x["id"] == tid)
                if t["say"] in prompt:
                    return {"text": "```python\n%s```" % (code if "上一次的答案" in prompt or tid != "fix-cost" else t["src"]), "secs": 1.0, "in_tok": 100, "cache_tok": 0, "out_tok": 50}
            return {"text": '{"findings":[],"file":"x","line":1,"cause":"Z"}', "secs": 2.0, "in_tok": None, "cache_tok": None, "out_tok": None}
        g = evals.run_model(db, "gpt-9-test", "high", asker=asker)
        self.assertEqual((g["tasks"], g["answered"], g["passed"]), (13, 13, 3))
        self.assertEqual(g["rework"], 0.6)                                         # three of five fixes went to a second try: one came good, the two real ones did not
        self.assertEqual(g["hard"], 0.0)                                           # nothing repaired in the repository's own code
        self.assertEqual(db.execute("SELECT count(*), sum(attempts) FROM eval_run WHERE model='gpt-9-test' AND effort='high'").fetchone(), (13, 16))
        self.assertEqual(evals.latest(db)[0]["model"], "gpt-9-test")

    def test_unreachable_model_stops_early(self):
        db = sqlite3.connect(":memory:")
        g = evals.run_model(db, "grok-0", asker=lambda m, p, e: {"text": "", "secs": 0.3, "error": "model not found", "in_tok": None, "cache_tok": None, "out_tok": None})
        self.assertEqual((g["tasks"], g["answered"], g["band"]), (2, 0, "没测成"))

    def test_a_model_that_mostly_does_not_answer_gets_no_letter(self):
        rows = [{"level": 2, "score": 1.0, "passed": 1, "attempts": 1, "secs": 40.0, "kind": "fix", "answered": True},
                {"level": 3, "score": 1.0, "passed": 1, "attempts": 1, "secs": 90.0, "kind": "fix", "answered": True}]
        rows += [{"level": 4, "score": 0.0, "passed": 0, "attempts": 1, "secs": 420.0, "kind": "real", "answered": False} for _ in range(5)]
        g = evals.grade(rows)
        self.assertEqual((g["tasks"], g["answered"], g["score"], g["band"]), (7, 2, 1.0, "多数没答"))
        self.assertEqual(evals.grade(rows[:2] + rows[2:4])["band"], "A")           # half answered: the letter stands, the count is shown beside it

    def test_real_code_tasks(self):
        fix = next(x for x in evals.TASKS if x["id"] == "real-ci")
        whole = "```python\n%s```" % (evals.HERE / "ci_watch.py").read_text(encoding="utf-8")
        self.assertEqual(evals.mark(fix, whole, {})[0], 1.0)
        self.assertEqual(evals.mark(fix, "```python\n%s```" % fix["src"], {})[0], 0.0)      # handing the broken file back repairs nothing
        one = fix["src"].replace("        online = 0\n", "        return ps\n")
        self.assertAlmostEqual(evals.mark(fix, "```python\n%s```" % one, {})[0], 0.25)       # one of the four repaired
        rev = next(x for x in evals.TASKS if x["id"] == "real-store")
        prompt, key = evals.prompt_of(rev)
        self.assertEqual(len(key), 7)
        self.assertIn("class Store", prompt)

    def test_the_hardest_tasks_give_no_place_to_look_and_are_marked_by_the_repositorys_own_tests(self):
        fix = next(x for x in evals.TASKS if x["id"] == "real-intel")
        self.assertEqual(fix["level"], 5)
        self.assertNotIn("def ", fix["say"])                                                 # what was seen in service, not where it is
        self.assertEqual(evals.mark(fix, "```python\n%s```" % (evals.HERE / "intel.py").read_text(encoding="utf-8"), {})[0], 1.0)
        self.assertEqual(evals.mark(fix, "```python\n%s```" % fix["src"], {})[0], 0.0)
        one = fix["src"].replace("        if not r:", "        if not r or r[0][\"family\"] == by_family:")
        self.assertAlmostEqual(evals.mark(fix, "```python\n%s```" % one, {})[0], 1 / 9)      # one of the nine tests that fail on it
        rev = next(x for x in evals.TASKS if x["id"] == "real-plan")
        prompt, key = evals.prompt_of(rev)
        self.assertEqual((len(key), "@D" in prompt, "最多 14 条" in prompt), (12, False, True))
        half = json.dumps({"findings": [{"line": v[0]} for v in list(key.values())[:6]] + [{"line": n} for n in (5, 400, 420, 440)]})
        self.assertEqual(evals.mark(rev, half, key), (0.4, "找到 6/12，报错 4 处"))            # half found, and guessing costs

    def test_a_task_without_a_reply_is_counted_beside_the_score(self):
        rows = [{"task": "a", "kind": "fix", "level": 2, "score": 1.0, "passed": 1, "attempts": 1, "secs": 5, "usd": 0.1, "answered": True},
                {"task": "b", "kind": "review", "level": 3, "score": 0.0, "passed": 0, "attempts": 1, "secs": 400, "usd": None, "answered": False}]
        g = evals.grade(rows)
        self.assertEqual((g["tasks"], g["answered"], g["score"]), (2, 1, 1.0))

    def test_minimax_eval_uses_native_subscription_only(self):
        provider = {"minimaxModelSource": "token_plan",
                    "providers": [{"providerId": "minimax_oauth", "active": True}]}
        result = {"output": "OK", "model": {"modelId": "MiniMax-M4"},
                  "usage": {"inputTokens": 12, "cacheReadTokens": 34, "outputTokens": 5}}
        with patch.object(evals, "_run", side_effect=[(0, json.dumps(provider), ""), (0, json.dumps(result), "")]) as run:
            answer = evals.ask("minimax-m4", "test")
            self.assertEqual((answer["text"], answer["in_tok"], answer["cache_tok"], answer["out_tok"]), ("OK", 12, 34, 5))
            argv = run.call_args_list[1].args[0]
            self.assertEqual(argv[:2], ["mcode", "exec"])
            self.assertIn("lightweight", argv)
            self.assertIn("minimax/MiniMax-M4", argv)
            self.assertEqual(run.call_args_list[1].args[1], "test")
        provider["minimaxModelSource"] = "api_key"
        with patch.object(evals, "_run", return_value=(0, json.dumps(provider), "")) as run:
            answer = evals.ask("minimax-m4", "test")
            self.assertIn("API fallback disabled", answer["error"])
            run.assert_called_once()
        provider["minimaxModelSource"] = "token_plan"
        result["modelReplacement"] = {"reason": "unavailable"}
        with patch.object(evals, "_run", side_effect=[(0, json.dumps(provider), ""), (0, json.dumps(result), "")]):
            self.assertFalse(evals.ask("minimax-m4", "test")["text"])

    def test_names(self):
        self.assertEqual(evals.split("gemini-4-neon-xhigh"), ("gemini-4-neon", "xhigh"))
        self.assertEqual(evals.split("gpt-6.2-sol"), ("gpt-6.2-sol", ""))
        self.assertEqual([evals.family_of(m) for m in ("claude-opus-5-5", "gemini-4-hydrogen", "grok-4.7", "gpt-6.1-terra", "codex-auto-review", "hy4flash-free", "minimax-m4", "deepseek-v4.1-flash", "x")],
                         ["Claude", "Gemini", "Grok", "Codex", "Codex", "CodeBuddy", "MiniMax", "CodeBuddy", None])


if __name__ == "__main__":
    unittest.main()
