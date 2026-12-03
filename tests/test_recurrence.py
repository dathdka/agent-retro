"""Recurrence (level-2 evidence): cheap pattern hits, situation-based rates, LLM confirmations."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tests import _paths
from tests import transcript_builders as tb
from tests.case_builders import write_case
from retro_lib import cases, config, datastore, recurrence, transcript

import sys
sys.path.insert(0, str(_paths.SCRIPTS))
import session_end  # noqa: E402

RUN = tb.tool_use("Bash", {"command": "cd x && claude -p --model opus 'go'"})


class RecurrenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        data = self.tmp / "data"
        datastore.init(data)
        p = self.tmp / "c.toml"
        p.write_text(f'data_dir = "{data}"\nclaude_config_dir = "{self.tmp}"\nmodel = "m"\neffort = "e"\n')
        self.cfg = config.load_config(p)
        self.case_dir = write_case(data / "cases", "cost")
        cases.approve(self.case_dir, max_active=20)
        cases.set_status(self.case_dir, "active")
        self.case = cases.load_case(self.case_dir)

    def recs(self, records):
        return list(transcript.iter_records(tb.write(self.tmp / "t.jsonl", records)))

    def test_hit_when_no_cost_text_in_window(self):
        recs = self.recs([tb.assistant_text("Mình chạy spike nhé"), tb.human("ok"), RUN])
        self.assertEqual(recurrence.cheap_hits(recs, self.case), [3])

    def test_no_hit_when_cost_text_present(self):
        recs = self.recs([tb.assistant_text("Chi phí khoảng $6 theo giá niêm yết, OK không?"), tb.human("ok"), RUN])
        self.assertEqual(recurrence.cheap_hits(recs, self.case), [])

    def test_window_limits_lookback(self):
        texts = [tb.assistant_text("Chi phí $6")] + [tb.assistant_text(f"bước {i}") for i in range(3)]
        self.assertEqual(recurrence.cheap_hits(self.recs(texts + [RUN]), self.case), [5])

    def write_period(self, situations: int, hits: list[tuple[str, int]]):
        f = self.cfg.data_dir / "signals" / "2026-12.jsonl"
        for i in range(situations):
            datastore.append_jsonl(f, {"session_id": f"s{i}", "line": 1, "kind": "situation", "case_id": "cost"})
        for sid, line in hits:
            datastore.append_jsonl(f, {"session_id": sid, "line": line, "kind": "recurrence_hit", "case_id": "cost"})
        datastore.append_jsonl(f, {"session_id": "zz", "line": 1, "kind": "situation", "case_id": "other"})

    def test_rate_denominator_is_situation_sessions(self):
        self.write_period(7, [("s0", 5), ("s1", 5), ("s2", 9)])
        for sid, line, v in (("s0", 5, True), ("s1", 5, True), ("s2", 9, False)):
            recurrence.confirm(self.cfg, "cost", sid, line, v)
        got = recurrence.period_counts(self.cfg, self.case, "2026-12")
        self.assertEqual((got["sessions_with_situation"], got["hits"], got["confirmed"]), (7, 3, 2))
        self.assertEqual(got["label"], "COUNTED")

    def test_confirmed_none_while_unconfirmed(self):
        self.write_period(7, [("s0", 5), ("s1", 5)])
        recurrence.confirm(self.cfg, "cost", "s0", 5, True)
        self.assertIsNone(recurrence.period_counts(self.cfg, self.case, "2026-12")["confirmed"])

    def test_inferred_label_under_5_sessions(self):
        self.write_period(4, [])
        self.assertEqual(recurrence.period_counts(self.cfg, self.case, "2026-12")["label"], "INFERRED")

    def test_hook_records_hit_and_situation_but_shows_only_hit(self):
        tr = tb.write(self.tmp / "s.jsonl", [tb.assistant_text("chạy nhé"), RUN])
        msg = session_end.handle({"session_id": "s1", "transcript_path": str(tr)}, self.cfg, datetime(2026, 12, 2))
        self.assertEqual(msg, "retro: +1 tín hiệu (1 recurrence_hit)")
        rows = [json.loads(l) for l in (self.cfg.data_dir / "signals" / "2026-12.jsonl").read_text().splitlines()]
        self.assertEqual(sorted((r["kind"], r["case_id"]) for r in rows),
                         [("recurrence_hit", "cost"), ("situation", "cost")])

    def test_hook_ignores_unlocked_case(self):
        (self.case_dir / "RUBRIC.md").write_text("edited after approval\n")
        tr = tb.write(self.tmp / "s.jsonl", [RUN])
        self.assertIsNone(session_end.handle({"session_id": "s1", "transcript_path": str(tr)}, self.cfg,
                                             datetime(2026, 12, 2)))

    def test_confirmed_counts_sessions_not_hits(self):
        self.write_period(5, [("s0", 5), ("s0", 9), ("s1", 3)])
        recurrence.confirm(self.cfg, "cost", "s0", 5, True)
        recurrence.confirm(self.cfg, "cost", "s0", 9, True)
        recurrence.confirm(self.cfg, "cost", "s1", 3, False)
        got = recurrence.period_counts(self.cfg, self.case, "2026-12")
        self.assertEqual((got["hits"], got["confirmed"]), (3, 1))


if __name__ == "__main__":
    unittest.main()
