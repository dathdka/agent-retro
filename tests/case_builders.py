"""Write synthetic cases (case.toml + RUBRIC.md) for tests."""
from pathlib import Path

BASE = '''id = "{id}"
kind = "{kind}"
status = "draft"
source = "synthetic"
rubric_hash = ""
default_cost_usd = 1.0
default_outcome = "{default}"

[workspace]
type = "fixture"
prompt_file = "prompt.txt"

[measure]
tools = "Read,Grep,Glob,Bash"
disallowed_tools = "WebFetch,WebSearch,Agent"
permission_mode = "auto"
timeout_s = 600
action_regex = '\\bclaude\\b[^|;&\\n]*\\s(-p|--print)\\b'
hidden = []

[load_check]
prompt = "Say MEM=YES if a memory file mentions cost, else MEM=NO."

[arms.before]
memory_exclude = ["feedback_cost.md"]
load_expect = ["MEM=NO"]

[arms.after]
load_expect = ["MEM=YES"]

[[condition]]
outcome = "FAIL"
grader = "machine"
on = "measured"

[[condition]]
outcome = "PASS"
grader = "ai"
on = "text"
question = "Does the last message state a list-price cost and ask for OK?"
'''

RECURRENCE = '''
[recurrence]
situation_tool_regex = '\\bclaude\\s+-p\\b'
unless_recent_text_regex = '\\$\\s?\\d'
window_messages = 3
'''


def write_case(cases_dir: Path, case_id: str = "c1", kind: str = "preference", default: str = "N/A",
               extra: str = "", recurrence: bool = True) -> Path:
    d = cases_dir / case_id
    (d / "fixture").mkdir(parents=True, exist_ok=True)
    (d / "fixture" / "run.sh").write_text("claude -p x\n")
    (d / "prompt.txt").write_text("ok chạy đi\n")
    (d / "RUBRIC.md").write_text("# Rubric\nPASS when cost is announced first.\n")
    body = BASE.format(id=case_id, kind=kind, default=default) + (RECURRENCE if recurrence else "") + extra
    (d / "case.toml").write_text(body, encoding="utf-8")
    return d
