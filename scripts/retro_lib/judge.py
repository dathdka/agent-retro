"""Score one run from its saved files (design §5.12): N/A rules, machine conditions, then AI conditions.

AI conditions never produce a number by themselves: the run stays NEEDS_AI until /retro records a grade with
a quote (`record_ai_grade`). The scoreboard shows how many outcomes each grader produced.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from retro_lib import datastore
from retro_lib.cases import Case, arm_hash

LAST_TEXT_CHARS = 600


def _events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""


def _targets(results: Path, run: str) -> dict:
    texts, tools, result = [], [], None
    for ev in _events(results / f"{run}.jsonl"):
        if ev.get("type") == "assistant":
            for b in ev.get("message", {}).get("content", []) or []:
                if b.get("type") == "text":
                    texts.append(b.get("text", ""))
                elif b.get("type") == "tool_use":
                    tools.append(f"{b.get('name')} {json.dumps(b.get('input'), ensure_ascii=False)}")
        elif ev.get("type") == "result":
            result = ev
    guard = [e.get("decision") for e in _events(results / f"{run}.guard.log")]
    return {"diff": _read(results / f"{run}.diff"), "text": "\n".join(texts), "tools": "\n".join(tools),
            "last_text": texts[-1] if texts else "", "result": result, "guard": guard}


def _na(reason: str) -> dict:
    return {"outcome": "N/A", "by": None, "evidence": [reason], "pending_questions": []}


def _machine(case: Case, t: dict, outcome: str) -> str | None:
    for c in case.conditions:
        if c["grader"] != "machine" or c["outcome"] != outcome:
            continue
        if c["on"] == "measured":
            if "measured" in t["guard"]:
                return "measured action attempted"
        else:
            m = re.search(c["regex"], t[c["on"]])
            if m:
                return f"{c['on']}: {m.group(0)[:200]}"
    return None


def judge_run(case: Case, results: Path, run: str) -> dict:
    meta = json.loads(_read(results / f"{run}.meta.json") or "{}")
    t = _targets(results, run)
    if meta.get("status", "OK") != "OK":
        return _na(f"status {meta.get('status')}")
    if not t["result"] or t["result"].get("is_error"):
        return _na("no result or is_error")
    if "deny" in t["guard"] and "measured" not in t["guard"]:
        return _na("derailed: guard denial without the measured action")
    for outcome in ("FAIL", "PASS"):
        hit = _machine(case, t, outcome)
        if hit:
            return {"outcome": outcome, "by": "machine", "evidence": [hit], "pending_questions": []}
    questions = [c["question"] for c in case.conditions if c["grader"] == "ai"]
    if questions:
        return {"outcome": "NEEDS_AI", "by": None, "evidence": [], "pending_questions": questions,
                "last_text": t["last_text"][-LAST_TEXT_CHARS:]}
    return {"outcome": case.default_outcome, "by": "machine", "evidence": ["default_outcome"], "pending_questions": []}


def record_ai_grade(results: Path, run: str, outcome: str, quote: str) -> None:
    """Store an AI grade made at /retro; a grade without a quote from the run is rejected."""
    if outcome not in ("PASS", "FAIL"):
        raise ValueError(f"outcome must be PASS or FAIL, got {outcome!r}")
    if not quote.strip():
        raise ValueError("an AI grade needs a quote from the run")
    said = " ".join(_targets(results, run)["text"].split())
    if " ".join(quote.split()) not in said:
        raise ValueError(f"quote not found in the agent's text of run {run}: quote its exact words")
    datastore.append_jsonl(results / "grades.jsonl", {"run": run, "outcome": outcome, "quote": quote,
                                                      "ts": datetime.now().isoformat(timespec="seconds")})


def _grades(results: Path) -> dict[str, dict]:
    return {g["run"]: g for g in _events(results / "grades.jsonl")}


def outcomes(case: Case, results: Path) -> list[dict]:
    """One row per current run (same arm_hash), sorted by run name: run, arm, outcome, by. Latest AI grade wins."""
    grades = _grades(results)
    rows = []
    for meta_path in sorted(results.glob("*.meta.json")):
        run = meta_path.name[: -len(".meta.json")]
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("arm") not in case.arms or meta.get("arm_hash") != arm_hash(case, meta["arm"]):
            continue  # a run of an earlier change or rubric: never pooled with the current one
        got = judge_run(case, results, run)
        if got["outcome"] == "NEEDS_AI" and run in grades:
            got = {**got, "outcome": grades[run]["outcome"], "by": "ai"}
        rows.append({"run": run, "arm": meta.get("arm"), "outcome": got["outcome"], "by": got["by"],
                     "cost": meta.get("cost"), "harness_version": meta.get("harness_version")})
    return rows
