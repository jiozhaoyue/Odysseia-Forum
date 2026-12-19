"""Single source of truth for external data root resolution.

Code and data are strictly separated:
1. ODY_DATA_ROOT environment variable (highest priority)
2. config.local.json -> "data_root" (gitignored local override)
3. ~/.local/share/odysseia-data (default outside the code repo)
"""

from __future__ import annotations

import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_ROOT = Path.home() / ".local" / "share" / "odysseia-data"


def get_data_root() -> Path:
    env_val = os.environ.get("ODY_DATA_ROOT", "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()

    local_cfg = REPO_ROOT / "config.local.json"
    if local_cfg.is_file():
        try:
            payload = json.loads(local_cfg.read_text(encoding="utf-8"))
            cfg_root = str(payload.get("data_root", "")).strip()
            if cfg_root:
                return Path(cfg_root).expanduser().resolve()
        except (OSError, json.JSONDecodeError):
            pass

    return DEFAULT_DATA_ROOT.resolve()


def get_db_path() -> Path:
    env_db = os.environ.get("ODY_DB_PATH", "").strip()
    if env_db:
        return Path(env_db).expanduser().resolve()

    data_root = get_data_root()
    candidates = (
        data_root / "db" / "project.db",
        data_root / "db" / "ody.sqlite3",
        data_root / "db" / "database.db",
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    return data_root / "db" / "database.db"


def normalize_relative_path(raw_path: str) -> str:
    """Normalize a stored attachment path into a safe POSIX relative path.

    If ODY_LEGACY_PREFIX is set in the environment, strip that prefix cleanly
    instead of hardcoding any machine-specific directory in source code.
    """
    if not raw_path:
        return ""
    norm = raw_path.replace("\\", "/").strip()
    legacy_prefix = os.environ.get("ODY_LEGACY_PREFIX", "").replace("\\", "/").strip()
    if legacy_prefix:
        prefix = legacy_prefix.rstrip("/") + "/"
        if norm.lower().startswith(prefix.lower()):
            norm = norm[len(prefix):]
    return norm.lstrip("/")


def resolve_under_data_root(rel_path: str, data_root: Path | None = None) -> Path:
    """Resolve a user-supplied relative path safely inside data_root.

    Raises ValueError on absolute paths, parent traversal, or symlink escape.
    """
    root = (data_root or get_data_root()).resolve()
    cleaned = rel_path.replace("\\", "/").lstrip()
    if not cleaned:
        raise ValueError("empty path")
    if cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
        raise ValueError("absolute path forbidden")
    candidate = (root / cleaned).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("path escapes data root")
    return candidate
