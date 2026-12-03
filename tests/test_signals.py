"""Type-2 signals from transcripts: interrupts, user tool rejections, corrections, commits made."""
import tempfile
import unittest
from pathlib import Path

from tests import _paths  # noqa: F401
from tests import transcript_builders as tb
from retro_lib import signals, transcript

PHRASES = ["sai rồi", "I told you"]


def kinds(sigs):
    return [s["kind"] for s in sigs]


class SignalsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def recs(self, records, bad_lines=()):
        return list(transcript.iter_records(tb.write(self.tmp / "t.jsonl", records, bad_lines)))

    def test_detects_interrupt_and_rejection(self):
        sigs = signals.detect(self.recs([tb.human("làm đi"), tb.interrupt(), tb.tool_result(tb.REJECT, True)]), PHRASES)
        self.assertEqual(kinds(sigs), ["interrupt", "tool_rejected"])
        self.assertEqual([s["line"] for s in sigs], [2, 3])

    def test_auto_mode_denial_is_not_rejection(self):
        rec = tb.tool_result("Permission to use Bash with command rm -rf x has been denied.", True)
        self.assertEqual(signals.detect(self.recs([rec]), PHRASES), [])

    def test_correction_phrase_case_insensitive(self):
        sigs = signals.detect(self.recs([tb.human("Không, SAI RỒI nhé"), tb.human("i TOLD you so")]), PHRASES)
        self.assertEqual(kinds(sigs), ["correction", "correction"])

    def test_ignores_non_human_records(self):
        records = [
            tb.human("sai rồi", isSidechain=True),
            tb.human("sai rồi", isCompactSummary=True),
            tb.human("sai rồi", isMeta=True),
            tb.tool_result("output says sai rồi"),
            tb.human("Another Claude session sent a message: sai rồi"),
            tb.human("<system-reminder>sai rồi</system-reminder>"),
            tb.human("This session is being continued from a previous conversation. sai rồi"),
            tb.assistant_text("sai rồi"),
        ]
        self.assertEqual(signals.detect(self.recs(records), PHRASES), [])

    def test_commits_made_parses_root_commit(self):
        recs = self.recs([tb.tool_result("[main (root-commit) 1a2b3c4] x\n 1 file changed"),
                          tb.tool_result([{"type": "text", "text": "[feat/v0 89abcdef0] y"}])])
        self.assertEqual(signals.commits_made(recs), ["1a2b3c4", "89abcdef0"])

    def test_start_line_skips_earlier_lines(self):
        path = tb.write(self.tmp / "t.jsonl", [tb.interrupt(), tb.interrupt(), tb.interrupt()])
        self.assertEqual([n for n, _ in transcript.iter_records(path, start_line=2)], [3])

    def test_bad_json_lines_are_skipped(self):
        recs = self.recs([tb.interrupt(), tb.interrupt(), tb.interrupt()], bad_lines=[2])
        self.assertEqual([n for n, _ in recs], [1, 3])


if __name__ == "__main__":
    unittest.main()
