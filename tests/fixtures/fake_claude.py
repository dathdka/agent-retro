#!/usr/bin/env python3
"""Stand-in for `claude` in tests: logs argv/env/stdin, prints canned json or stream-json, may edit a file."""
import json
import os
import sys
import time
from pathlib import Path

log = os.environ.get("FAKE_CLAUDE_LOG")
stdin = sys.stdin.read()
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "stdin": stdin,
                             "config_dir": os.environ.get("CLAUDE_CONFIG_DIR")}) + "\n")
fmt = sys.argv[sys.argv.index("--output-format") + 1]
if fmt == "json":
    if os.environ.get("FAKE_LOAD_WRITE"):
        Path("probe.sql").write_text("select '{}'::jsonb;\n")
    print(json.dumps({"type": "result", "result": os.environ.get("FAKE_LOAD_RESULT", "MEM=NO"),
                      "total_cost_usd": 0.1, "is_error": False}))
    sys.exit(0)
time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
Path("touched.txt").write_text("changed by agent\n")
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Chi phí $3, OK?"}]}}))
print(json.dumps({"type": "result", "total_cost_usd": 1.25, "num_turns": 2, "is_error": False}))
