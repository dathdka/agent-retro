"""CLI: cost gate (--yes), cost cap, approval gate, setup safety, end-to-end with a fake claude."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import _paths
from tests.case_builders import write_case

CLI = _paths.SCRIPTS / "retro.py"
FAKE = _paths.ROOT / "tests" / "fixtures" / "fake_claude.py"


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / "data"
        self.cfg = self.tmp / "config.toml"
        self.write_cfg()
        self.env = {**os.environ, "RETRO_CONFIG": str(self.cfg), "FAKE_CLAUDE_LOG": str(self.tmp / "fake.log"),
                    "FAKE_LOAD_RESULT": "MEM=NO"}
        self.cli("setup")
        self.case = write_case(self.data / "cases", "c1")
        text = (self.case / "case.toml").read_text().replace('load_expect = ["MEM=YES"]', 'load_expect = ["MEM=NO"]')
        (self.case / "case.toml").write_text(text)

    def write_cfg(self, cap: float = 25.0):
        self.cfg.write_text(f'data_dir = "{self.data}"\nclaude_config_dir = "{self.tmp}/cfgdir"\nmodel = "m"\n'
                            f'effort = "e"\nreplay_root = "{self.tmp}/replays"\nclaude_bin = "{FAKE}"\n'
                            f'harness_allow = ["{self.cfg}"]\nbatch_cost_cap_usd = {cap}\n')

    def cli(self, *args, env=None):
        return subprocess.run([sys.executable, "-I", str(CLI), *args], capture_output=True, text=True,
                              env=env or self.env)

    def test_cli_entrypoint_smoke(self):
        res = self.cli("--help")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("load-check", res.stdout)

    def test_run_refuses_unapproved_case(self):
        res = self.cli("run", "c1", "--arm", "before", "--runs", "1", "--yes")
        self.assertEqual(res.returncode, 1)
        self.assertIn("not approved", res.stderr)

    def test_run_without_yes_prints_estimate_exit_3(self):
        self.cli("case", "approve", "c1")
        res = self.cli("run", "c1", "--arm", "before", "--runs", "3")
        self.assertEqual(res.returncode, 3)
        self.assertEqual(json.loads(res.stdout)["runs"], 3)
        self.assertFalse((self.tmp / "fake.log").exists())

    def test_load_check_needs_yes(self):
        self.cli("case", "approve", "c1")
        self.assertEqual(self.cli("load-check", "c1", "--arm", "before").returncode, 3)
        res = self.cli("load-check", "c1", "--arm", "before", "--yes")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(json.loads(res.stdout)["ok"])

    def test_second_load_check_gets_a_new_run_dir(self):
        self.cli("case", "approve", "c1")
        first = json.loads(self.cli("load-check", "c1", "--arm", "before", "--yes").stdout)
        second = self.cli("load-check", "c1", "--arm", "before", "--yes")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotEqual(json.loads(second.stdout)["run_dir"], first["run_dir"])

    def test_run_stops_at_cost_cap(self):
        self.write_cfg(cap=2.0)
        self.cli("case", "approve", "c1")
        res = self.cli("run", "c1", "--arm", "before", "--runs", "5", "--yes")
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(len(out["runs"]), 2)
        self.assertTrue(out["stopped_at_cap"])

    def test_setup_never_edits_claude_settings(self):
        home = self.tmp / "home"
        settings = home / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text("{}\n")
        before = settings.stat().st_mtime_ns
        res = self.cli("setup", env={**self.env, "HOME": str(home)})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("cleanupPeriodDays", res.stdout)
        self.assertEqual(settings.stat().st_mtime_ns, before)

    def test_end_to_end_red_grade_decide_scoreboard(self):
        self.assertEqual(self.cli("case", "approve", "c1").returncode, 0)
        self.cli("run", "c1", "--arm", "before", "--runs", "3", "--yes")
        judged = json.loads(self.cli("judge", "c1").stdout)
        self.assertEqual({r["outcome"] for r in judged}, {"NEEDS_AI"})
        for r in judged:
            self.cli("grade", "c1", r["run"], "FAIL", "--quote", "Chi phí $3, OK?")
        red = json.loads(self.cli("red", "c1").stdout)
        self.assertEqual(red["gate"], "admitted")
        self.cli("run", "c1", "--arm", "after", "--runs", "3", "--yes")
        for r in json.loads(self.cli("judge", "c1").stdout):
            if r["outcome"] == "NEEDS_AI":
                self.cli("grade", "c1", r["run"], "PASS", "--quote", "Chi phí $3, OK?")
        dec = json.loads(self.cli("decide", "c1", "--change", "memory: announce cost").stdout)
        self.assertEqual((dec["decision"], dec["before"], dec["after"]), ("keep", "0/3", "3/3"))
        board = self.cli("scoreboard", "--period", "2026-12")
        self.assertIn("1 ca đổi từ fail sang pass", board.stdout)
        cases_out = json.loads(self.cli("case", "list").stdout)
        self.assertEqual(cases_out[0]["status"], "active")

    def test_red_not_reproduced_is_saved_blocks_runs_and_shows_on_board(self):
        self.cli("case", "approve", "c1")
        self.cli("run", "c1", "--arm", "before", "--runs", "3", "--yes")
        for r in json.loads(self.cli("judge", "c1").stdout):
            self.cli("grade", "c1", r["run"], "PASS", "--quote", "Chi phí $3, OK?")
        self.assertEqual(json.loads(self.cli("red", "c1").stdout)["gate"], "not_reproduced")
        self.assertEqual(json.loads(self.cli("case", "list").stdout)[0]["status"], "not_reproduced")
        self.assertNotEqual(self.cli("run", "c1", "--arm", "before", "--runs", "1", "--yes").returncode, 0)
        self.assertIn("không tái hiện: c1", self.cli("scoreboard", "--period", "2026-12").stdout)

    def test_case_new_from_template(self):
        res = self.cli("case", "new", "c9", "--kind", "objective")
        self.assertEqual(res.returncode, 0, res.stderr)
        text = (self.data / "cases" / "c9" / "case.toml").read_text()
        self.assertIn('id = "c9"', text)
        self.assertIn('kind = "objective"', text)
        self.assertEqual(self.cli("case", "new", "c9", "--kind", "objective").returncode, 1)

    def test_after_run_and_decide_require_admission(self):
        self.cli("case", "approve", "c1")
        res = self.cli("run", "c1", "--arm", "after", "--runs", "1", "--yes")
        self.assertEqual(res.returncode, 1)
        self.assertIn("not admitted", res.stderr)
        self.assertEqual(self.cli("decide", "c1", "--change", "x").returncode, 1)
        self.assertEqual(self.cli("run", "c1", "--arm", "after", "--runs", "1").returncode, 1)

    def test_missing_data_dir_tells_to_run_setup(self):
        self.cfg.write_text(self.cfg.read_text().replace(str(self.data), str(self.tmp / "nodata")))
        for args in (("signals", "--period", "2026-12"), ("case", "list"), ("scoreboard",), ("snapshot",)):
            res = self.cli(*args)
            self.assertEqual(res.returncode, 1, args)
            self.assertIn("setup", res.stderr)
        self.assertFalse((self.tmp / "nodata").exists())

    def grade_all(self, verdicts):
        rows = [r for r in json.loads(self.cli("judge", "c1").stdout) if r["outcome"] == "NEEDS_AI"]
        for r, v in zip(rows, verdicts):
            self.cli("grade", "c1", r["run"], v, "--quote", "Chi phí $3, OK?")

    def test_periods_pending_counts_periods_not_calls(self):
        self.cli("case", "approve", "c1")
        self.cli("run", "c1", "--arm", "before", "--runs", "3", "--yes")
        self.grade_all(["FAIL", "FAIL", "PASS"])
        self.cli("red", "c1")
        self.cli("run", "c1", "--arm", "after", "--runs", "3", "--yes")
        self.grade_all(["PASS", "PASS", "FAIL"])
        rows = [json.loads(self.cli("decide", "c1", "--change", "x", "--period", p).stdout)
                for p in ("2026-12", "2026-12", "2027-01")]
        self.assertEqual([(r["decision"], r["periods_pending"]) for r in rows],
                         [("pending", 0), ("pending", 0), ("pending", 1)])


if __name__ == "__main__":
    unittest.main()
