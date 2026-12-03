"""Case model: schema validation, rubric lock, RED gate, active-case cap."""
import tempfile
import unittest
from pathlib import Path

from tests import _paths
from tests.case_builders import write_case
from retro_lib import cases


class CasesTest(unittest.TestCase):
    def setUp(self):
        self.cases_dir = Path(tempfile.mkdtemp()) / "cases"

    def test_load_valid_case(self):
        c = cases.load_case(write_case(self.cases_dir))
        self.assertEqual((c.id, c.kind, c.status), ("c1", "preference", "draft"))
        self.assertEqual(c.arms["before"]["load_expect"], ["MEM=NO"])
        self.assertEqual([x["grader"] for x in c.conditions], ["machine", "ai"])
        self.assertEqual(c.recurrence["window_messages"], 3)

    def test_missing_condition_regex_raises(self):
        d = write_case(self.cases_dir, extra='\n[[condition]]\noutcome = "FAIL"\ngrader = "machine"\non = "diff"\n')
        with self.assertRaisesRegex(cases.CaseError, "regex"):
            cases.load_case(d)

    def test_bad_regex_and_bad_enum_raise(self):
        d = write_case(self.cases_dir, "c2", extra='\n[[condition]]\noutcome = "FAIL"\ngrader = "machine"\n'
                                                   'on = "diff"\nregex = "(unclosed"\n')
        with self.assertRaisesRegex(cases.CaseError, "regex"):
            cases.load_case(d)
        d3 = write_case(self.cases_dir, "c3", kind="weird")
        with self.assertRaisesRegex(cases.CaseError, "kind"):
            cases.load_case(d3)

    def test_missing_arm_raises(self):
        d = write_case(self.cases_dir)
        text = (d / "case.toml").read_text().replace("[arms.after]", "[arms.later]")
        (d / "case.toml").write_text(text)
        with self.assertRaisesRegex(cases.CaseError, "arms"):
            cases.load_case(d)

    def test_approve_locks_then_edit_invalidates(self):
        d = write_case(self.cases_dir)
        cases.approve(d, max_active=20)
        c = cases.load_case(d)
        self.assertEqual(c.status, "approved")
        self.assertTrue(cases.is_locked_valid(c))
        cases.set_status(d, "active")
        self.assertTrue(cases.is_locked_valid(cases.load_case(d)))
        (d / "RUBRIC.md").write_text("# Rubric\nPASS always.\n")
        self.assertFalse(cases.is_locked_valid(cases.load_case(d)))

    def test_draft_is_not_locked(self):
        self.assertFalse(cases.is_locked_valid(cases.load_case(write_case(self.cases_dir))))

    def test_red_gate(self):
        self.assertEqual(cases.red_gate(["FAIL", "FAIL", "PASS"]), "admitted")
        self.assertEqual(cases.red_gate(["PASS", "PASS", "FAIL"]), "not_reproduced")
        self.assertEqual(cases.red_gate(["FAIL", "N/A", "N/A"]), "undecided")
        self.assertEqual(cases.red_gate(["FAIL", "PASS", "N/A", "FAIL"]), "admitted")
        self.assertEqual(cases.red_gate(["FAIL", "PASS", "PASS", "FAIL"]), "not_reproduced")

    def test_cannot_exceed_max_active_cases(self):
        for i in range(2):
            cases.approve(write_case(self.cases_dir, f"a{i}"), max_active=2)
        self.assertEqual(cases.active_count(self.cases_dir), 2)
        with self.assertRaisesRegex(cases.CaseError, "max_active_cases"):
            cases.approve(write_case(self.cases_dir, "a2"), max_active=2)
        self.assertEqual(cases.load_case(self.cases_dir / "a2").status, "draft")

    def test_template_loads(self):
        import shutil
        d = self.cases_dir / "tpl"
        d.mkdir(parents=True)
        for name in ("case.toml", "RUBRIC.md"):
            shutil.copy(_paths.ROOT / "templates" / name, d)
        self.assertEqual(cases.load_case(d).status, "draft")

    def test_empty_load_expect_raises(self):
        d = write_case(self.cases_dir, "e1")
        (d / "case.toml").write_text((d / "case.toml").read_text().replace('load_expect = ["MEM=NO"]', "load_expect = []"))
        with self.assertRaisesRegex(cases.CaseError, "load_expect"):
            cases.load_case(d)

    def test_arm_hash_changes_only_with_that_arm(self):
        d = write_case(self.cases_dir, "h1")
        before, after = cases.arm_hash(cases.load_case(d), "before"), cases.arm_hash(cases.load_case(d), "after")
        (d / "case.toml").write_text((d / "case.toml").read_text().replace('load_expect = ["MEM=YES"]',
                                                                           'load_expect = ["MEM=YES2"]'))
        c = cases.load_case(d)
        self.assertEqual(cases.arm_hash(c, "before"), before)
        self.assertNotEqual(cases.arm_hash(c, "after"), after)


if __name__ == "__main__":
    unittest.main()
