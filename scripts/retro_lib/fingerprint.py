"""Cheap harness fingerprint for the Stop hook: hash of (path, size, mtime_ns) of allowlisted files."""
from __future__ import annotations

import glob
import hashlib
import os
from pathlib import Path


def harness_files(allow: list[str]) -> list[Path]:
    found: set[Path] = set()
    for pattern in allow:
        for p in glob.glob(os.path.expanduser(pattern), recursive=True):
            path = Path(p)
            if path.is_file():
                found.add(path.resolve())
    return sorted(found)


def harness_fingerprint(allow: list[str]) -> str:
    h = hashlib.sha256()
    for path in harness_files(allow):
        st = path.stat()
        h.update(f"{path}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.hexdigest()[:16]


def allow_for(cfg) -> list[str]:
    """The user's allowlist plus installed_plugins.json (other plugins' versions change behavior too)."""
    return [*cfg.harness_allow, str(cfg.claude_config_dir / "plugins" / "installed_plugins.json")]
