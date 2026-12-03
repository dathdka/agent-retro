"""Numbers for the scoreboard (design §5.5): one-sided Fisher, keep/pending/remove, list-price estimate."""
from __future__ import annotations

import json
import statistics
from math import comb

from retro_lib.cases import Case
from retro_lib.config import Config

LOAD_CHECK_SHARE = 0.1  # load-check cost as a share of default_cost_usd until history exists


def fisher_one_sided(after_pass: int, after_n: int, before_pass: int, before_n: int) -> float:
    """P(after passes >= observed | total passes fixed): hypergeometric tail, H1 = after is better."""
    total, n = after_pass + before_pass, after_n + before_n
    denom = comb(n, total)
    top = min(after_n, total)
    return sum(comb(after_n, k) * comb(before_n, total - k) for k in range(after_pass, top + 1)) / denom


def _valid(outcomes: list[str]) -> list[str]:
    return [o for o in outcomes if o in ("PASS", "FAIL")]


def decide(before: list[str], after: list[str], worse_old_cases: int, periods_pending: int,
           alpha: float, max_pending: int) -> dict:
    b, a = _valid(before), _valid(after)
    bp, ap = b.count("PASS"), a.count("PASS")
    p = fisher_one_sided(ap, len(a), bp, len(b)) if a and b else 1.0
    better = bool(a and b) and ap / len(a) > bp / len(b)
    if worse_old_cases > 0 or not better:
        decision = "remove"
    elif p <= alpha:
        decision = "keep"
    else:
        decision = "pending" if periods_pending < max_pending else "remove"
    return {"decision": decision, "p": round(p, 4), "n": (len(b), len(a)),
            "before": f"{bp}/{len(b)}", "after": f"{ap}/{len(a)}"}


def _history(cfg: Config, case: Case) -> list[float]:
    costs = []
    for meta in (cfg.data_dir / "results" / case.id).glob("*.meta.json"):
        m = json.loads(meta.read_text(encoding="utf-8"))
        if m.get("status") == "OK" and m.get("cost"):
            costs.append(float(m["cost"]))
    return costs


def estimate(cfg: Config, case: Case, runs_per_arm: int, arms: list[str]) -> dict:
    """List-price estimate for a batch: median past run cost (load check included) or the case default."""
    runs = runs_per_arm * len(arms)
    history = _history(cfg, case)
    if history:
        per_run, basis = statistics.median(history), "history"
    else:
        per_run, basis = case.default_cost_usd * (1 + LOAD_CHECK_SHARE), "default"
    return {"case": case.id, "runs": runs, "per_run_usd": round(per_run, 3), "usd": round(per_run * runs, 2),
            "basis": basis, "note": "list price; also counts against your 5h/7d usage limits"}
