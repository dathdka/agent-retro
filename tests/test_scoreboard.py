"""Scoreboard: headline, change rows with machine/AI split, period section."""
import json
import tempfile
import unittest
from pathlib import Path

from tests import _paths  # noqa: F401
from tests import transcript_builders as tb
from tests.case_builders import write_case
from retro_lib import cases, config, datastore, scoreboard


class ScoreboardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        data = self.tmp / "data"
        datastore.init(data)
        roots = self.tmp / "projects"
        (roots / "p").mkdir(parents=True)
        p = self.tmp / "c.toml"
        p.write_text(f'data_dir = "{data}"\nclaude_config_dir = "{self.tmp}"\nmodel = "m"\neffort = "e"\n'
                     f'transcript_roots = ["{roots}"]\n')
        self.cfg = config.load_config(p)
        self.roots = roots
        for cid in ("a", "b", "c"):
            d = write_case(data / "cases", cid)
            cases.approve(d, 20)
            cases.set_status(d, "active")
        ch = data / "changes.jsonl"
        datastore.append_jsonl(ch, {"change": "hook db_type_guard", "case_id": "a", "decision": "keep", "p": 0.05,
                                    "n": [3, 3], "before": "0/3", "after": "3/3", "by_machine": 5, "by_ai": 1,
                                    "worse_old_cases": 0, "harness_version": "abc1234", "level": 3})
        datastore.append_jsonl(ch, {"change": "rule X", "case_id": "b", "decision": "pending", "p": 0.2,
                                    "n": [3, 3], "before": "1/3", "after": "2/3", "by_machine": 6, "by_ai": 0,
                                    "worse_old_cases": 0, "harness_version": "abc1234", "level": 3})
        datastore.append_jsonl(ch, {"change": "rule Y", "case_id": "c", "decision": "remove", "p": 0.5,
                                    "n": [3, 3], "before": "1/3", "after": "1/3", "by_machine": 6, "by_ai": 0,
                                    "worse_old_cases": 1, "harness_version": "abc1234", "level": 3})
        for period, kinds in (("2026-11", ["interrupt"]), ("2026-12", ["interrupt", "tool_rejected", "situation"])):
            for k in kinds:
                datastore.append_jsonl(data / "signals" / f"{period}.jsonl",
                                       {"session_id": "s", "line": 1, "kind": k, "case_id": "a"})

    def test_headline_counts(self):
        text = scoreboard.render(self.cfg, "2026-12")
        self.assertIn("Trong 3 lỗi cũ của bạn, 1 ca đổi từ fail sang pass, 1 ca tệ đi.", text)

    def test_ai_split_shown(self):
        text = scoreboard.render(self.cfg, "2026-12")
        self.assertRegex(text, r"\| hook db_type_guard \| abc1234 \| 0/3 → 3/3 \| 3/3 \| 0\.05 \| 5 máy / 1 AI \| 3 \| keep \|")
        self.assertTrue((self.cfg.data_dir / "scoreboard.md").exists())

    def test_period_signals_vs_previous(self):
        text = scoreboard.render(self.cfg, "2026-12")
        self.assertIn("| interrupt | 1 | 1 |", text)
        self.assertIn("| tool_rejected | 0 | 1 |", text)
        self.assertNotIn("| situation |", text)

    def test_base_context_from_first_request(self):
        rec = tb.assistant_text("hi")
        rec["message"]["usage"] = {"input_tokens": 10, "cache_creation_input_tokens": 30000,
                                   "cache_read_input_tokens": 5000, "output_tokens": 50}
        rec["timestamp"] = "2026-12-01T10:00:00Z"
        tb.write(self.roots / "p" / "s1.jsonl", [tb.human("x"), rec, rec])
        text = scoreboard.render(self.cfg, "2026-12")
        self.assertIn("Base context (median, 1 phiên): 35010 token", text)

    def test_headline_marks_unmeasured_regressions(self):
        datastore.append_jsonl(self.cfg.data_dir / "changes.jsonl",
                               {"change": "rule Z", "case_id": "a", "decision": "keep", "p": 0.05, "n": [3, 3],
                                "before": "0/3", "after": "3/3", "worse_old_cases": 0, "worse_note": "v0"})
        text = scoreboard.render(self.cfg, "2026-12")
        self.assertIn("Trong 3 lỗi cũ của bạn, 2 ca đổi từ fail sang pass, số ca tệ đi: chưa đo (v0).", text)


if __name__ == "__main__":
    unittest.main()
