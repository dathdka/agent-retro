"""scoreboard.md (design §5.6): headline, one row per change, and the period section."""
from __future__ import annotations

import json
import statistics
from collections import Counter
from pathlib import Path

from retro_lib import cases, recurrence
from retro_lib.config import Config

SHOWN_KINDS = ("interrupt", "tool_rejected", "correction", "recurrence_hit")
HEAD_LINES = 400  # the first assistant request appears early; never read whole transcripts


def _jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def _latest_changes(cfg: Config) -> list[dict]:
    latest: dict[str, dict] = {}
    for row in _jsonl(cfg.data_dir / "changes.jsonl"):
        latest[row["change"]] = row
    return list(latest.values())


def _all_cases(cfg: Config) -> list[cases.Case]:
    out = []
    for toml in sorted((cfg.data_dir / "cases").glob("*/case.toml")):
        try:
            out.append(cases.load_case(toml.parent))
        except cases.CaseError:
            continue
    return out


def _previous(period: str) -> str:
    y, m = map(int, period.split("-"))
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


def _session_head(path: Path) -> tuple[str, int | None]:
    """(first timestamp, base context tokens of the first request) from the head of a transcript."""
    ts, base = "", None
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for i, line in enumerate(fh):
            if i >= HEAD_LINES:
                break
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = ts or rec.get("timestamp", "")
            usage = rec.get("message", {}).get("usage") if rec.get("type") == "assistant" else None
            if usage:
                base = sum(int(usage.get(k) or 0) for k in
                           ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                break
    return ts, base


def _base_context(cfg: Config, period: str) -> list[int]:
    out = []
    for root in cfg.transcript_roots:
        for t in root.glob("*/*.jsonl"):
            ts, base = _session_head(t)
            if base is not None and ts[:7] == period:
                out.append(base)
    return out


def _change_rows(changes: list[dict]) -> list[str]:
    rows = ["| Thay đổi | Harness | Trước → sau | n | p | Chấm | Mức | Quyết định |", "|---|---|---|---|---|---|---|---|"]
    for c in changes:
        n = c.get("n") or [0, 0]
        rows.append(f"| {c['change']} | {c.get('harness_version', '')} | {c['before']} → {c['after']} | "
                    f"{n[0]}/{n[1]} | {c['p']} | {c.get('by_machine', 0)} máy / {c.get('by_ai', 0)} AI | "
                    f"{c.get('level', '')} | {c['decision']} |")
    return rows


def render(cfg: Config, period: str) -> str:
    changes = _latest_changes(cfg)
    known = [c for c in _all_cases(cfg) if c.status in ("active", "retired")]
    fixed = sum(c["decision"] == "keep" for c in changes)
    worse = sum(int(c.get("worse_old_cases") or 0) > 0 for c in changes)
    worse_text = ("số ca tệ đi: chưa đo (v0)" if any(c.get("worse_note") for c in changes)
                  else f"{worse} ca tệ đi")
    lines = ["# Bảng điểm retro", "",
             f"Trong {len(known)} lỗi cũ của bạn, {fixed} ca đổi từ fail sang pass, {worse_text}.", "",
             "## Thay đổi harness", "", *_change_rows(changes), ""]
    gone = [c.id for c in _all_cases(cfg) if c.status == "not_reproduced"]
    if gone:
        lines[4:4] = [f"Ca không tái hiện: {', '.join(gone)} (cổng RED; không đo thay đổi nào).", ""]
    prev = _previous(period)
    now_c = Counter(r["kind"] for r in _jsonl(cfg.data_dir / "signals" / f"{period}.jsonl"))
    prev_c = Counter(r["kind"] for r in _jsonl(cfg.data_dir / "signals" / f"{prev}.jsonl"))
    lines += [f"## Kỳ {period}", "", f"| Tín hiệu | {prev} | {period} |", "|---|---|---|"]
    lines += [f"| {k} | {prev_c[k]} | {now_c[k]} |" for k in SHOWN_KINDS]
    lines += ["", "| Ca lệch ý | Phiên có tình huống | Khớp mẫu | Đã xác nhận | Nhãn |", "|---|---|---|---|---|"]
    for c in known:
        if c.kind == "preference" and c.recurrence:
            r = recurrence.period_counts(cfg, c, period)
            confirmed = "chưa đủ" if r["confirmed"] is None else r["confirmed"]
            lines.append(f"| {c.id} | {r['sessions_with_situation']} | {r['hits']} | {confirmed} | {r['label']} |")
    bases = _base_context(cfg, period)
    base = f"{int(statistics.median(bases))} token" if bases else "n/a"
    lines += ["", f"Base context (median, {len(bases)} phiên): {base}. Chi phí mỗi phiên: n/a (v0).", ""]
    text = "\n".join(lines)
    (cfg.data_dir / "scoreboard.md").write_text(text, encoding="utf-8")
    return text
