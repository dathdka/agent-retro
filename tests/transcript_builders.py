"""Synthetic transcript records (shapes follow Claude Code JSONL; no real content)."""
import json
from pathlib import Path

REJECT = ("The user doesn't want to proceed with this tool use. The tool use was rejected "
          "(eg. if it was a file edit, the new_string was NOT written to the file).")


def human(text, **extra):
    return {"type": "user", "message": {"role": "user", "content": text}, **extra}


def interrupt():
    return {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "[Request interrupted by user]"}]}}


def tool_result(text, is_error=False, tool_use_id="t1"):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tool_use_id, "content": text, "is_error": is_error}]}}


def assistant_text(text):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def tool_use(name, inp, tool_use_id="t1"):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": tool_use_id, "name": name, "input": inp}]}}


def write(path: Path, records, bad_lines=()):
    """Write records as JSONL; bad_lines = 1-based positions to replace with garbage."""
    lines = [json.dumps(r, ensure_ascii=False) for r in records]
    for pos in bad_lines:
        lines[pos - 1] = "{not json"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
