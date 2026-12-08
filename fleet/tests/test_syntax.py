"""Every script in fleet/ parses. A comment pasted into the middle of a line left mkregistry.py broken for a day (12-06 to 12-07):
nothing imported it, so no test saw it, and the registry silently stopped being refreshed after each onboarding."""
import ast
import pathlib
import unittest

FLEET = pathlib.Path(__file__).resolve().parent.parent


class Syntax(unittest.TestCase):
    def test_every_script_parses(self):
        for f in sorted(FLEET.glob("*.py")):
            with self.subTest(f.name):
                ast.parse(f.read_text(encoding="utf-8"), filename=f.name)


if __name__ == "__main__":
    unittest.main()
