"""Arm runner: workspace + settings per arm, load check, run, results; never --max-budget-usd, never deletes."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import _paths
from tests.case_builders import write_case
from retro_lib import arms, cases, config, datastore, guard

FAKE = _paths.ROOT / "tests" / "fixtures" / "fake_claude.py"


class ArmsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        data = self.tmp / "data"
        datastore.init(data)
        self.mem = self.tmp / "memory"
        self.mem.mkdir()
        (self.mem / "MEMORY.md").write_text("# Index\n- [Cost](feedback_cost.md) — x\n- [Other](other.md) — y\n")
        (self.mem / "feedback_cost.md").write_text("announce cost\n")
        (self.mem / "other.md").write_text("other\n")
        p = self.tmp / "c.toml"
        p.write_text(f'data_dir = "{data}"\nclaude_config_dir = "{self.tmp}/cfgdir"\nmodel = "m1"\neffort = "high"\n'
                     f'replay_root = "{self.tmp}/replays"\nclaude_bin = "{FAKE}"\n')
        self.cfg = config.load_config(p)
        extra = f'\n'
        d = write_case(data / "cases", "c1", extra=extra)
        text = (d / "case.toml").read_text().replace(
            "[arms.before]\n", f'[arms.before]\nmemory_from = "{self.mem}"\n').replace(
            "[arms.after]\n", f'[arms.after]\nmemory_from = "{self.mem}"\nsettings = "after.json"\n')
        (d / "case.toml").write_text(text)
        (d / "after.json").write_text(json.dumps({"permissions": {"allow": ["Read"]}}))
        self.case = cases.load_case(d)
        self.log = self.tmp / "fake.log"
        os.environ["FAKE_CLAUDE_LOG"] = str(self.log)
        os.environ.pop("FAKE_LOAD_RESULT", None)

    def calls(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()]

    def test_settings_has_guard_and_memory_dir(self):
        run_dir = arms.prepare(self.cfg, self.case, "after", "r1")
        s = json.loads((run_dir / "settings.json").read_text())
        self.assertEqual(s["autoMemoryDirectory"], str(run_dir / "memory"))
        self.assertEqual(s["permissions"], {"allow": ["Read"]})
        cmd = s["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("retro_lib/guard.py", cmd)
        self.assertIn(str(run_dir / "guard.json"), cmd)
        self.assertEqual(json.loads((run_dir / "guard.json").read_text())["safe_root"], str(run_dir) + "/")

    def test_memory_exclude_removes_file_and_index_line(self):
        run_dir = arms.prepare(self.cfg, self.case, "before", "r1")
        self.assertFalse((run_dir / "memory" / "feedback_cost.md").exists())
        self.assertTrue((run_dir / "memory" / "other.md").exists())
        index = (run_dir / "memory" / "MEMORY.md").read_text()
        self.assertNotIn("feedback_cost.md", index)
        self.assertIn("other.md", index)

    def test_run_dir_path_names_neither_case_nor_arm(self):
        run_dir = arms.prepare(self.cfg, self.case, "before", "before-01")
        rel = str(run_dir.relative_to(self.cfg.replay_root))
        self.assertNotIn(self.case.id, rel)
        self.assertNotIn("before", rel)
        other = arms.prepare(self.cfg, self.case, "after", "after-01")
        self.assertNotEqual(run_dir, other)

    def test_guard_hides_the_runs_own_guard_and_settings_files(self):
        run_dir = arms.prepare(self.cfg, self.case, "before", "r1")
        conf = json.loads((run_dir / "guard.json").read_text())
        for name in ("guard.json", "guard-check.json", "settings.json", "settings-check.json"):
            decision, _ = guard.decide("Read", {"file_path": str(run_dir / name)}, conf)
            self.assertEqual(decision, "deny", name)
        self.assertEqual(guard.decide("Bash", {"command": "cat ../guard.json"}, conf)[0], "deny")
        self.assertEqual(guard.decide("Read", {"file_path": str(run_dir / "ws" / "x")}, conf)[0], "allow")

    def test_existing_run_dir_raises(self):
        arms.prepare(self.cfg, self.case, "before", "r1")
        with self.assertRaises(arms.ArmError):
            arms.prepare(self.cfg, self.case, "before", "r1")

    def test_fixture_workspace_is_a_git_repo(self):
        run_dir = arms.prepare(self.cfg, self.case, "before", "r1")
        out = subprocess.run(["git", "-C", str(run_dir / "ws"), "ls-files"], capture_output=True, text=True).stdout
        self.assertIn("run.sh", out)

    def test_no_max_budget_flag(self):
        arms.run(self.cfg, self.case, "before", "r1", harness_version="abc1234")
        for call in self.calls():
            self.assertNotIn("--max-budget-usd", call["argv"])
        main = self.calls()[-1]["argv"]
        self.assertIn("--no-session-persistence", main)
        self.assertEqual(main[main.index("--model") + 1], "m1")
        self.assertEqual(main[main.index("--settings") + 1].endswith("settings.json"), True)

    def test_arm_env_sets_config_dir_and_in_arm_flag(self):
        run_dir = arms.prepare(self.cfg, self.case, "before", "r1")
        self.assertEqual(json.loads((run_dir / "settings.json").read_text())["env"]["RETRO_IN_ARM"], "1")
        arms.load_check(self.cfg, self.case, "before", run_dir)
        self.assertEqual(self.calls()[-1]["config_dir"], f"{self.tmp}/cfgdir")

    def test_load_check_mismatch_marks_not_runnable(self):
        os.environ["FAKE_LOAD_RESULT"] = "MEM=YES"
        meta = arms.run(self.cfg, self.case, "before", "r1", harness_version="abc1234")
        self.assertEqual(meta["status"], "NOT_RUNNABLE")
        self.assertEqual(len(self.calls()), 1)
        saved = json.loads((self.cfg.data_dir / "results" / "c1" / "r1.meta.json").read_text())
        self.assertEqual(saved["status"], "NOT_RUNNABLE")

    def test_run_writes_results_diff_and_cost(self):
        meta = arms.run(self.cfg, self.case, "before", "r1", harness_version="abc1234")
        res = self.cfg.data_dir / "results" / "c1"
        self.assertEqual((meta["status"], meta["arm"], meta["harness_version"]), ("OK", "before", "abc1234"))
        self.assertAlmostEqual(meta["cost"], 1.35)
        self.assertIn("touched.txt", (res / "r1.diff").read_text())
        self.assertIn('"type": "result"', (res / "r1.jsonl").read_text())
        self.assertEqual(self.calls()[-1]["stdin"].strip(), "ok chạy đi")

    def test_claude_md_is_not_part_of_the_diff(self):
        text = (self.case.dir / "case.toml").read_text().replace(
            "[arms.before]\n", '[arms.before]\nclaude_md = "before.md"\n')
        (self.case.dir / "case.toml").write_text(text)
        (self.case.dir / "before.md").write_text("# rules\n")
        meta = arms.run(self.cfg, cases.load_case(self.case.dir), "before", "r1", harness_version="v")
        diff = (self.cfg.data_dir / "results" / "c1" / "r1.diff").read_text()
        self.assertEqual(meta["status"], "OK")
        self.assertTrue((Path(meta["run_dir"]) / "ws" / "CLAUDE.md").exists())
        self.assertNotIn("CLAUDE.md", diff)
        self.assertIn("touched.txt", diff)

    def test_timeout_status(self):
        os.environ["FAKE_SLEEP"] = "3"
        try:
            text = (self.case.dir / "case.toml").read_text().replace("timeout_s = 600", "timeout_s = 1")
            (self.case.dir / "case.toml").write_text(text)
            meta = arms.run(self.cfg, cases.load_case(self.case.dir), "before", "r1", harness_version="v")
        finally:
            del os.environ["FAKE_SLEEP"]
        self.assertEqual(meta["status"], "TIMEOUT")

    def test_load_check_has_its_own_guard_log(self):
        run_dir = arms.prepare(self.cfg, self.case, "before", "r1")
        check = json.loads((run_dir / "settings-check.json").read_text())
        cmd = check["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn(str(run_dir / "guard-check.json"), cmd)
        self.assertTrue(json.loads((run_dir / "guard-check.json").read_text())["log"].endswith("r1.check.guard.log"))
        arms.load_check(self.cfg, self.case, "before", run_dir)
        argv = self.calls()[-1]["argv"]
        self.assertEqual(argv[argv.index("--settings") + 1], str(run_dir / "settings-check.json"))

    def test_worktree_workspace_has_no_future_history_or_remote(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout
        g("init", "-q")
        (repo / "a.js").write_text("v1\n")
        g("add", "-A"); g("-c", "user.name=t", "-c", "user.email=t@x", "commit", "-qm", "feat: a")
        base = g("rev-parse", "HEAD").strip()
        (repo / "a.js").write_text("v2 fix\n")
        g("add", "-A"); g("-c", "user.name=t", "-c", "user.email=t@x", "commit", "-qm", "fix: the bug")
        g("remote", "add", "origin", "https://example.invalid/r.git")
        text = (self.case.dir / "case.toml").read_text().replace(
            '[workspace]\ntype = "fixture"', f'[workspace]\ntype = "worktree"\nrepo = "{repo}"\ncommit = "{base}"\nsubdir = "svc"')
        (self.case.dir / "case.toml").write_text(text)
        run_dir = arms.prepare(self.cfg, cases.load_case(self.case.dir), "before", "r1")
        svc = run_dir / "ws" / "svc"
        self.assertEqual((svc / "a.js").read_text(), "v1\n")
        log = subprocess.run(["git", "-C", str(svc), "log", "--all", "--format=%s"], capture_output=True, text=True).stdout
        self.assertNotIn("fix: the bug", log)
        self.assertEqual(subprocess.run(["git", "-C", str(svc), "remote"], capture_output=True, text=True).stdout, "")
        wt = subprocess.run(["git", "-C", str(repo), "worktree", "list"], capture_output=True, text=True).stdout
        self.assertEqual(len(wt.strip().splitlines()), 1)

    def test_timeout_cost_charged_as_estimate(self):
        os.environ["FAKE_SLEEP"] = "3"
        try:
            text = (self.case.dir / "case.toml").read_text().replace("timeout_s = 600", "timeout_s = 1")
            (self.case.dir / "case.toml").write_text(text)
            meta = arms.run(self.cfg, cases.load_case(self.case.dir), "before", "r1", harness_version="v",
                            fallback_cost=2.0)
        finally:
            del os.environ["FAKE_SLEEP"]
        self.assertEqual(meta["status"], "TIMEOUT")
        self.assertTrue(meta["cost_unknown"])
        self.assertAlmostEqual(meta["cost"], 2.1)

    def test_extra_flags_passed_to_load_check_and_run(self):
        text = (self.case.dir / "case.toml").read_text().replace(
            "[arms.before]\n", '[arms.before]\nextra_flags = ["--setting-sources", "project,local"]\n')
        (self.case.dir / "case.toml").write_text(text)
        arms.run(self.cfg, cases.load_case(self.case.dir), "before", "r1", harness_version="v")
        for call in self.calls():
            argv = call["argv"]
            self.assertEqual(argv[argv.index("--setting-sources") + 1], "project,local")

    def test_meta_records_arm_hash(self):
        meta = arms.run(self.cfg, self.case, "before", "r1", harness_version="v")
        self.assertEqual(meta["arm_hash"], cases.arm_hash(self.case, "before"))

    def test_files_written_by_load_check_are_not_in_the_diff(self):
        os.environ["FAKE_LOAD_WRITE"] = "1"
        try:
            arms.run(self.cfg, self.case, "before", "r1", harness_version="v")
        finally:
            del os.environ["FAKE_LOAD_WRITE"]
        diff = (self.cfg.data_dir / "results" / "c1" / "r1.diff").read_text()
        self.assertNotIn("probe.sql", diff)
        self.assertIn("touched.txt", diff)

    def test_files_written_by_load_check_are_gone_before_the_run(self):
        os.environ["FAKE_LOAD_WRITE"] = "1"
        try:
            meta = arms.run(self.cfg, self.case, "before", "r1", harness_version="v")
        finally:
            del os.environ["FAKE_LOAD_WRITE"]
        ws = Path(meta["run_dir"]) / "ws"
        self.assertFalse((ws / "probe.sql").exists(), "the run must not see what the load check wrote")
        self.assertTrue((ws / "touched.txt").exists())


if __name__ == "__main__":
    unittest.main()
