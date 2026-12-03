"""Per-user plugin config (design §5.10). Read from $RETRO_CONFIG or ~/.config/retro/config.toml."""
from __future__ import annotations

import os
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PATH = Path("~/.config/retro/config.toml")
TEMPLATE = Path(__file__).resolve().parents[2] / "templates" / "config.toml"
REQUIRED = ("data_dir", "claude_config_dir", "model", "effort")
DEFAULT_PHRASES = ["không phải vậy", "sai rồi", "tôi đã nói", "đã bảo", "that's wrong", "i told you", "i said"]


class ConfigError(ValueError):
    """Invalid or incomplete config file."""


@dataclass(frozen=True)
class Config:
    data_dir: Path
    claude_config_dir: Path
    model: str
    effort: str
    transcript_roots: list[Path]
    replay_root: Path
    repos: list[Path] = field(default_factory=list)
    author_email: str = ""
    harness_allow: list[str] = field(default_factory=list)
    runs_probe: int = 5
    runs_replay: int = 3
    batch_cost_cap_usd: float = 25.0
    max_active_cases: int = 20
    base_context_budget_tokens: int = 0
    correction_phrases: list[str] = field(default_factory=lambda: list(DEFAULT_PHRASES))
    claude_bin: str = "claude"
    pending_max_periods: int = 2
    alpha: float = 0.05
    secret_ignore: list[list[str]] = field(default_factory=list)


def _path(value: str) -> Path:
    return Path(os.path.expanduser(value))


def config_path(path: Path | None = None) -> Path:
    return _path(str(path or os.environ.get("RETRO_CONFIG") or DEFAULT_PATH))


def load_config(path: Path | None = None) -> Config | None:
    """Return the Config, None when the file does not exist; raise ConfigError when it is invalid."""
    p = config_path(path)
    if not p.is_file():
        return None
    try:
        raw = tomllib.loads(p.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{p}: {exc}") from exc
    missing = [k for k in REQUIRED if not raw.get(k)]
    if missing:
        raise ConfigError(f"{p}: missing {', '.join(missing)}")
    cfg_dir = _path(raw["claude_config_dir"])
    raw["data_dir"] = _path(raw["data_dir"])
    raw["claude_config_dir"] = cfg_dir
    raw["transcript_roots"] = [_path(r) for r in raw.get("transcript_roots", [str(cfg_dir / "projects")])]
    raw["replay_root"] = _path(raw.get("replay_root", "~/retro-replays"))
    raw["repos"] = [_path(r) for r in raw.get("repos", [])]
    known = set(Config.__dataclass_fields__)
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ConfigError(f"{p}: unknown keys {', '.join(unknown)}")
    cfg = Config(**raw)
    _validate(cfg, p)
    return cfg


def _validate(cfg: Config, p: Path) -> None:
    for name in ("runs_probe", "runs_replay", "max_active_cases", "pending_max_periods"):
        if getattr(cfg, name) < 1:
            raise ConfigError(f"{p}: {name} must be >= 1")
    if cfg.batch_cost_cap_usd <= 0 or not 0 < cfg.alpha < 1:
        raise ConfigError(f"{p}: batch_cost_cap_usd must be > 0 and 0 < alpha < 1")


def write_template(path: Path) -> None:
    """Copy the commented template; never overwrite an existing config."""
    if path.exists():
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(TEMPLATE, path)
