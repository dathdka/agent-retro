"""Read Claude Code transcript JSONL files."""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

NOT_HUMAN_PREFIXES = ("<", "This session is being continued", "Another Claude session sent a message",
                      "[Request interrupted by user")


def iter_records(path: Path, start_line: int = 0, end_line: int | None = None) -> Iterator[tuple[int, dict]]:
    """Yield (1-based line number, record) for lines in (start_line, end_line]; skip non-JSON-object lines."""
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for n, line in enumerate(fh, start=1):
            if n <= start_line:
                continue
            if end_line is not None and n > end_line:
                break
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict):
                yield n, rec


def blocks(rec: dict) -> list[dict]:
    content = rec.get("message", {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content or [] if isinstance(b, dict)]


def text_of(content: object) -> str:
    """Flatten tool_result/text content (string or list of text blocks) to a string."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
    return ""


def is_human_prompt(rec: dict) -> bool:
    """True only for prompts the human typed (ported from game tools/session_metrics.py, widened)."""
    if rec.get("type") != "user" or rec.get("isMeta") or rec.get("isSidechain") or rec.get("isCompactSummary"):
        return False
    origin = rec.get("origin")
    if origin is not None:
        return origin.get("kind") == "human"
    bs = blocks(rec)
    if not bs or any(b.get("type") != "text" for b in bs):
        return False
    return not bs[0].get("text", "").startswith(NOT_HUMAN_PREFIXES)


def human_text(rec: dict) -> str:
    return "\n".join(b.get("text", "") for b in blocks(rec) if b.get("type") == "text")
