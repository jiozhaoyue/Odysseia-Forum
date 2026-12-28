"""AST-based static architecture boundary gates."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"

FORBIDDEN_IN_CORE = {
    "sqlite3",
    "sqlalchemy",
    "asyncpg",
    "psycopg",
    "httpx",
    "aiohttp",
    "urllib3",
    "requests",
    "discord",
    "fastapi",
    "uvicorn",
    "redis",
    "rjieba",
    "PIL",
    "boto3",
    "ody_adapters",
    "ody_runtime",
}


def _imported_roots(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def _imported_full(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    return mods


class ArchitectureBoundaryTests(unittest.TestCase):
    def test_ody_core_has_zero_driver_or_framework_imports(self) -> None:
        core_dir = SRC_ROOT / "ody_core"
        violations: list[str] = []
        for py_file in sorted(core_dir.rglob("*.py")):
            bad = sorted(_imported_roots(py_file) & FORBIDDEN_IN_CORE)
            if bad:
                violations.append(f"{py_file.relative_to(REPO_ROOT)}: {bad}")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_adapters_do_not_cross_import_other_port_categories(self) -> None:
        adapters_dir = SRC_ROOT / "ody_adapters"
        violations: list[str] = []
        for py_file in sorted(adapters_dir.rglob("*.py")):
            rel = py_file.relative_to(adapters_dir)
            if len(rel.parts) < 2:
                continue
            own_port = rel.parts[0]
            for mod in sorted(_imported_full(py_file)):
                if mod.startswith("ody_adapters."):
                    parts = mod.split(".")
                    if len(parts) >= 2 and parts[1] != own_port:
                        violations.append(f"{py_file.relative_to(REPO_ROOT)} imports {mod}")
                if mod.startswith("ody_runtime"):
                    violations.append(f"{py_file.relative_to(REPO_ROOT)} imports {mod}")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_api_layer_never_imports_discord_source(self) -> None:
        api_dir = SRC_ROOT / "ody_runtime" / "api"
        violations: list[str] = []
        for py_file in sorted(api_dir.rglob("*.py")):
            for mod in sorted(_imported_full(py_file)):
                if mod.startswith("ody_adapters.source") or mod.split(".")[0] == "discord":
                    violations.append(f"{py_file.relative_to(REPO_ROOT)} imports {mod}")
        self.assertEqual(violations, [], "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
