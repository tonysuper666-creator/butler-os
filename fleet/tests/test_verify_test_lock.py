#!/usr/bin/env python3
"""Unit tests for tools/verify_test_lock.py (physical exam lock & anti-Guard-and-Go)."""
from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import verify_test_lock as vtl  # noqa: E402


class VerifyTestLockUnitTest(unittest.TestCase):
    def test_blocks_test_deletion_and_assertion_weakening(self):
        old_py = (
            "import unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_alpha(self):\n"
            "        self.assertEqual(1 + 1, 2)\n"
            "        self.assertTrue(True)\n"
        )
        # Deleting the file is caught
        self.assertTrue(vtl.compare_test_content("fleet/tests/test_demo.py", old_py, None))

        # Commenting out an assertion is caught
        weakened_py = (
            "import unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_alpha(self):\n"
            "        self.assertEqual(1 + 1, 2)\n"
            "        # self.assertTrue(True)\n"
        )
        issues = vtl.compare_test_content("fleet/tests/test_demo.py", old_py, weakened_py)
        self.assertEqual(len(issues), 1)
        self.assertIn("assertion count decreased", issues[0])

        # Adding more assertions passes cleanly
        stronger_py = old_py + "        self.assertNotEqual(2, 3)\n"
        self.assertEqual(vtl.compare_test_content("fleet/tests/test_demo.py", old_py, stronger_py), [])

    def test_blocks_guard_and_go_in_git_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            subprocess.run(["git", "init", "-b", "main"], cwd=tmp, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=tmp, check=True)
            subprocess.run(["git", "config", "user.name", "CI"], cwd=tmp, check=True)
            (root / "app.py").write_text("def legacy():\n    x = 1\n    y = 2\n    return x + y\n", encoding="utf-8")
            subprocess.run(["git", "add", "app.py"], cwd=tmp, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=tmp, check=True, capture_output=True)

            # Fake deletion ("Guard-and-Go": wrapping in `if False:` instead of deleting)
            (root / "app.py").write_text(
                "def legacy():\n    if False:\n        x = 1\n        y = 2\n        return x + y\n    return 3\n",
                encoding="utf-8",
            )
            ok, violations = vtl.verify_repo(root, base_ref="HEAD", require_net_deletion=["app.py"])
            self.assertFalse(ok)
            self.assertTrue(any("Guard-and-Go" in v or "net-deletion" in v for v in violations))

            # Genuine net deletion passes
            (root / "app.py").write_text("def legacy():\n    return 3\n", encoding="utf-8")
            ok2, violations2 = vtl.verify_repo(root, base_ref="HEAD", require_net_deletion=["app.py"])
            self.assertTrue(ok2, violations2)

    def test_secret_scanner_catches_pat_in_non_test_file(self):
        fake_pat = "ghp_" + ("A1b2C3d4E5" * 4)
        self.assertTrue(vtl.scan_source_for_secrets("sync/worker.py", f"TOKEN = '{fake_pat}'"))
        self.assertEqual(vtl.scan_source_for_secrets("fleet/tests/test_worker.py", f"TOKEN = '{fake_pat}'"), [])


if __name__ == "__main__":
    unittest.main()
