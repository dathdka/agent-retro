"""Stop hook: incremental scan, one-line message, silent no-ops, never fails the session."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

from tests import _paths
from tests import transcript_builders as tb
from retro_lib import config, datastore, fingerprint

sys.path.insert(0, str(_paths.SCRIPTS))
import session_end  # noqa: E402

NOW = datetime(2026, 12, 2, 10, 0, 0)
SCRIPT = _paths.SCRIPTS / "session_end.py"


def make_cfg(tmp: Path) -> Path:
    data = tmp / "data"
    datastore.init(data)
    (tmp / "harness.md").write_text("rule\n")
    p = tmp / "config.toml"
    p.write_text(f'data_dir = "{data}"\nclaude_config_dir = "{tmp}"\nmodel = "m"\neffort = "high"\n'
                 f'harness_allow = ["{tmp}/harness.md"]\n', encoding="utf-8")
    return p


class SessionEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg_path = make_cfg(self.tmp)
        self.cfg = config.load_config(self.cfg_path)
        self.tr = tb.write(self.tmp / "s1.jsonl", [tb.human("làm đi"), tb.interrupt(), tb.tool_result(tb.REJECT, True)])
        self.payload = {"session_id": "s1", "transcript_path": str(self.tr), "hook_event_name": "Stop"}
        os.environ.pop("RETRO_IN_ARM", None)

    def signal_lines(self):
        p = self.cfg.data_dir / "signals" / "2026-12.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def test_new_signals_produce_one_line(self):
        msg = session_end.handle(self.payload, self.cfg, NOW)
        self.assertEqual(msg, "retro: +2 tín hiệu (1 interrupt, 1 tool_rejected)")
        rows = self.signal_lines()
        self.assertEqual([(r["kind"], r["line"], r["session_id"]) for r in rows],
                         [("interrupt", 2, "s1"), ("tool_rejected", 3, "s1")])
        self.assertTrue(all(r["harness_fp"] for r in rows))
        self.assertNotIn("làm đi", json.dumps(rows, ensure_ascii=False))

    def test_second_call_same_transcript_is_silent(self):
        session_end.handle(self.payload, self.cfg, NOW)
        self.assertIsNone(session_end.handle(self.payload, self.cfg, NOW))
        self.assertEqual(len(self.signal_lines()), 2)

    def test_offset_beyond_size_resets(self):
        datastore.write_json_atomic(self.cfg.data_dir / "state" / "offsets" / "s1.json", {"line": 999})
        self.assertIsNotNone(session_end.handle(self.payload, self.cfg, NOW))
        state = json.loads((self.cfg.data_dir / "state" / "offsets" / "s1.json").read_text())
        self.assertEqual(state["line"], 3)

    def test_no_config_is_silent_noop(self):
        self.assertIsNone(session_end.handle(self.payload, None, NOW))

    def test_noop_inside_arm_or_without_transcript(self):
        os.environ["RETRO_IN_ARM"] = "1"
        try:
            self.assertIsNone(session_end.handle(self.payload, self.cfg, NOW))
        finally:
            del os.environ["RETRO_IN_ARM"]
        self.assertIsNone(session_end.handle({"session_id": "s1"}, self.cfg, NOW))
        self.assertIsNone(session_end.handle({"session_id": "s1", "transcript_path": str(self.tmp / "gone.jsonl")},
                                             self.cfg, NOW))
        self.assertEqual(self.signal_lines(), [])

    def test_records_commits_and_model_per_session(self):
        rec = tb.assistant_text("ok")
        rec["message"]["model"] = "claude-opus-5-5"
        tb.write(self.tr, [rec, tb.tool_result("[main 1a2b3c4] fix: x")])
        session_end.handle(self.payload, self.cfg, NOW)
        rows = [json.loads(l) for l in (self.cfg.data_dir / "sessions" / "2026-12.jsonl").read_text().splitlines()]
        self.assertEqual((rows[0]["commits"], rows[0]["model"]), (["1a2b3c4"], "claude-opus-5-5"))
        session_end.handle(self.payload, self.cfg, NOW)
        self.assertEqual(len((self.cfg.data_dir / "sessions" / "2026-12.jsonl").read_text().splitlines()), 1)

    def test_exception_logged_not_raised(self):
        (self.cfg.data_dir / "state" / "offsets").mkdir(parents=True)
        (self.cfg.data_dir / "state" / "offsets" / "s1.json").write_text("{corrupt")
        res = subprocess.run([sys.executable, "-I", str(SCRIPT)], input=json.dumps(self.payload), text=True,
                             capture_output=True, env={**os.environ, "RETRO_CONFIG": str(self.cfg_path)})
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, "")
        self.assertEqual(len((self.cfg.data_dir / "log" / "errors.log").read_text().splitlines()), 1)

    def test_entrypoint_smoke(self):
        res = subprocess.run([sys.executable, "-I", str(SCRIPT)], input=json.dumps(self.payload), text=True,
                             capture_output=True, env={**os.environ, "RETRO_CONFIG": str(self.cfg_path)})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["systemMessage"], "retro: +2 tín hiệu (1 interrupt, 1 tool_rejected)")

    def test_concurrent_appends_keep_lines_whole(self):
        out = self.tmp / "c.jsonl"
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from retro_lib import datastore; from pathlib import Path\n"
                "for i in range(200): datastore.append_jsonl(Path(sys.argv[2]), {'w': sys.argv[3], 'i': i, 'pad': 'x' * 3000})")
        procs = [subprocess.Popen([sys.executable, "-I", "-c", code, str(_paths.SCRIPTS), str(out), w]) for w in "ab"]
        for p in procs:
            p.wait()
        lines = out.read_text().splitlines()
        self.assertEqual(len(lines), 400)
        self.assertEqual(len([json.loads(l) for l in lines]), 400)

    def test_runtime_under_2s_on_5000_line_transcript(self):
        recs = [tb.assistant_text("x" * 2000) if i % 2 else tb.human("ok " * 50) for i in range(5000)]
        tb.write(self.tr, recs)
        start = time.monotonic()
        session_end.handle(self.payload, self.cfg, NOW)
        self.assertLess(time.monotonic() - start, 2.0)

    def test_fingerprint_changes_when_harness_file_changes(self):
        allow = [str(self.tmp / "harness.md")]
        before = fingerprint.harness_fingerprint(allow)
        time.sleep(0.01)
        (self.tmp / "harness.md").write_text("rule 2\n")
        self.assertNotEqual(before, fingerprint.harness_fingerprint(allow))

    def test_concurrent_hooks_count_each_signal_once(self):
        payloads = []
        for s in ("a", "b", "c"):
            tr = tb.write(self.tmp / f"{s}.jsonl", [tb.interrupt() for _ in range(60)])
            payloads.append(json.dumps({"session_id": s, "transcript_path": str(tr)}))
        env = {**os.environ, "RETRO_CONFIG": str(self.cfg_path)}
        procs = [subprocess.Popen([sys.executable, "-I", str(SCRIPT)], stdin=subprocess.PIPE, text=True, env=env,
                                  stdout=subprocess.DEVNULL) for _ in range(3) for _ in payloads]
        for p, payload in zip(procs, payloads * 3):
            p.communicate(payload)
        counts = {}
        for r in self.signal_lines_all():
            counts[r["session_id"]] = counts.get(r["session_id"], 0) + 1
        self.assertEqual(counts, {"a": 60, "b": 60, "c": 60})

    def signal_lines_all(self):
        return [json.loads(l) for f in (self.cfg.data_dir / "signals").glob("*.jsonl") for l in f.read_text().splitlines()]

    def test_partial_last_line_is_read_once(self):
        tr = self.tmp / "p.jsonl"
        tr.write_text(json.dumps(tb.interrupt()) + "\n" + json.dumps(tb.interrupt()))
        payload = {"session_id": "p", "transcript_path": str(tr)}
        self.assertEqual(session_end.handle(payload, self.cfg, NOW), "retro: +1 tín hiệu (1 interrupt)")
        with open(tr, "a") as fh:
            fh.write("\n")
        self.assertEqual(session_end.handle(payload, self.cfg, NOW), "retro: +1 tín hiệu (1 interrupt)")
        self.assertIsNone(session_end.handle(payload, self.cfg, NOW))


if __name__ == "__main__":
    unittest.main()
