"""Stop hook (design §5.2 step 1): scan the new part of the transcript, record signals, print one line.

No LLM, no network, never exits non-zero. Prints {"systemMessage": ...} only when there are new signals.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import sys
import traceback
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script dir from sys.path

from retro_lib import datastore, signals  # noqa: E402
from retro_lib.config import Config, load_config  # noqa: E402
from retro_lib.fingerprint import allow_for, harness_fingerprint  # noqa: E402
from retro_lib.transcript import iter_records  # noqa: E402

KIND_ORDER = ("interrupt", "tool_rejected", "correction", "recurrence_hit")


def _line_count(path: Path) -> int:
    with open(path, "rb") as fh:
        return sum(chunk.count(b"\n") for chunk in iter(lambda: fh.read(1 << 20), b""))


def _recurrence_hits(cfg: Config, records: list[tuple[int, dict]]) -> list[dict]:
    try:
        from retro_lib import recurrence
    except ImportError:
        return []
    return recurrence.hook_hits(cfg, records)


def _last_model(records: list[tuple[int, dict]]) -> str | None:
    for _, rec in reversed(records):
        model = rec.get("message", {}).get("model") if rec.get("type") == "assistant" else None
        if model:
            return model
    return None


def _message(found: list[dict]) -> str:
    counts = {k: sum(s["kind"] == k for s in found) for k in KIND_ORDER}
    parts = ", ".join(f"{n} {k}" for k, n in counts.items() if n)
    return f"retro: +{len(found)} tín hiệu ({parts})"


def handle(payload: dict, cfg: Config | None, now: datetime) -> str | None:
    """Record new signals for this session; return the one-line message or None."""
    if cfg is None or os.environ.get("RETRO_IN_ARM"):
        return None
    sid, tpath = payload.get("session_id"), payload.get("transcript_path")
    if not sid or not tpath or not Path(tpath).is_file() or not (cfg.data_dir / "signals").is_dir():
        return None
    state_dir = cfg.data_dir / "state" / "offsets"
    state_dir.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^\w.-]", "_", sid)
    with open(state_dir / f"{name}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # one scan per session at a time; sessions never share a file
        return _scan(cfg, sid, Path(tpath), state_dir / f"{name}.json", now)


def _scan(cfg: Config, sid: str, tpath: Path, state_path: Path, now: datetime) -> str | None:
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"line": 0, "model": None}
    total = _line_count(tpath)  # complete lines only: a line still being written is read next time
    start = state["line"] if state["line"] <= total else 0
    records = list(iter_records(tpath, start, total))
    found = signals.detect(records, cfg.correction_phrases) + _recurrence_hits(cfg, records)
    month, ts = now.strftime("%Y-%m"), now.isoformat(timespec="seconds")
    fp = harness_fingerprint(allow_for(cfg)) if found or records else None
    for s in found:
        datastore.append_jsonl(cfg.data_dir / "signals" / f"{month}.jsonl",
                               {"ts": ts, "session_id": sid, "transcript": str(tpath), **s, "harness_fp": fp})
    commits, model = signals.commits_made(records), _last_model(records) or state.get("model")
    if commits or model != state.get("model"):
        datastore.append_jsonl(cfg.data_dir / "sessions" / f"{month}.jsonl",
                               {"ts": ts, "session_id": sid, "harness_fp": fp, "model": model, "commits": commits})
    datastore.write_json_atomic(state_path, {"line": total, "model": model})
    shown = [s for s in found if s["kind"] in KIND_ORDER]
    return _message(shown) if shown else None


def _log_error(cfg: Config | None) -> None:
    if cfg is None:
        return
    try:
        entry = {"ts": datetime.now().isoformat(timespec="seconds"), "error": traceback.format_exc(limit=3)}
        datastore.append_jsonl(cfg.data_dir / "log" / "errors.log", entry)
    except OSError:
        pass


def main() -> int:
    cfg = None
    try:
        cfg = load_config()
        msg = handle(json.load(sys.stdin), cfg, datetime.now())
        if msg:
            print(json.dumps({"systemMessage": msg}, ensure_ascii=False))
    except Exception:  # noqa: BLE001 - the hook must never break the session
        _log_error(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
