"""Portable NDJSON/JSONL archive adapter for cold backups and cross-database replay."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from pathlib import Path

from ody_core.models import IngestEnvelope


class JsonlArchiveAdapter:
    name = "jsonl"

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()

    def write_envelopes(self, envelopes: Iterable[IngestEnvelope], *, append: bool = False) -> int:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        count = 0
        with self.path.open(mode, encoding="utf-8") as handle:
            for env in envelopes:
                handle.write(json.dumps(env.model_dump(), ensure_ascii=False) + "\n")
                count += 1
        return count

    def read_envelopes(self) -> Iterator[IngestEnvelope]:
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped:
                    continue
                yield IngestEnvelope.model_validate(json.loads(stripped))
