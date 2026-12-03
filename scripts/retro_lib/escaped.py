"""Type-1 candidates (design §5.3): fix/hotfix/revert commits, the commits whose lines they changed, and the
sessions that made those commits. Ported from an earlier standalone escaped-candidates tool.
Candidates only: the human decides at /retro which are real escaped defects."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from retro_lib.config import Config

FIX_GREP = "^(fix|hotfix|revert)"
TEST_PATH = re.compile(r"(^|/)(test|tests|__tests__)/|\.(spec|test)\.")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? ")
BLAME_SHA = re.compile(r"^([0-9a-f]{40}) \d+ \d+")


def _git(repo: Path, *args: str, stdin: str | None = None) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], input=stdin, capture_output=True, text=True).stdout


def fix_commits(repo: Path, since: str, author_email: str) -> list[tuple[str, str, str]]:
    """(sha, date, subject) per fix commit; the same patch on several branches counts once (earliest)."""
    log = _git(repo, "log", "--all", "--no-merges", f"--since={since}", f"--author={author_email}",
               "-i", "-E", f"--grep={FIX_GREP}", "--reverse", "--format=%H%x09%cs%x09%s")
    out, seen = [], set()
    for line in log.splitlines():
        sha, day, subject = line.split("\t", 2)
        pid = _git(repo, "patch-id", "--stable", stdin=_git(repo, "show", sha)).split(" ")[0]
        if pid and pid in seen:
            continue
        seen.add(pid)
        out.append((sha, day, subject))
    return out


def origin_commits(repo: Path, fix_sha: str) -> dict[str, int]:
    """origin sha -> number of old lines (in fix_sha^) that fix_sha changed, ignoring test files."""
    counts: dict[str, int] = {}
    files = _git(repo, "diff", "--name-only", f"{fix_sha}^", fix_sha).split()
    for path in (f for f in files if not TEST_PATH.search(f)):
        for line in _git(repo, "diff", "-U0", f"{fix_sha}^", fix_sha, "--", path).splitlines():
            m = HUNK.match(line)
            if not m:
                continue
            start, length = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
            if length == 0:
                continue
            blame = _git(repo, "blame", "--porcelain", "-L", f"{start},+{length}", f"{fix_sha}^", "--", path)
            for b in blame.splitlines():
                m2 = BLAME_SHA.match(b)
                if m2:
                    counts[m2.group(1)] = counts.get(m2.group(1), 0) + 1
    return counts


def sessions_mentioning(sha: str, roots: list[Path]) -> list[str]:
    """Session ids whose transcript mentions sha[:8], ordered by their first timestamp."""
    hits = []
    for root in roots:
        for t in root.resolve().glob("*/*.jsonl"):
            text = t.read_text(encoding="utf-8", errors="ignore")
            if sha[:8] in text:
                m = re.search(r'"timestamp":\s*"([^"]+)"', text)
                hits.append((m.group(1) if m else "", t.stem))
    return [sid for _, sid in sorted(set(hits))]


def sessions_from_log(data_dir: Path, sha: str) -> list[str]:
    """Session ids whose recorded commits (sessions/*.jsonl, written by the Stop hook) match sha."""
    found: list[str] = []
    for f in sorted((data_dir / "sessions").glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if any(sha.startswith(c) for c in row.get("commits") or []) and row["session_id"] not in found:
                found.append(row["session_id"])
    return found


def _sessions(cfg: Config, origins: dict[str, int]) -> tuple[list[str], str]:
    logged = [s for o in origins for s in sessions_from_log(cfg.data_dir, o)]
    if logged:
        return list(dict.fromkeys(logged)), "sessions"
    grepped = [s for o in origins for s in sessions_mentioning(o, cfg.transcript_roots)]
    return (list(dict.fromkeys(grepped)), "grep") if grepped else ([], "none")


def candidates(cfg: Config, since: str) -> list[dict]:
    out = []
    for repo in cfg.repos:
        email = cfg.author_email or _git(repo, "config", "user.email").strip()
        for sha, day, subject in fix_commits(repo, since, email):
            origins = origin_commits(repo, sha)
            sessions, source = _sessions(cfg, origins)
            out.append({"repo": str(repo), "fix_sha": sha, "fix_date": day, "subject": subject,
                        "origins": origins, "sessions": sessions, "session_source": source})
    return out
