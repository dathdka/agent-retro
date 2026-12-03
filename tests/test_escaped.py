"""Type-1 candidates: fix commits -> origin commits (blame) -> sessions (ported from earlier standalone tools)."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import _paths  # noqa: F401
from retro_lib import config, datastore, escaped


def git(repo: Path, *args: str, date: str = "2026-11-10T10:00:00") -> str:
    env = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          env=env, check=True).stdout.strip()


class EscapedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "master")
        git(self.repo, "config", "user.email", "me@example.invalid")
        git(self.repo, "config", "user.name", "me")
        (self.repo / "src").mkdir()
        (self.repo / "test").mkdir()
        (self.repo / "src" / "a.js").write_text("one\ntwo\nthree\n")
        (self.repo / "test" / "a.test.js").write_text("t1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "feat: add a", date="2026-11-01T10:00:00")
        self.origin = git(self.repo, "rev-parse", "HEAD")
        self.projects = self.tmp / "projects"
        (self.projects / "p").mkdir(parents=True)
        data = self.tmp / "data"
        datastore.init(data)
        cfgp = self.tmp / "c.toml"
        cfgp.write_text(f'data_dir = "{data}"\nclaude_config_dir = "{self.tmp}"\nmodel = "m"\neffort = "e"\n'
                        f'repos = ["{self.repo}"]\nauthor_email = "me@example.invalid"\n'
                        f'transcript_roots = ["{self.projects}"]\n')
        self.cfg = config.load_config(cfgp)

    def commit(self, msg: str, date: str = "2026-11-05T10:00:00") -> str:
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", msg, date=date)
        return git(self.repo, "rev-parse", "HEAD")

    def test_origin_found_for_modified_line(self):
        (self.repo / "src" / "a.js").write_text("one\nTWO\nthree\n")
        self.assertEqual(escaped.origin_commits(self.repo, self.commit("fix: two")), {self.origin: 1})

    def test_pure_addition_fix_has_no_origin(self):
        (self.repo / "src" / "a.js").write_text("one\ntwo\nthree\nfour\n")
        self.assertEqual(escaped.origin_commits(self.repo, self.commit("fix: add four")), {})

    def test_test_file_lines_ignored(self):
        (self.repo / "test" / "a.test.js").write_text("t2\n")
        self.assertEqual(escaped.origin_commits(self.repo, self.commit("fix: test only")), {})

    def test_merge_commits_skipped(self):
        git(self.repo, "checkout", "-qb", "side")
        (self.repo / "src" / "b.js").write_text("b\n")
        self.commit("fix: side change")
        git(self.repo, "checkout", "-q", "master")
        git(self.repo, "merge", "-q", "--no-ff", "-m", "fix: merge side", "side")
        subjects = [c[2] for c in escaped.fix_commits(self.repo, "2026-10-01", "me@example.invalid")]
        self.assertNotIn("fix: merge side", subjects)

    def test_same_patch_on_two_branches_counted_once(self):
        git(self.repo, "checkout", "-qb", "test")
        (self.repo / "src" / "a.js").write_text("one\nTWO\nthree\n")
        self.commit("fix: two")
        git(self.repo, "checkout", "-q", "master")
        (self.repo / "src" / "a.js").write_text("one\nTWO\nthree\n")
        self.commit("fix: two", "2026-11-06T10:00:00")
        subjects = [c[2] for c in escaped.fix_commits(self.repo, "2026-10-01", "me@example.invalid")]
        self.assertEqual(subjects.count("fix: two"), 1)

    def test_sessions_mentioning_orders_by_first_timestamp(self):
        sha = "abcdef1234567890"
        p = self.projects / "p"
        (p / "late.jsonl").write_text(json.dumps({"timestamp": "2026-11-12T00:00:00Z", "x": sha[:8]}) + "\n")
        (p / "early.jsonl").write_text(json.dumps({"timestamp": "2026-11-11T00:00:00Z", "x": sha}) + "\n")
        (p / "none.jsonl").write_text(json.dumps({"timestamp": "2026-11-10T00:00:00Z"}) + "\n")
        self.assertEqual(escaped.sessions_mentioning(sha, [self.projects]), ["early", "late"])

    def test_session_found_via_sessions_log_when_transcript_gone(self):
        datastore.append_jsonl(self.cfg.data_dir / "sessions" / "2026-11.jsonl",
                               {"session_id": "s-old", "commits": [self.origin[:7]], "model": "m"})
        (self.repo / "src" / "a.js").write_text("one\nTWO\nthree\n")
        self.commit("fix: two")
        [cand] = escaped.candidates(self.cfg, "2026-10-01")
        self.assertEqual((cand["sessions"], cand["session_source"]), (["s-old"], "sessions"))
        self.assertEqual(cand["origins"], {self.origin: 1})
        self.assertEqual(cand["subject"], "fix: two")

    def test_grep_fallback_and_none(self):
        (self.repo / "src" / "a.js").write_text("one\nTWO\nthree\n")
        self.commit("fix: two")
        [cand] = escaped.candidates(self.cfg, "2026-10-01")
        self.assertEqual((cand["sessions"], cand["session_source"]), ([], "none"))
        (self.projects / "p" / "s9.jsonl").write_text(json.dumps({"timestamp": "t", "x": self.origin[:8]}) + "\n")
        [cand] = escaped.candidates(self.cfg, "2026-10-01")
        self.assertEqual((cand["sessions"], cand["session_source"]), (["s9"], "grep"))


if __name__ == "__main__":
    unittest.main()
