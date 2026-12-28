"""External data root resolution and traversal-safe path helpers."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_DATA_ROOT = Path.home() / ".local" / "share" / "odysseia-data"


def get_data_root(override: str | Path | None = None) -> Path:
    if override:
        return Path(override).expanduser().resolve()
    env_val = os.environ.get("ODY_DATA_ROOT", "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()
    return DEFAULT_DATA_ROOT.resolve()


def get_db_path(data_root: Path | None = None, override: str | Path | None = None) -> Path:
    if override:
        return Path(override).expanduser().resolve()
    env_db = os.environ.get("ODY_DB_PATH", "").strip()
    if env_db:
        return Path(env_db).expanduser().resolve()
    root = get_data_root(data_root)
    return root / "db" / "odysseia.db"


def normalize_relative_path(raw_path: str) -> str:
    if not raw_path:
        return ""
    norm = raw_path.replace("\\", "/").strip()
    legacy_prefix = os.environ.get("ODY_LEGACY_PREFIX", "").replace("\\", "/").strip()
    if legacy_prefix:
        prefix = legacy_prefix.rstrip("/") + "/"
        if norm.lower().startswith(prefix.lower()):
            norm = norm[len(prefix) :]
    return norm.lstrip("/")


def resolve_under_data_root(rel_path: str, data_root: Path | None = None) -> Path:
    """Resolve relative path strictly inside data_root, blocking traversal & symlink escapes."""
    root = get_data_root(data_root)
    cleaned = rel_path.replace("\\", "/").lstrip()
    if not cleaned:
        raise ValueError("empty path")
    if cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
        raise ValueError("absolute path forbidden")
    candidate = (root / cleaned).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("path escapes data root")
    return candidate
