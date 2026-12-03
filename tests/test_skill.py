"""/retro skill text stays in sync with the CLI."""
import re
import sys
import unittest

from tests import _paths

sys.path.insert(0, str(_paths.SCRIPTS))
import retro  # noqa: E402

SKILL = _paths.ROOT / "skills" / "retro" / "SKILL.md"


def subcommands() -> list[str]:
    action = next(a for a in retro.parser()._actions if a.dest == "cmd")
    return sorted(action.choices)


class SkillTest(unittest.TestCase):
    def test_skill_mentions_every_cli_subcommand(self):
        text = SKILL.read_text(encoding="utf-8")
        missing = [c for c in subcommands() if f"retro.py {c}" not in text]
        self.assertEqual(missing, [])

    def test_frontmatter_has_name_and_description(self):
        text = SKILL.read_text(encoding="utf-8")
        m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(m)
        self.assertRegex(m.group(1), r"(?m)^name: retro$")
        self.assertRegex(m.group(1), r"(?m)^description: .{40,}")

    def test_skill_states_the_hard_rules(self):
        text = SKILL.read_text(encoding="utf-8")
        for phrase in ("--yes", "No `path:line`, no finding", "Never edit the live harness", "VERIFIED", "INFERRED"):
            self.assertIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
