"""The per-user data dir: a git repo with signals, sessions, cases, results and harness snapshots."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

LAYOUT = ("signals", "sessions", "state", "cases", "results", "harness", "log")
GITIGNORE = "state/\nlog/\n"
SECRETS = [
    re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"),
    re.compile(r"glpat-[A-Za-z0-9_-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)[A-Za-z_]*(api[_-]?key|key|secret|password|passwd|pwd|token)[\"']?\s*[:=]\s*[\"']?"
               r"[A-Za-z0-9/+_\-]{12,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{16,}"),
    re.compile(r"\w+://[^/\s:@]+:[^/\s@]+@"),
]


class SecretFound(Exception):
    def __init__(self, files: list[str]):
        super().__init__("secret-like content in: " + ", ".join(files))
        self.files = files


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def init(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    for sub in LAYOUT:
        (data_dir / sub).mkdir(exist_ok=True)
    gi = data_dir / ".gitignore"
    if not gi.exists():
        gi.write_text(GITIGNORE, encoding="utf-8")
    if not (data_dir / ".git").exists():
        _git(data_dir, "init", "-q")


def append_jsonl(path: Path, record: dict) -> None:
    """Append one JSON line with a single write on an O_APPEND fd, so concurrent writers never interleave."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def write_json_atomic(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
    os.replace(tmp, path)


def _match_key(path: Path, match: str) -> tuple[str, str]:
    return str(path), hashlib.sha256(match.encode()).hexdigest()[:16]


def ignore_entries(path: Path) -> set[tuple[str, str]]:
    """Every current match in `path` as an ignore key (for a human-reviewed false positive)."""
    text = path.read_text(encoding="utf-8", errors="ignore")
    return {_match_key(path, m.group(0)) for rx in SECRETS for m in rx.finditer(text)}


def scan_secrets(paths: list[Path], ignore: set[tuple[str, str]] | None = None) -> list[str]:
    ignore = ignore or set()
    hits = []
    for p in paths:
        text = p.read_text(encoding="utf-8", errors="ignore")
        if any(_match_key(p, m.group(0)) not in ignore for rx in SECRETS for m in rx.finditer(text)):
            hits.append(str(p))
    return hits


def _changed_files(data_dir: Path) -> list[Path]:
    out = _git(data_dir, "status", "--porcelain", "-z", "--untracked-files=all").stdout
    files = []
    for entry in filter(None, out.split("\0")):
        p = data_dir / entry[3:]
        if p.is_file():
            files.append(p)
    return files


def commit(data_dir: Path, message: str, ignore: set[tuple[str, str]] | None = None) -> str | None:
    """Commit every change; raise SecretFound (nothing committed) on a secret; None when nothing changed."""
    hits = scan_secrets(_changed_files(data_dir), ignore)
    if hits:
        raise SecretFound(hits)
    _git(data_dir, "add", "-A")
    if _git(data_dir, "diff", "--cached", "--quiet").returncode == 0:
        return None
    res = _git(data_dir, "-c", "user.name=retro", "-c", "user.email=retro@localhost", "commit", "-q", "-m", message)
    if res.returncode != 0:
        raise RuntimeError(f"git commit failed: {res.stderr.strip()}")
    return _git(data_dir, "rev-parse", "--short", "HEAD").stdout.strip()
