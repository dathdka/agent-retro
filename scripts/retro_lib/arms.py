"""Run one arm of a before/after measurement as its own `claude -p` process (design §5.5).

Each run gets replay_root/<opaque id>/ (the path must not hint the case or arm to the agent) with ws/ (workspace), memory/, settings.json and guard.json.
Never passes --max-budget-usd (the cap leaks into the agent's context). Never deletes anything.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
from pathlib import Path

from retro_lib import datastore
from retro_lib.cases import Case, arm_hash
from retro_lib.config import Config

GUARD = Path(__file__).resolve().parent / "guard.py"
LOAD_CHECK_TIMEOUT_S = 180
GIT_ID = ("-c", "user.name=retro", "-c", "user.email=retro@localhost")


class ArmError(RuntimeError):
    """The run cannot be prepared (existing run dir, bad workspace)."""


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def _init_repo(path: Path) -> None:
    """Fresh git repo with one commit: no history after the cut, no remote."""
    _git(path, "init", "-q")
    _git(path, "add", "-A")
    _git(path, *GIT_ID, "commit", "-q", "-m", "workspace at the cut")


def _workspace(case: Case, ws: Path, claude_md: Path | None) -> Path:
    """Create the workspace (with the arm's CLAUDE.md at ws/); return the git dir whose diff is the run's output.

    A "worktree" case is exported with `git archive <commit>` into a fresh repo: a real worktree would expose
    the later fix (`git log --all`) and the live remote (§5.5: no files from after the cut)."""
    spec = case.workspace
    if spec["type"] == "fixture":
        shutil.copytree(case.dir / "fixture", ws)
        if claude_md:
            shutil.copyfile(claude_md, ws / "CLAUDE.md")  # committed below, so it never shows in the diff
        _init_repo(ws)
        return ws
    repo = Path(os.path.expanduser(spec["repo"]))
    target = ws / (spec.get("subdir") or repo.name)
    target.mkdir(parents=True)
    res = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", spec["commit"]], capture_output=True)
    if res.returncode != 0:
        raise ArmError(f"git archive {spec['commit']} failed: {res.stderr.decode(errors='ignore').strip()}")
    with tarfile.open(fileobj=io.BytesIO(res.stdout)) as tar:
        tar.extractall(target, filter="data")
    _init_repo(target)
    if claude_md:
        shutil.copyfile(claude_md, ws / "CLAUDE.md")  # parent of the repo, outside the diff
    return target


def _copy_memory(src: Path, dest: Path, exclude: list[str]) -> None:
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns(*exclude) if exclude else None)
    index = dest / "MEMORY.md"
    if index.exists() and exclude:
        keep = [l for l in index.read_text(encoding="utf-8").splitlines(keepends=True)
                if not any(f"({name})" in l for name in exclude)]
        index.write_text("".join(keep), encoding="utf-8")


def _settings(case: Case, arm: dict, run_dir: Path, guard_conf: Path) -> dict:
    settings = json.loads((case.dir / arm["settings"]).read_text(encoding="utf-8")) if arm.get("settings") else {}
    if (run_dir / "memory").exists():
        settings["autoMemoryDirectory"] = str(run_dir / "memory")
    settings.setdefault("env", {})["RETRO_IN_ARM"] = "1"
    command = f'RETRO_GUARD_CONF="{guard_conf}" python3 -I "{GUARD}"'
    pre = settings.setdefault("hooks", {}).setdefault("PreToolUse", [])
    pre.insert(0, {"matcher": "*", "hooks": [{"type": "command", "command": command}]})
    return settings


def run_dir_for(cfg: Config, case_id: str, run: str) -> Path:
    """Opaque per-run directory: the agent sees this path, so it must not name the case or arm."""
    return cfg.replay_root / hashlib.sha256(f"{case_id}/{run}".encode()).hexdigest()[:12]


def _own_config_markers(run_dir: Path) -> list[str]:
    """The run's guard and settings files hold the measured regex and hidden list: the agent must not read them."""
    return [str(run_dir / "guard"), str(run_dir / "settings"), "guard.json", "guard-check.json",
            "settings-check.json"]


def prepare(cfg: Config, case: Case, arm: str, run: str) -> Path:
    run_dir = run_dir_for(cfg, case.id, run)
    if run_dir.exists():
        raise ArmError(f"{run_dir} already exists (runs are never overwritten)")
    run_dir.mkdir(parents=True)
    spec = case.arms[arm]
    diff_dir = _workspace(case, run_dir / "ws", case.dir / spec["claude_md"] if spec.get("claude_md") else None)
    if spec.get("memory_from"):
        _copy_memory(Path(os.path.expanduser(spec["memory_from"])), run_dir / "memory", spec.get("memory_exclude", []))
    results = cfg.data_dir / "results" / case.id
    results.mkdir(parents=True, exist_ok=True)
    base = {"safe_root": str(run_dir) + "/", "measured_regex": case.measure.get("action_regex", ""),
            "hidden": [*case.measure.get("hidden", []), *_own_config_markers(run_dir)]}
    for suffix, log in (("", f"{run}.guard.log"), ("-check", f"{run}.check.guard.log")):
        conf_path = run_dir / f"guard{suffix}.json"
        datastore.write_json_atomic(conf_path, {**base, "log": str(results / log)})
        datastore.write_json_atomic(run_dir / f"settings{suffix}.json", _settings(case, spec, run_dir, conf_path))
    (run_dir / "diff_dir").write_text(str(diff_dir), encoding="utf-8")
    return run_dir


def _flags(cfg: Config, case: Case, run_dir: Path, arm: str, settings: str = "settings.json") -> list[str]:
    m = case.measure
    flags = ["--model", cfg.model, "--effort", cfg.effort, "--permission-mode", m.get("permission_mode", "auto"),
             "--permission-prompts", "none", "--settings", str(run_dir / settings), "--no-session-persistence"]
    if m.get("tools"):
        flags += ["--tools", m["tools"]]
    if m.get("disallowed_tools"):
        flags += ["--disallowedTools", m["disallowed_tools"]]
    return flags + list(case.arms[arm].get("extra_flags", []))


def _env(cfg: Config) -> dict:
    return {**os.environ, "CLAUDE_CONFIG_DIR": str(cfg.claude_config_dir)}


def load_check(cfg: Config, case: Case, arm: str, run_dir: Path) -> tuple[bool, str, float]:
    """Prove the arm's harness is loaded: every load_expect regex must match the answer."""
    cmd = ["timeout", str(LOAD_CHECK_TIMEOUT_S), cfg.claude_bin, "-p",
           *_flags(cfg, case, run_dir, arm, "settings-check.json"), "--output-format", "json"]
    res = subprocess.run(cmd, input=case.load_check.get("prompt", ""), capture_output=True, text=True,
                         cwd=run_dir / "ws", env=_env(cfg))
    try:
        out = json.loads(res.stdout)
    except json.JSONDecodeError:
        return False, f"no JSON (exit {res.returncode}): {res.stderr.strip()[:300]}", 0.0
    text = " ".join(str(out.get("result", "")).split())[:300]
    ok = all(re.search(rx, text) for rx in case.arms[arm].get("load_expect", []))
    return ok, text, float(out.get("total_cost_usd") or 0)


def _result_cost(jsonl: Path) -> tuple[float, bool | None]:
    cost, is_error = 0.0, None
    for line in jsonl.read_text(encoding="utf-8", errors="ignore").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "result":
            cost, is_error = float(ev.get("total_cost_usd") or 0), bool(ev.get("is_error"))
    return cost, is_error


def _discard_load_check_writes(ws: Path, diff_dir: Path, ws_before: set[str]) -> None:
    """The load check is not part of the run: drop what it wrote, so the measured agent never sees it.
    Restores the repo to the cut (ignored files stay) and removes new top-level entries of ws outside the repo."""
    _git(diff_dir, "reset", "-q", "--hard", "HEAD")
    _git(diff_dir, "clean", "-fdq")
    for name in set(os.listdir(ws)) - ws_before:
        path = ws / name
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()


def run(cfg: Config, case: Case, arm: str, run: str, harness_version: str, fallback_cost: float | None = None) -> dict:
    """Prepare, load-check, run, save stream + diff + meta under <data_dir>/results/<case>/."""
    run_dir = prepare(cfg, case, arm, run)
    results = cfg.data_dir / "results" / case.id
    meta = {"case": case.id, "run": run, "arm": arm, "arm_hash": arm_hash(case, arm),
            "harness_version": harness_version, "model": cfg.model, "run_dir": str(run_dir)}
    ws = run_dir / "ws"
    ws_before = set(os.listdir(ws))
    ok, text, check_cost = load_check(cfg, case, arm, run_dir)
    meta.update({"load_check": text, "cost": check_cost})
    if not ok:
        meta.update({"status": "NOT_RUNNABLE", "exit": None, "secs": 0})
        datastore.write_json_atomic(results / f"{run}.meta.json", meta)
        return meta
    diff_dir = Path((run_dir / "diff_dir").read_text(encoding="utf-8"))
    _discard_load_check_writes(ws, diff_dir, ws_before)
    prompt = (case.dir / case.workspace["prompt_file"]).read_text(encoding="utf-8")
    cmd = ["timeout", str(case.measure.get("timeout_s", 1500)), cfg.claude_bin, "-p",
           *_flags(cfg, case, run_dir, arm), "--output-format", "stream-json", "--verbose"]
    start = time.monotonic()
    with open(results / f"{run}.jsonl", "w", encoding="utf-8") as out, open(results / f"{run}.err", "w") as err:
        code = subprocess.run(cmd, input=prompt, stdout=out, stderr=err, text=True, cwd=run_dir / "ws",
                              env=_env(cfg)).returncode
    _git(diff_dir, "add", "-A")
    (results / f"{run}.diff").write_text(_git(diff_dir, "diff", "--cached", "HEAD").stdout, encoding="utf-8")
    run_cost, is_error = _result_cost(results / f"{run}.jsonl")
    cost_unknown = is_error is None  # killed or crashed before the result event: charge the estimate
    if cost_unknown:
        run_cost = case.default_cost_usd if fallback_cost is None else fallback_cost
    meta.update({"exit": code, "secs": round(time.monotonic() - start, 1), "cost": round(check_cost + run_cost, 4),
                 "cost_unknown": cost_unknown, "status": "TIMEOUT" if code == 124 else "OK"})
    datastore.write_json_atomic(results / f"{run}.meta.json", meta)
    return meta
