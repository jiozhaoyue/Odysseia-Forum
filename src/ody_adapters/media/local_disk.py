"""Local disk sharded MediaCacheAdapter safely confined to ODY_DATA_ROOT."""

from __future__ import annotations

import hashlib
from pathlib import Path

from ody_core.paths import resolve_under_data_root


class LocalDiskMediaCacheAdapter:
    name = "local_disk"

    def __init__(self, data_root: str | Path, subdir: str = "cache/covers") -> None:
        self.data_root = Path(data_root).expanduser().resolve()
        self.subdir = subdir.strip("/")

    def _key_to_path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        suffix = Path(key).suffix.lower()
        if suffix not in (".webp", ".png", ".jpg", ".jpeg", ".gif"):
            suffix = ".webp"
        rel = f"{self.subdir}/{digest[:2]}/{digest[2:4]}/{digest}{suffix}"
        return resolve_under_data_root(rel, self.data_root)

    def put_bytes(self, key: str, data: bytes, content_type: str = "image/webp") -> str:
        target = self._key_to_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
        return str(target.relative_to(self.data_root)).replace("\\", "/")

    def get_bytes(self, key: str) -> bytes | None:
        target = self._key_to_path(key)
        if not target.is_file():
            return None
        return target.read_bytes()

    def exists(self, key: str) -> bool:
        return self._key_to_path(key).is_file()
