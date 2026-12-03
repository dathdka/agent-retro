"""Harness version (design §5.8): mirror allowlisted harness files into <data_dir>/harness/tree and commit.

Ported from ~/.harness-snapshots/snapshot.py; allowlist and reviewed false positives come from config.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from retro_lib import datastore
from retro_lib.config import Config
from retro_lib.fingerprint import allow_for, harness_files, harness_fingerprint

NEVER = re.compile(r"(^|/)(settings\.local\.json|\.credentials\.json)$|\.jsonl$")
GIT_ID = ("-c", "user.name=retro", "-c", "user.email=retro@localhost")


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def _fp_map_path(cfg: Config) -> Path:
    return cfg.data_dir / "state" / "fingerprints.json"


def _remember(cfg: Config, fp: str, sha: str) -> None:
    path = _fp_map_path(cfg)
    known = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    known[fp] = sha
    datastore.write_json_atomic(path, known)


def _last_harness_sha(cfg: Config) -> str | None:
    out = _git(cfg.data_dir, "log", "-1", "--format=%h", "--", "harness/tree").stdout.strip()
    return out or None


def snapshot(cfg: Config) -> tuple[str, str]:
    """Return (harness version SHA, fingerprint). Raises datastore.SecretFound with nothing committed."""
    sources = [p for p in harness_files(allow_for(cfg)) if not NEVER.search(str(p))]
    ignore = {tuple(k) for k in cfg.secret_ignore}
    hits = datastore.scan_secrets(sources, ignore)
    if hits:
        raise datastore.SecretFound(hits)
    fp = harness_fingerprint(allow_for(cfg))
    tree = cfg.data_dir / "harness" / "tree"
    wanted = {tree / str(p).lstrip("/"): p for p in sources}
    if tree.exists():
        for existing in tree.rglob("*"):
            if existing.is_file() and existing not in wanted:
                existing.unlink()
    for dest, src in wanted.items():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
    _git(cfg.data_dir, "add", "-A", "--", "harness/tree")
    if _git(cfg.data_dir, "diff", "--cached", "--quiet", "--", "harness/tree").returncode != 0:
        res = _git(cfg.data_dir, *GIT_ID, "commit", "-q", "-m", f"harness {fp}", "--", "harness/tree")
        if res.returncode != 0:
            raise RuntimeError(f"git commit failed: {res.stderr.strip()}")
    sha = _last_harness_sha(cfg)
    if sha is None:
        raise RuntimeError("no harness files matched the allowlist")
    _remember(cfg, fp, sha)
    return sha, fp


def version_for(cfg: Config, fingerprint: str) -> str | None:
    """Harness version SHA for a fingerprint recorded by the hook, or None if no snapshot saw it."""
    path = _fp_map_path(cfg)
    if path.exists():
        sha = json.loads(path.read_text(encoding="utf-8")).get(fingerprint)
        if sha:
            return sha
    out = _git(cfg.data_dir, "log", "-1", "--format=%h", "--grep", f"^harness {fingerprint}$").stdout.strip()
    return out or None
