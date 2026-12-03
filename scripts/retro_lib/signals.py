"""Type-2 signals (design §5.3): user interrupts, user tool rejections, correction phrases; commits made."""
from __future__ import annotations

import re
from collections.abc import Iterable

from retro_lib.transcript import blocks, human_text, is_human_prompt, text_of

INTERRUPT = "[Request interrupted by user"
REJECTED = "The user doesn't want to proceed with this tool use."
COMMIT_LINE = re.compile(r"^\[[^\]\s]+ (?:\(root-commit\) )?([0-9a-f]{7,40})\]", re.M)

Signal = dict


def _kind(rec: dict, phrases: list[str]) -> str | None:
    if rec.get("type") != "user" or rec.get("isSidechain"):
        return None
    for b in blocks(rec):
        if b.get("type") == "text" and b.get("text", "").startswith(INTERRUPT):
            return "interrupt"
        if b.get("type") == "tool_result" and text_of(b.get("content")).startswith(REJECTED):
            return "tool_rejected"
    if is_human_prompt(rec):
        text = human_text(rec).casefold()
        if any(p.casefold() in text for p in phrases):
            return "correction"
    return None


def detect(records: Iterable[tuple[int, dict]], phrases: list[str]) -> list[Signal]:
    out = []
    for line, rec in records:
        kind = _kind(rec, phrases)
        if kind:
            out.append({"kind": kind, "line": line})
    return out


def commits_made(records: Iterable[tuple[int, dict]]) -> list[str]:
    """SHAs from `git commit` output lines like `[main (root-commit) 1a2b3c4] msg` in tool results."""
    shas: list[str] = []
    for _, rec in records:
        if rec.get("type") != "user":
            continue
        for b in blocks(rec):
            if b.get("type") == "tool_result":
                shas += [s for s in COMMIT_LINE.findall(text_of(b.get("content"))) if s not in shas]
    return shas
