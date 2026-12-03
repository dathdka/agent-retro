"""Data dir: layout, atomic writes, secret-guarded commits."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import _paths  # noqa: F401
from retro_lib import datastore


def commits(repo: Path) -> int:
    out = subprocess.run(["git", "-C", str(repo), "rev-list", "--count", "--all"], capture_output=True, text=True)
    return int(out.stdout.strip() or 0)


class DatastoreTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp()) / "data"
        datastore.init(self.d)

    def test_init_creates_layout(self):
        for sub in ("signals", "sessions", "state", "cases", "results", "harness", "log"):
            self.assertTrue((self.d / sub).is_dir(), sub)
        self.assertTrue((self.d / ".git").is_dir())
        self.assertIn("state/", (self.d / ".gitignore").read_text())

    def test_init_is_idempotent(self):
        datastore.init(self.d)
        self.assertTrue((self.d / "signals").is_dir())

    def test_append_jsonl_and_atomic_json(self):
        p = self.d / "signals" / "2026-12.jsonl"
        datastore.append_jsonl(p, {"a": 1})
        datastore.append_jsonl(p, {"b": "ữ"})
        self.assertEqual([json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()], [{"a": 1}, {"b": "ữ"}])
        q = self.d / "state" / "offsets.json"
        datastore.write_json_atomic(q, {"s": 3})
        self.assertEqual(json.loads(q.read_text()), {"s": 3})

    def test_commit_aborts_on_secret(self):
        (self.d / "cases" / "x.md").write_text("key sk-ant-" + "a" * 20 + "\n")
        before = commits(self.d)
        with self.assertRaises(datastore.SecretFound):
            datastore.commit(self.d, "add case")
        self.assertEqual(commits(self.d), before)

    def test_commit_returns_sha_then_none_when_clean(self):
        (self.d / "cases" / "x.md").write_text("hello\n")
        self.assertRegex(datastore.commit(self.d, "add") or "", r"^[0-9a-f]{7,}$")
        self.assertIsNone(datastore.commit(self.d, "again"))

    def test_reviewed_false_positive_is_ignored(self):
        f = self.d / "cases" / "doc.md"
        f.write_text('api_key = "abcdefghijklmnop"\n')
        hits = datastore.scan_secrets([f])
        self.assertEqual(hits, [str(f)])
        ignore = datastore.ignore_entries(f)
        self.assertEqual(datastore.scan_secrets([f], ignore=ignore), [])


if __name__ == "__main__":
    unittest.main()
