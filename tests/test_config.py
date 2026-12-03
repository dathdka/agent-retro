"""Config loading: defaults, ~ expansion, validation."""
import tempfile
import unittest
from pathlib import Path

from tests import _paths  # noqa: F401
from retro_lib import config


def write(tmp: Path, body: str) -> Path:
    p = tmp / "config.toml"
    p.write_text(body, encoding="utf-8")
    return p


MINIMAL = """
data_dir = "~/retro-data"
claude_config_dir = "/x/.claude"
author_email = "me@example.com"
model = "claude-opus-5-5"
effort = "high"
"""


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_missing_config_returns_none(self):
        self.assertIsNone(config.load_config(self.tmp / "nope.toml"))

    def test_defaults_applied(self):
        cfg = config.load_config(write(self.tmp, MINIMAL))
        self.assertEqual(cfg.runs_probe, 5)
        self.assertEqual(cfg.runs_replay, 3)
        self.assertEqual(cfg.batch_cost_cap_usd, 25.0)
        self.assertEqual(cfg.alpha, 0.05)
        self.assertEqual(cfg.pending_max_periods, 2)
        self.assertEqual(cfg.claude_bin, "claude")
        self.assertEqual(cfg.transcript_roots, [Path("/x/.claude/projects")])

    def test_tilde_expanded(self):
        cfg = config.load_config(write(self.tmp, MINIMAL))
        self.assertEqual(cfg.data_dir, Path.home() / "retro-data")
        self.assertEqual(cfg.replay_root, Path.home() / "retro-replays")

    def test_invalid_runs_raises(self):
        with self.assertRaises(config.ConfigError):
            config.load_config(write(self.tmp, MINIMAL + "runs_probe = 0\n"))

    def test_missing_required_key_raises(self):
        with self.assertRaises(config.ConfigError):
            config.load_config(write(self.tmp, 'data_dir = "/d"\n'))

    def test_env_var_selects_path(self):
        import os
        p = write(self.tmp, MINIMAL)
        os.environ["RETRO_CONFIG"] = str(p)
        try:
            self.assertIsNotNone(config.load_config())
        finally:
            del os.environ["RETRO_CONFIG"]

    def test_write_template_refuses_overwrite(self):
        p = self.tmp / "c.toml"
        config.write_template(p)
        self.assertTrue(p.read_text())
        with self.assertRaises(FileExistsError):
            config.write_template(p)

    def test_template_is_loadable_after_filling_required(self):
        p = self.tmp / "c.toml"
        config.write_template(p)
        self.assertIsNotNone(config.load_config(p))


if __name__ == "__main__":
    unittest.main()
