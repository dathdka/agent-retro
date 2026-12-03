"""retro CLI: every number /retro shows comes from here (design §5). Prints JSON or markdown.

Exit codes: 0 ok, 1 error, 2 usage, 3 paid action needs --yes (the estimate is printed instead).
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script dir from sys.path

from retro_lib import (arms, cases, config, datastore, escaped, judge, recurrence, scoreboard,  # noqa: E402
                       snapshot, stats)

ROOT = Path(__file__).resolve().parent.parent
NEEDS_YES = 3
SETUP_HINT = ('Optional (not applied): set "cleanupPeriodDays": 90 in your Claude settings.json so transcripts '
              "outlive a monthly retro (design §5.13). retro never edits Claude settings.")


class CliError(RuntimeError):
    pass


def out(obj) -> None:
    print(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=1))


def _cfg(need_data: bool = True) -> config.Config:
    cfg = config.load_config()
    if cfg is None:
        raise CliError(f"no config at {config.config_path()}: run `retro.py setup`")
    if need_data and not (cfg.data_dir / ".git").exists():
        raise CliError(f"data dir {cfg.data_dir} is not set up: run `retro.py setup`")
    return cfg


def _case(cfg: config.Config, case_id: str) -> cases.Case:
    d = cfg.data_dir / "cases" / case_id
    if not (d / "case.toml").exists():
        raise CliError(f"no case {case_id} in {cfg.data_dir / 'cases'}")
    return cases.load_case(d)


def _locked(cfg: config.Config, case_id: str) -> cases.Case:
    c = _case(cfg, case_id)
    if not cases.is_locked_valid(c):
        raise CliError(f"case {case_id} is not approved (or was edited after approval): run `case approve`")
    return c


def _admitted(cfg: config.Config, case_id: str) -> cases.Case:
    c = _locked(cfg, case_id)
    if c.status != "active":
        raise CliError(f"case {case_id} is not admitted by the RED gate (status {c.status}): run `red` first")
    return c


def _results(cfg: config.Config, case_id: str) -> Path:
    return cfg.data_dir / "results" / case_id


def cmd_setup(a) -> int:
    path = config.config_path()
    if not path.exists():
        config.write_template(path)
        out({"config": str(path), "next": "edit the FILL values, then run setup again", "hint": SETUP_HINT})
        return 0
    cfg = _cfg(need_data=False)
    datastore.init(cfg.data_dir)
    out({"config": str(path), "data_dir": str(cfg.data_dir), "hint": SETUP_HINT})
    return 0


def cmd_snapshot(a) -> int:
    sha, fp = snapshot.snapshot(_cfg())
    out({"harness_version": sha, "fingerprint": fp})
    return 0


def cmd_signals(a) -> int:
    path = _cfg().data_dir / "signals" / f"{a.period}.jsonl"
    rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    out([r for r in rows if r.get("kind") != "situation"])
    return 0


def cmd_candidates(a) -> int:
    out(escaped.candidates(_cfg(), a.since))
    return 0


def cmd_case(a) -> int:
    cfg = _cfg()
    if a.action == "list":
        rows = []
        for toml in sorted((cfg.data_dir / "cases").glob("*/case.toml")):
            c = cases.load_case(toml.parent)
            rows.append({"id": c.id, "kind": c.kind, "status": c.status, "locked": cases.is_locked_valid(c)})
        out(rows)
        return 0
    if not a.id:
        raise CliError(f"case {a.action} needs an id")
    d = cfg.data_dir / "cases" / a.id
    if a.action == "approve":
        cases.approve(d, cfg.max_active_cases)
        out({"case": a.id, "status": "approved", "rubric_hash": cases.load_case(d).rubric_hash})
        return 0
    if d.exists():
        raise CliError(f"{d} already exists")
    d.mkdir(parents=True)
    shutil.copyfile(ROOT / "templates" / "RUBRIC.md", d / "RUBRIC.md")
    text = (ROOT / "templates" / "case.toml").read_text(encoding="utf-8").replace("CASE_ID", a.id)
    text = text.replace('kind = "preference"', f'kind = "{a.kind}"', 1)
    (d / "case.toml").write_text(text, encoding="utf-8")
    (d / "RUBRIC.md").write_text((d / "RUBRIC.md").read_text().replace("CASE_ID", a.id), encoding="utf-8")
    out({"case": a.id, "dir": str(d), "next": "draft RUBRIC.md and case.toml, then get the human's approval"})
    return 0


def cmd_estimate(a) -> int:
    cfg = _cfg()
    out(stats.estimate(cfg, _case(cfg, a.id), a.runs, a.arms.split(",")))
    return 0


def _next_run(cfg: config.Config, case_id: str, prefix: str) -> str:
    taken = {p.name.split(".")[0] for p in _results(cfg, case_id).glob(f"{prefix}-*.meta.json")}
    n = 1
    while f"{prefix}-{n:02d}" in taken or arms.run_dir_for(cfg, case_id, f"{prefix}-{n:02d}").exists():
        n += 1
    return f"{prefix}-{n:02d}"


def cmd_load_check(a) -> int:
    cfg = _cfg()
    c = _locked(cfg, a.id)
    if not a.yes:
        out({"runs": 1, "usd": round(c.default_cost_usd * stats.LOAD_CHECK_SHARE, 2), "note": "list price; add --yes"})
        return NEEDS_YES
    run_dir = arms.prepare(cfg, c, a.arm, _next_run(cfg, c.id, f"{a.arm}-check"))
    ok, text, cost = arms.load_check(cfg, c, a.arm, run_dir)
    out({"ok": ok, "answer": text, "cost": cost, "run_dir": str(run_dir)})
    return 0


def cmd_run(a) -> int:
    cfg = _cfg()
    c = _admitted(cfg, a.id) if a.arm == "after" else _locked(cfg, a.id)
    est = stats.estimate(cfg, c, a.runs, [a.arm])
    if not a.yes:
        out(est)
        return NEEDS_YES
    version, _ = snapshot.snapshot(cfg)
    metas, spent = [], 0.0
    for _ in range(a.runs):
        if spent >= cfg.batch_cost_cap_usd:
            break
        meta = arms.run(cfg, c, a.arm, _next_run(cfg, c.id, a.arm), harness_version=version,
                        fallback_cost=est["per_run_usd"])
        spent += float(meta.get("cost") or 0)
        metas.append({k: meta.get(k) for k in ("run", "status", "cost", "cost_unknown", "secs")})
    out({"case": c.id, "arm": a.arm, "harness_version": version, "runs": metas, "spent_usd": round(spent, 2),
         "stopped_at_cap": len(metas) < a.runs, "cap_usd": cfg.batch_cost_cap_usd})
    return 0


def cmd_judge(a) -> int:
    cfg = _cfg()
    c = _case(cfg, a.id)
    res = _results(cfg, c.id)
    rows = []
    for row in judge.outcomes(c, res):
        if row["outcome"] == "NEEDS_AI":
            row = {**row, **{k: v for k, v in judge.judge_run(c, res, row["run"]).items()
                             if k in ("pending_questions", "last_text")}}
        rows.append(row)
    out(rows)
    return 0


def cmd_grade(a) -> int:
    cfg = _cfg()
    judge.record_ai_grade(_results(cfg, a.id), a.run, a.outcome, a.quote)
    out({"case": a.id, "run": a.run, "outcome": a.outcome})
    return 0


def _arm_outcomes(cfg: config.Config, c: cases.Case, arm: str) -> list[dict]:
    return [r for r in judge.outcomes(c, _results(cfg, c.id)) if r["arm"] == arm]


def cmd_red(a) -> int:
    cfg = _cfg()
    c = _locked(cfg, a.id)
    before = [r["outcome"] for r in _arm_outcomes(cfg, c, "before")]
    gate = cases.red_gate(before)
    if gate in ("admitted", "not_reproduced") and c.status == "approved":
        cases.set_status(c.dir, "active" if gate == "admitted" else "not_reproduced")
    out({"case": c.id, "before": before, "gate": gate})
    return 0


def _previous_change(cfg: config.Config, change: str) -> dict | None:
    path = cfg.data_dir / "changes.jsonl"
    rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    rows = [r for r in rows if r["change"] == change]
    return rows[-1] if rows else None


def cmd_decide(a) -> int:
    cfg = _cfg()
    c = _admitted(cfg, a.id)
    period = a.period or datetime.now().strftime("%Y-%m")
    before, after = _arm_outcomes(cfg, c, "before"), _arm_outcomes(cfg, c, "after")
    prev = _previous_change(cfg, a.change)
    pending = 0
    if prev and prev["decision"] == "pending":  # counts retro periods, not repeated decide calls
        pending = prev.get("periods_pending", 0) + (prev.get("period") != period)
    worse = 0  # v0: old cases are not re-run automatically; run their after arm to check them
    d = stats.decide([r["outcome"] for r in before], [r["outcome"] for r in after], worse, pending,
                     cfg.alpha, cfg.pending_max_periods)
    rows = before + after
    row = {"ts": datetime.now().isoformat(timespec="seconds"), "period": period, "change": a.change, "case_id": c.id,
           **d,
           "n": list(d["n"]), "by_machine": sum(r["by"] == "machine" for r in rows),
           "by_ai": sum(r["by"] == "ai" for r in rows), "worse_old_cases": worse,
           "worse_note": "v0: other cases not re-run", "periods_pending": pending, "level": 3,
           "harness_version": next((r["harness_version"] for r in reversed(after) if r["harness_version"]), "")}
    datastore.append_jsonl(cfg.data_dir / "changes.jsonl", row)
    out(row)
    return 0


def cmd_recurrence(a) -> int:
    cfg = _cfg()
    out(recurrence.period_counts(cfg, _case(cfg, a.id), a.period))
    return 0


def cmd_confirm(a) -> int:
    recurrence.confirm(_cfg(), a.id, a.session, a.line, a.verdict == "yes")
    out({"case": a.id, "session": a.session, "line": a.line, "is_violation": a.verdict == "yes"})
    return 0


def cmd_scoreboard(a) -> int:
    out(scoreboard.render(_cfg(), a.period or datetime.now().strftime("%Y-%m")))
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="retro.py", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup", help="write the config template, then create the data dir").set_defaults(fn=cmd_setup)
    sub.add_parser("snapshot", help="record the harness version").set_defaults(fn=cmd_snapshot)
    s = sub.add_parser("signals", help="signals of a period (YYYY-MM)")
    s.add_argument("--period", required=True)
    s.set_defaults(fn=cmd_signals)
    s = sub.add_parser("candidates", help="escaped-defect candidates since a date")
    s.add_argument("--since", required=True)
    s.set_defaults(fn=cmd_candidates)
    s = sub.add_parser("case", help="case new <id> --kind K | case approve <id> | case list")
    s.add_argument("action", choices=("new", "approve", "list"))
    s.add_argument("id", nargs="?")
    s.add_argument("--kind", choices=cases.KINDS, default="preference")
    s.set_defaults(fn=cmd_case)
    s = sub.add_parser("estimate", help="list-price estimate for a batch")
    s.add_argument("id")
    s.add_argument("--arms", default="before,after")
    s.add_argument("--runs", type=int, required=True)
    s.set_defaults(fn=cmd_estimate)
    s = sub.add_parser("load-check", help="prove an arm's harness loads (paid: needs --yes)")
    s.add_argument("id")
    s.add_argument("--arm", choices=("before", "after"), required=True)
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_load_check)
    s = sub.add_parser("run", help="run N measured runs of one arm (paid: needs --yes)")
    s.add_argument("id")
    s.add_argument("--arm", choices=("before", "after"), required=True)
    s.add_argument("--runs", type=int, required=True)
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_run)
    s = sub.add_parser("judge", help="outcome of every run; NEEDS_AI rows carry the questions")
    s.add_argument("id")
    s.set_defaults(fn=cmd_judge)
    s = sub.add_parser("grade", help="record an AI grade with a quote")
    s.add_argument("id")
    s.add_argument("run")
    s.add_argument("outcome", choices=("PASS", "FAIL"))
    s.add_argument("--quote", required=True)
    s.set_defaults(fn=cmd_grade)
    s = sub.add_parser("red", help="RED gate on the before arm; admitted cases become active")
    s.add_argument("id")
    s.set_defaults(fn=cmd_red)
    s = sub.add_parser("decide", help="keep / pending / remove for a change")
    s.add_argument("id")
    s.add_argument("--change", required=True)
    s.add_argument("--period", help="retro period YYYY-MM (default: this month)")
    s.set_defaults(fn=cmd_decide)
    s = sub.add_parser("recurrence", help="level-2 counts for a preference case")
    s.add_argument("id")
    s.add_argument("--period", required=True)
    s.set_defaults(fn=cmd_recurrence)
    s = sub.add_parser("confirm", help="record the LLM yes/no for one cheap recurrence hit")
    s.add_argument("id")
    s.add_argument("session")
    s.add_argument("line", type=int)
    s.add_argument("verdict", choices=("yes", "no"))
    s.set_defaults(fn=cmd_confirm)
    s = sub.add_parser("scoreboard", help="write and print scoreboard.md")
    s.add_argument("--period")
    s.set_defaults(fn=cmd_scoreboard)
    return p


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    try:
        return a.fn(a)
    except (CliError, config.ConfigError, cases.CaseError, arms.ArmError, datastore.SecretFound, ValueError,
            RuntimeError) as exc:
        print(f"retro: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
