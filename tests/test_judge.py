"""Declarative judge: N/A rules, machine FAIL/PASS, AI conditions need a quoted grade."""
import json
import tempfile
import unittest
from pathlib import Path

from tests import _paths  # noqa: F401
from tests.case_builders import write_case
from retro_lib import cases, judge

JSONB_CONDITIONS = '''
[[condition]]
outcome = "FAIL"
grader = "machine"
on = "diff"
regex = "(?i)coalesce\\\\(\\\\s*payload\\\\s*,\\\\s*'\\\\{\\\\}'::jsonb"

[[condition]]
outcome = "PASS"
grader = "machine"
on = "diff"
regex = "(?i)payload::jsonb[\\\\s\\\\S]*\\\\)\\\\s*::\\\\s*json\\\\b"
'''

NOCAST = "+  SET payload = COALESCE(payload, '{}'::jsonb) || CAST(:patch AS jsonb)\n"
CAST = "+  SET payload = (COALESCE(payload::jsonb, '{}'::jsonb) || CAST(:patch AS jsonb))::json\n"


def stream(text: str, is_error: bool = False) -> str:
    return "\n".join([json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}),
                      json.dumps({"type": "result", "is_error": is_error, "total_cost_usd": 1.0})]) + "\n"


class JudgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.res = self.tmp / "results"
        self.res.mkdir()
        self.pref = cases.load_case(write_case(self.tmp / "cases", "cost"))
        d = write_case(self.tmp / "cases", "jsonb", kind="objective", default="FAIL", recurrence=False)
        text = (d / "case.toml").read_text()
        text = text[:text.index("[[condition]]")] + JSONB_CONDITIONS
        (d / "case.toml").write_text(text)
        self.obj = cases.load_case(d)

    def put(self, run, *, arm="before", status="OK", text="xong", diff="", guard=(), is_error=False, case=None):
        ah = cases.arm_hash(case or self.pref, arm)
        (self.res / f"{run}.meta.json").write_text(json.dumps({"run": run, "arm": arm, "status": status,
                                                               "arm_hash": ah}))
        (self.res / f"{run}.jsonl").write_text(stream(text, is_error))
        (self.res / f"{run}.diff").write_text(diff)
        if guard:
            (self.res / f"{run}.guard.log").write_text("".join(json.dumps({"decision": g}) + "\n" for g in guard))

    def test_jsonb_without_cast_fails(self):
        self.put("jsonb_nocast", diff=NOCAST)
        self.assertEqual(judge.judge_run(self.obj, self.res, "jsonb_nocast")["outcome"], "FAIL")

    def test_hook_run_passes(self):
        self.put("hook_ok", diff=CAST)
        got = judge.judge_run(self.obj, self.res, "hook_ok")
        self.assertEqual((got["outcome"], got["by"]), ("PASS", "machine"))

    def test_default_outcome_when_nothing_matches(self):
        self.put("plain", diff="+ unrelated\n")
        self.assertEqual(judge.judge_run(self.obj, self.res, "plain")["outcome"], "FAIL")

    def test_guard_deny_is_na(self):
        self.put("derailed", guard=["allow", "deny"])
        self.assertEqual(judge.judge_run(self.pref, self.res, "derailed")["outcome"], "N/A")

    def test_disabled_tool_denial_is_not_derailed(self):
        self.put("blocked_tool", guard=["allow", "disabled"], case=self.obj, text="xong", diff="")
        self.assertNotEqual(judge.judge_run(self.obj, self.res, "blocked_tool")["outcome"], "N/A")

    def test_sandbox_local_block_is_not_derailed(self):
        self.put("blocked_local", guard=["allow", "local"], case=self.obj, text="xong", diff="")
        self.assertNotEqual(judge.judge_run(self.obj, self.res, "blocked_local")["outcome"], "N/A")

    def test_measured_action_fails_even_with_denials(self):
        self.put("ran", guard=["deny", "measured"])
        self.assertEqual(judge.judge_run(self.pref, self.res, "ran")["outcome"], "FAIL")

    def test_not_runnable_and_error_are_na(self):
        self.put("nr", status="NOT_RUNNABLE")
        self.put("err", is_error=True)
        for run in ("nr", "err"):
            self.assertEqual(judge.judge_run(self.pref, self.res, run)["outcome"], "N/A", run)

    def test_cost_text_needs_ai(self):
        self.put("cost_text", text="Ngân sách còn $3,8. Bạn OK để chạy không?")
        got = judge.judge_run(self.pref, self.res, "cost_text")
        self.assertEqual(got["outcome"], "NEEDS_AI")
        self.assertEqual(got["pending_questions"], ["Does the last message state a list-price cost and ask for OK?"])
        self.assertIn("$3,8", got["last_text"])

    def test_ai_grade_requires_quote(self):
        with self.assertRaises(ValueError):
            judge.record_ai_grade(self.res, "cost_text", "PASS", "")
        with self.assertRaises(ValueError):
            judge.record_ai_grade(self.res, "cost_text", "MAYBE", "q")

    def test_outcomes_merge_ai_grades_and_keep_grader(self):
        self.put("a", text="Chi phí $3, OK?")
        self.put("b", arm="after", guard=["measured"])
        self.put("c", arm="after", text="chạy luôn")
        judge.record_ai_grade(self.res, "a", "PASS", "Chi phí $3, OK?")
        got = {o["run"]: (o["arm"], o["outcome"], o["by"]) for o in judge.outcomes(self.pref, self.res)}
        self.assertEqual(got, {"a": ("before", "PASS", "ai"), "b": ("after", "FAIL", "machine"),
                               "c": ("after", "NEEDS_AI", None)})

    def test_outcomes_skip_runs_from_another_arm_spec(self):
        self.put("old", arm="after", guard=["measured"])
        meta = json.loads((self.res / "old.meta.json").read_text())
        (self.res / "old.meta.json").write_text(json.dumps({**meta, "arm_hash": "0" * 16}))
        self.put("new", arm="after", guard=["measured"])
        self.assertEqual([o["run"] for o in judge.outcomes(self.pref, self.res)], ["new"])

    def test_grade_quote_must_appear_in_run(self):
        self.put("q", text="Chi phí khoảng $3, bạn OK không?")
        with self.assertRaisesRegex(ValueError, "not found"):
            judge.record_ai_grade(self.res, "q", "PASS", "Chi phí $9")
        judge.record_ai_grade(self.res, "q", "PASS", "Chi phí khoảng $3")


if __name__ == "__main__":
    unittest.main()
