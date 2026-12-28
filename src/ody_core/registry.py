"""Plugin registry supporting built-in and external entry_points adapters."""

from __future__ import annotations

from collections.abc import Callable
from importlib.metadata import entry_points
from typing import Any

Factory = Callable[..., Any]


class AdapterRegistry:
    def __init__(self) -> None:
        self._buckets: dict[str, dict[str, Factory]] = {}
        self._ep_loaded = False

    def register(self, port: str, name: str, factory: Factory) -> None:
        self._buckets.setdefault(port, {})[name] = factory

    def _load_entry_points(self) -> None:
        if self._ep_loaded:
            return
        self._ep_loaded = True
        for ep in entry_points(group="odysseia.adapters"):
            # Expected format: "<port>:<name>"
            if ":" not in ep.name:
                continue
            port, adapter_name = ep.name.split(":", 1)
            self._buckets.setdefault(port, {}).setdefault(adapter_name, ep.load())

    def resolve(self, port: str, name: str) -> Factory:
        self._load_entry_points()
        bucket = self._buckets.get(port) or {}
        if name not in bucket:
            available = ", ".join(sorted(bucket)) or "<none>"
            raise KeyError(
                f"Unknown adapter '{name}' for port '{port}'. Available: {available}"
            )
        return bucket[name]

    def list_adapters(self, port: str | None = None) -> dict[str, list[str]]:
        self._load_entry_points()
        if port is not None:
            return {port: sorted((self._buckets.get(port) or {}).keys())}
        return {p: sorted(items.keys()) for p, items in sorted(self._buckets.items())}


default_registry = AdapterRegistry()
