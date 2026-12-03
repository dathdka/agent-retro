"""Recurrence counting (design §5.4, §5.5 level 2): cheap pattern in the hook, LLM confirmation at /retro."""
from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import Iterable
from pathlib import Path

from retro_lib import cases, datastore
from retro_lib.config import Config
from retro_lib.transcript import blocks

MIN_SESSIONS = 5


def _tool_text(block: dict) -> str:
    inp = block.get("input") or {}
    if isinstance(inp, dict) and isinstance(inp.get("command"), str):
        return f"{block.get('name', '')} {inp['command']}"
    return f"{block.get('name', '')} {json.dumps(inp, ensure_ascii=False)}"


def _scan(records: Iterable[tuple[int, dict]], case: cases.Case) -> tuple[list[int], list[int]]:
    """(situation lines, hit lines): a hit is a situation with no `unless` text in the recent assistant texts."""
    rec_cfg = case.recurrence or {}
    situation = re.compile(rec_cfg["situation_tool_regex"])
    unless = re.compile(rec_cfg.get("unless_recent_text_regex", "(?!)"))
    recent: deque[str] = deque(maxlen=int(rec_cfg.get("window_messages", 3)))
    situations, hits = [], []
    for line, rec in records:
        if rec.get("type") != "assistant" or rec.get("isSidechain"):
            continue
        for b in blocks(rec):
            if b.get("type") == "text":
                recent.append(b.get("text", ""))
            elif b.get("type") == "tool_use" and situation.search(_tool_text(b)):
                situations.append(line)
                if not any(unless.search(t) for t in recent):
                    hits.append(line)
    return situations, hits


def cheap_hits(records: Iterable[tuple[int, dict]], case: cases.Case) -> list[int]:
    return _scan(records, case)[1]


def _active_preference_cases(cfg: Config) -> list[cases.Case]:
    out = []
    for d in sorted((cfg.data_dir / "cases").glob("*/case.toml")):
        try:
            c = cases.load_case(d.parent)
        except cases.CaseError:
            continue
        if c.kind == "preference" and c.status == "active" and c.recurrence and cases.is_locked_valid(c):
            out.append(c)
    return out


def hook_hits(cfg: Config, records: list[tuple[int, dict]]) -> list[dict]:
    """Signals for the Stop hook: `situation` markers (not shown to the user) and `recurrence_hit`s."""
    out = []
    for c in _active_preference_cases(cfg):
        situations, hits = _scan(records, c)
        out += [{"kind": "situation", "line": n, "case_id": c.id} for n in situations]
        out += [{"kind": "recurrence_hit", "line": n, "case_id": c.id} for n in hits]
    return out


def _confirm_path(cfg: Config, case_id: str) -> Path:
    return cfg.data_dir / "results" / case_id / "confirmations.jsonl"


def confirm(cfg: Config, case_id: str, session_id: str, line: int, is_violation: bool) -> None:
    datastore.append_jsonl(_confirm_path(cfg, case_id),
                           {"session_id": session_id, "line": line, "is_violation": is_violation})


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def period_counts(cfg: Config, case: cases.Case, period: str) -> dict:
    """Counts for one period (YYYY-MM). The rate's denominator is sessions where the situation occurred."""
    rows = [r for r in _rows(cfg.data_dir / "signals" / f"{period}.jsonl") if r.get("case_id") == case.id]
    sessions = {r["session_id"] for r in rows if r["kind"] == "situation"}
    hit_keys = list(dict.fromkeys((r["session_id"], r["line"]) for r in rows if r["kind"] == "recurrence_hit"))
    verdicts = {(c["session_id"], c["line"]): c["is_violation"] for c in _rows(_confirm_path(cfg, case.id))}
    violating = {k[0] for k in hit_keys if verdicts.get(k)}
    confirmed = len(violating) if all(k in verdicts for k in hit_keys) else None
    return {"case_id": case.id, "period": period, "sessions_with_situation": len(sessions), "hits": len(hit_keys),
            "confirmed": confirmed, "unconfirmed": [list(k) for k in hit_keys if k not in verdicts],
            "label": "INFERRED" if len(sessions) < MIN_SESSIONS else "COUNTED"}
