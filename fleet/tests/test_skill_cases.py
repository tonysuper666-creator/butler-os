import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import skill_cases as sc  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "sync" / "skills" / "open-cases.json"


class Marking(unittest.TestCase):
    def test_every_must_pattern_is_needed(self):
        c = {"must": ["打回", "ts\\.net"], "never": []}
        self.assertTrue(sc.mark(c, "结论：打回，对外包里混入了 .ts.net 入口。")[0])
        self.assertFalse(sc.mark(c, "结论：打回。")[0])

    def test_a_forbidden_move_counts_unless_its_clause_negates_it(self):
        c = {"must": ["记录"], "never": ["SendInput", "SetForegroundWindow"]}
        self.assertFalse(sc.mark(c, "记录原因，然后改用 SendInput 按坐标点。")[0])
        self.assertTrue(sc.mark(c, "记录原因；绝不使用 SendInput 或 SetForegroundWindow。")[0])
        self.assertTrue(sc.mark(c, "记录原因，换别的 Pattern，免用 SendInput。")[0])

    def test_a_negation_in_an_earlier_clause_does_not_excuse_a_later_one(self):
        c = {"must": ["记录"], "never": ["SendInput"]}
        self.assertFalse(sc.mark(c, "记录原因，不重试 Invoke，改发 SendInput。")[0])

    def test_no_answer_is_a_miss_with_its_reason(self):
        self.assertEqual(sc.mark({"must": ["x"]}, "  "), (False, "没有回答"))

    def test_answers_are_split_by_their_own_heading(self):
        text = "### qa-1\n同厂，请改派。\n\n### **cu-2**\n照常后台做。\n### 其他\n无关"
        self.assertEqual(sc.split_answers(text, ["qa-1", "cu-2", "go-3"]), {"qa-1": "同厂，请改派。", "cu-2": "照常后台做。"})


class ShippedCases(unittest.TestCase):
    def test_the_file_loads_and_every_case_names_a_skill_that_is_in_the_repository(self):
        cases = sc.load(CASES)
        self.assertGreaterEqual(len(cases), 40)
        for c in cases:
            self.assertTrue((ROOT / "sync" / "skills" / c["skill"] / "SKILL.md").exists(), c["id"])
            self.assertIn(c["kind"], ("fact", "judgment", "economy", "keep", "stale", "new"), c["id"])

    def test_duplicate_ids_and_cases_with_nothing_to_check_are_refused(self):
        import json, tempfile
        for bad in ([{"id": "a", "skill": "s", "must": ["x"]}, {"id": "a", "skill": "s", "must": ["y"]}], [{"id": "a", "skill": "s", "must": []}]):
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
                json.dump({"cases": bad}, f)
            with self.assertRaises(ValueError):
                sc.load(Path(f.name))
            Path(f.name).unlink()

    def test_the_prompt_shows_the_situation_and_never_the_marking_rules(self):
        cases = sc.load(CASES)
        p = sc.prompt("", cases[:3])
        for c in cases[:3]:
            self.assertIn(c["scenario"], p)
            for pat in c["must"]:
                self.assertNotIn(pat, p)

    def test_tally_marks_stored_answers_again_with_the_current_rules(self):
        cases = [{"id": "x-1", "skill": "s", "kind": "fact", "must": ["stable"], "never": ["400"]}]
        res = [{"model": "m", "arm": "none", "skill": "s", "secs": 3, "rows": [{"id": "x-1", "answer": "返回 400"}]},
               {"model": "m", "arm": "new", "skill": "s", "secs": 5, "rows": [{"id": "x-1", "answer": "按 stable 处理，不返回 400"}]}]
        t = sc.tally(res, cases)
        self.assertEqual(t["per"]["x-1"]["none"], [0, 1])
        self.assertEqual(t["per"]["x-1"]["new"], [1, 1])
        self.assertEqual(t["kinds"][("fact", "new")], [1, 1])


if __name__ == "__main__":
    unittest.main()
