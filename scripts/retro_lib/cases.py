"""Cases (design §5.4): case.toml + RUBRIC.md, human approval locks the rubric, RED gate admits a case."""
from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

KINDS = ("objective", "preference")
STATUSES = ("draft", "approved", "active", "retired", "not_reproduced")
LOCKED = ("approved", "active", "retired")
COUNTED = ("approved", "active")
OUTCOMES = ("PASS", "FAIL")
GRADERS = ("machine", "ai")
TARGETS = ("diff", "tools", "text", "measured")
MUTABLE_LINE = re.compile(r'^(status|rubric_hash)\s*=.*$\n?', re.M)


class CaseError(ValueError):
    """Invalid case.toml, or a case operation that is not allowed."""


@dataclass(frozen=True)
class Case:
    dir: Path
    id: str
    kind: str
    status: str
    source: str
    rubric_hash: str
    default_cost_usd: float
    default_outcome: str
    workspace: dict
    measure: dict
    load_check: dict
    arms: dict
    conditions: list
    preference: str = ""
    recurrence: dict | None = None


def _need(raw: dict, key: str, where: str = ""):
    if key not in raw or raw[key] in ("", None):
        raise CaseError(f"missing {where}{key}")
    return raw[key]


def _one_of(value: str, allowed: tuple, name: str) -> str:
    if value not in allowed:
        raise CaseError(f"{name} must be one of {allowed}, got {value!r}")
    return value


def _regex(value: str, name: str) -> str:
    try:
        re.compile(value)
    except re.error as exc:
        raise CaseError(f"bad regex in {name}: {exc}") from exc
    return value


def _check_conditions(conds: list[dict]) -> None:
    if not conds:
        raise CaseError("missing [[condition]]")
    for i, c in enumerate(conds):
        where = f"condition[{i}]."
        _one_of(_need(c, "outcome", where), OUTCOMES, where + "outcome")
        grader = _one_of(_need(c, "grader", where), GRADERS, where + "grader")
        on = _one_of(_need(c, "on", where), TARGETS, where + "on")
        if grader == "ai":
            _need(c, "question", where)
        elif on != "measured":
            if "regex" not in c:
                raise CaseError(f"missing {where}regex")
            _regex(c["regex"], where + "regex")


def _check_workspace(ws: dict) -> None:
    kind = _one_of(_need(ws, "type", "workspace."), ("worktree", "fixture"), "workspace.type")
    _need(ws, "prompt_file", "workspace.")
    if kind == "worktree":
        for key in ("repo", "commit"):
            _need(ws, key, "workspace.")


def load_case(case_dir: Path) -> Case:
    path = case_dir / "case.toml"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CaseError(f"{path}: {exc}") from exc
    _one_of(_need(raw, "kind"), KINDS, "kind")
    _one_of(raw.get("status", "draft"), STATUSES, "status")
    _one_of(raw.get("default_outcome", "N/A"), (*OUTCOMES, "N/A"), "default_outcome")
    _check_workspace(raw.get("workspace", {}))
    arms = raw.get("arms", {})
    if set(arms) != {"before", "after"}:
        raise CaseError("arms must be exactly [arms.before] and [arms.after]")
    for name, arm in arms.items():
        if not arm.get("load_expect"):
            raise CaseError(f"arms.{name}.load_expect is empty: a load check must prove the arm's harness loaded")
        for rx in arm["load_expect"]:
            _regex(rx, f"arms.{name}.load_expect")
    measure = raw.get("measure", {})
    if measure.get("action_regex"):
        _regex(measure["action_regex"], "measure.action_regex")
    conds = raw.get("condition", [])
    _check_conditions(conds)
    rec = raw.get("recurrence")
    if rec:
        _regex(_need(rec, "situation_tool_regex", "recurrence."), "recurrence.situation_tool_regex")
        _regex(rec.get("unless_recent_text_regex", "(?!)"), "recurrence.unless_recent_text_regex")
        rec = {"window_messages": 3, "unless_recent_text_regex": "(?!)", **rec}
    return Case(dir=case_dir, id=_need(raw, "id"), kind=raw["kind"], status=raw.get("status", "draft"),
                source=raw.get("source", ""), rubric_hash=raw.get("rubric_hash", ""),
                default_cost_usd=float(raw.get("default_cost_usd", 1.0)),
                default_outcome=raw.get("default_outcome", "N/A"), workspace=raw["workspace"], measure=measure,
                load_check=raw.get("load_check", {}), arms=arms, conditions=conds,
                preference=raw.get("preference", ""), recurrence=rec)


def rubric_hash(case_dir: Path) -> str:
    """sha256 over RUBRIC.md and case.toml without its status/rubric_hash lines."""
    toml_text = MUTABLE_LINE.sub("", (case_dir / "case.toml").read_text(encoding="utf-8"))
    h = hashlib.sha256((case_dir / "RUBRIC.md").read_bytes())
    h.update(b"\0" + toml_text.encode("utf-8"))
    return h.hexdigest()[:16]


def arm_hash(case: Case, arm: str) -> str:
    """Identity of what one arm measures: rubric, shared case settings, this arm's spec and its files.
    Runs whose stored arm_hash differs (an earlier change or rubric) are not pooled with current runs."""
    spec = case.arms[arm]
    shared = {"workspace": case.workspace, "measure": case.measure, "load_check": case.load_check,
              "conditions": case.conditions, "default_outcome": case.default_outcome, "arm": spec}
    h = hashlib.sha256((case.dir / "RUBRIC.md").read_bytes())
    h.update(json.dumps(shared, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    for key in ("settings", "claude_md"):
        if spec.get(key):
            h.update((case.dir / spec[key]).read_bytes())
    return h.hexdigest()[:16]


def _set_line(case_dir: Path, key: str, value: str) -> None:
    path = case_dir / "case.toml"
    text = path.read_text(encoding="utf-8")
    line = f'{key} = "{value}"'
    pattern = re.compile(rf"^{key}\s*=.*$", re.M)
    text = pattern.sub(line, text, count=1) if pattern.search(text) else f"{line}\n{text}"
    path.write_text(text, encoding="utf-8")


def set_status(case_dir: Path, status: str) -> None:
    _set_line(case_dir, "status", _one_of(status, STATUSES, "status"))


def active_count(cases_dir: Path) -> int:
    n = 0
    for toml in cases_dir.glob("*/case.toml"):
        status = tomllib.loads(toml.read_text(encoding="utf-8")).get("status", "draft")
        n += status in COUNTED
    return n


def approve(case_dir: Path, max_active: int) -> None:
    """Human approval: validate, enforce the active-case cap, lock the rubric hash."""
    case = load_case(case_dir)
    if case.status not in COUNTED and active_count(case_dir.parent) >= max_active:
        raise CaseError(f"max_active_cases={max_active} reached: merge or retire a case first")
    _set_line(case_dir, "rubric_hash", rubric_hash(case_dir))
    set_status(case_dir, "approved")


def is_locked_valid(case: Case) -> bool:
    return case.status in LOCKED and bool(case.rubric_hash) and case.rubric_hash == rubric_hash(case.dir)


def red_gate(outcomes: list[str], runs: int = 3, min_fail: int = 2) -> str:
    """Admit a case only if >= min_fail of the first `runs` valid before-runs FAIL (N/A runs do not count)."""
    valid = [o for o in outcomes if o in OUTCOMES][:runs]
    fails = valid.count("FAIL")
    if fails >= min_fail:
        return "admitted"
    if len(valid) - fails > runs - min_fail:
        return "not_reproduced"
    return "undecided"
