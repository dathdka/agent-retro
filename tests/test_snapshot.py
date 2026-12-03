"""Harness snapshot into <data_dir>/harness (ported from ~/.harness-snapshots/test_snapshot.py)."""
import hashlib
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path

from tests import _paths  # noqa: F401
from retro_lib import config, datastore, snapshot


def commit_count(repo: Path) -> int:
    out = subprocess.run(["git", "-C", str(repo), "rev-list", "--count", "HEAD"], capture_output=True, text=True)
    return int(out.stdout.strip() or 0) if out.returncode == 0 else 0


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / "src"
        (self.src / "rules").mkdir(parents=True)
        (self.src / "rules" / "a.md").write_text("rule a\n")
        (self.tmp / "plugins").mkdir()
        (self.tmp / "plugins" / "installed_plugins.json").write_text('{"x": "1.0"}\n')
        data = self.tmp / "data"
        datastore.init(data)
        p = self.tmp / "c.toml"
        allow = [str(self.src / "rules" / "**" / "*.md"), str(self.src / "*.json"), str(self.src / "*.jsonl")]
        p.write_text(f'data_dir = "{data}"\nclaude_config_dir = "{self.tmp}"\nmodel = "m"\neffort = "e"\n'
                     f"harness_allow = {allow!r}\n".replace("'", '"'))
        self.cfg = config.load_config(p)
        self.tree = data / "harness" / "tree"

    def copied(self, src: Path) -> Path:
        return self.tree / str(src.resolve()).lstrip("/")

    def test_copies_allowlisted_file_and_installed_plugins(self):
        sha, fp = snapshot.snapshot(self.cfg)
        self.assertRegex(sha, r"^[0-9a-f]{7,}$")
        self.assertTrue(self.copied(self.src / "rules" / "a.md").exists())
        self.assertTrue(self.copied(self.tmp / "plugins" / "installed_plugins.json").exists())

    def test_skips_credentials_jsonl_and_settings_local(self):
        (self.src / ".credentials.json").write_text('{"x": 1}\n')
        (self.src / "settings.local.json").write_text('{"y": 1}\n')
        (self.src / "x.jsonl").write_text("{}\n")
        snapshot.snapshot(self.cfg)
        files = subprocess.run(["git", "-C", str(self.cfg.data_dir), "ls-files"], capture_output=True, text=True).stdout
        for bad in (".credentials.json", "settings.local.json", "x.jsonl"):
            self.assertNotIn(bad, files)

    def test_aborts_on_planted_secret_without_commit(self):
        snapshot.snapshot(self.cfg)
        before = commit_count(self.cfg.data_dir)
        (self.src / "rules" / "b.md").write_text('token: "abcdefghijklmnop1234"\n')
        with self.assertRaises(datastore.SecretFound) as ctx:
            snapshot.snapshot(self.cfg)
        self.assertTrue(any("b.md" in f for f in ctx.exception.files))
        self.assertEqual(commit_count(self.cfg.data_dir), before)

    def test_config_ignored_false_positive_does_not_abort(self):
        bad = self.src / "rules" / "doc.md"
        hit = 'apiKey = "sk-example-not-real"'
        bad.write_text(hit + "\n")
        key = [str(bad.resolve()), hashlib.sha256(hit[:-1].encode()).hexdigest()[:16]]
        cfg = replace(self.cfg, secret_ignore=[key])
        self.assertTrue(snapshot.snapshot(cfg)[0])

    def test_catches_common_secret_shapes(self):
        for line in ("webhook_key=FAKEFAKEFAKE0000000000", "SECRET_KEY: abcdefghijklmnop1234",
                     "Authorization: Bearer abcdefghijklmnop1234", "postgres://user:s3cretpass@db.host/x"):
            p = self.src / "rules" / "leak.md"
            p.write_text(line + "\n")
            with self.assertRaises(datastore.SecretFound, msg=line):
                snapshot.snapshot(self.cfg)
            p.unlink()

    def test_unchanged_returns_same_sha(self):
        sha1, _ = snapshot.snapshot(self.cfg)
        n = commit_count(self.cfg.data_dir)
        time.sleep(0.01)
        (self.src / "rules" / "a.md").write_text("rule a\n")  # same content, new mtime -> new fingerprint
        sha2, fp2 = snapshot.snapshot(self.cfg)
        self.assertEqual(sha1, sha2)
        self.assertEqual(commit_count(self.cfg.data_dir), n)
        self.assertEqual(snapshot.version_for(self.cfg, fp2), sha1)

    def test_version_for_maps_fingerprint(self):
        sha, fp = snapshot.snapshot(self.cfg)
        self.assertEqual(snapshot.version_for(self.cfg, fp), sha)
        self.assertIsNone(snapshot.version_for(self.cfg, "0" * 16))

    def test_deleted_source_is_removed_from_tree(self):
        snapshot.snapshot(self.cfg)
        (self.src / "rules" / "a.md").unlink()
        snapshot.snapshot(self.cfg)
        self.assertFalse(self.copied(self.src / "rules" / "a.md").exists())

    def test_only_harness_dir_is_committed(self):
        (self.cfg.data_dir / "cases" / "draft.md").write_text("draft\n")
        snapshot.snapshot(self.cfg)
        files = subprocess.run(["git", "-C", str(self.cfg.data_dir), "ls-files"], capture_output=True, text=True).stdout
        self.assertNotIn("draft.md", files)


if __name__ == "__main__":
    unittest.main()
