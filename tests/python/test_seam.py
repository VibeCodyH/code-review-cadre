"""AST import-graph enforcement for Cadre's engine <-> benchmark seam."""

from __future__ import annotations

import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
PKG_ROOT = ROOT / "lib" / "cadre"


def _imported_modules(path: Path, package_parts: tuple[str, ...]) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                base = package_parts[: max(0, len(package_parts) - node.level + 1)]
                target = ".".join((*base, node.module)) if node.module else ".".join(base)
                imports.add(target)
                for alias in node.names:
                    imports.add(f"{target}.{alias.name}" if target else alias.name)
            elif node.module:
                imports.add(node.module)
                for alias in node.names:
                    imports.add(f"{node.module}.{alias.name}")
    return imports


def _is_in_namespace(mod: str, ns: str) -> bool:
    return mod == ns or mod.startswith(ns + ".")


class TestPythonSeam(unittest.TestCase):
    def _iter_layer_files(self, layer: str) -> list[tuple[Path, tuple[str, ...]]]:
        layer_dir = PKG_ROOT / layer
        if not layer_dir.is_dir():
            return []
        files: list[tuple[Path, tuple[str, ...]]] = []
        for py in sorted(layer_dir.rglob("*.py")):
            rel = py.relative_to(PKG_ROOT.parent)
            if py.name == "__init__.py":
                pkg_parts = rel.parent.parts
            else:
                pkg_parts = rel.parent.parts
            files.append((py, pkg_parts))
        return files

    def test_core_never_imports_engine_or_benchmark(self) -> None:
        files = self._iter_layer_files("core")
        self.assertGreater(len(files), 0, "expected modules under lib/cadre/core/")
        for py, pkg_parts in files:
            mods = _imported_modules(py, pkg_parts)
            for mod in mods:
                self.assertFalse(
                    _is_in_namespace(mod, "cadre.engine")
                    or _is_in_namespace(mod, "cadre.benchmark"),
                    f"{py.relative_to(ROOT)} violates seam by importing {mod}",
                )

    def test_engine_never_imports_benchmark(self) -> None:
        files = self._iter_layer_files("engine")
        self.assertGreater(len(files), 0, "expected modules under lib/cadre/engine/")
        for py, pkg_parts in files:
            mods = _imported_modules(py, pkg_parts)
            for mod in mods:
                self.assertFalse(
                    _is_in_namespace(mod, "cadre.benchmark"),
                    f"{py.relative_to(ROOT)} violates seam by importing {mod}",
                )

    def test_benchmark_never_imports_engine(self) -> None:
        files = self._iter_layer_files("benchmark")
        self.assertGreater(len(files), 0, "expected modules under lib/cadre/benchmark/")
        for py, pkg_parts in files:
            mods = _imported_modules(py, pkg_parts)
            for mod in mods:
                self.assertFalse(
                    _is_in_namespace(mod, "cadre.engine"),
                    f"{py.relative_to(ROOT)} violates seam by importing {mod}",
                )

    def test_ops_never_imports_engine_or_benchmark(self) -> None:
        ops_py = PKG_ROOT / "ops.py"
        self.assertTrue(ops_py.is_file())
        mods = _imported_modules(ops_py, ("cadre",))
        for mod in mods:
            self.assertFalse(
                _is_in_namespace(mod, "cadre.engine")
                or _is_in_namespace(mod, "cadre.benchmark"),
                f"lib/cadre/ops.py violates seam by importing {mod}",
            )

    def test_ledger_is_strictly_read_only(self) -> None:
        ledger_py = PKG_ROOT / "engine" / "ledger.py"
        self.assertTrue(ledger_py.is_file())
        src = ledger_py.read_text(encoding="utf-8")
        for forbidden in ("write_text", "write_bytes", "write_atomic", "open("):
            self.assertNotIn(forbidden, src, f"ledger.py must remain read-only (found {forbidden})")

    def test_settle_never_writes_ledger_or_touches_claims(self) -> None:
        settle_py = PKG_ROOT / "engine" / "settle.py"
        self.assertTrue(settle_py.is_file())
        tree = ast.parse(settle_py.read_text(encoding="utf-8"), filename=str(settle_py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                self.assertNotIn("claim", node.id.lower(), "settle.py must never touch claims")
            elif isinstance(node, ast.Attribute):
                self.assertNotIn("claim", node.attr.lower(), "settle.py must never touch claims")
                if node.attr in ("write_text", "write_bytes"):
                    # Only allowed on the temporary prompt file (`pf_path`), never on `lp` (ledger).
                    self.assertIsInstance(node.value, ast.Name)
                    self.assertNotEqual(node.value.id, "lp", "settle.py must never write the ledger")

    def test_claims_layer_is_verbatim_and_uses_shared_severity_extractor(self) -> None:
        claims_py = PKG_ROOT / "engine" / "claims.py"
        self.assertTrue(claims_py.is_file())
        src = claims_py.read_text(encoding="utf-8")
        self.assertNotIn("should[ -]fix", src, "claims.py must reuse core.classify.extract_severity_lines")
        tree = ast.parse(src, filename=str(claims_py))
        fns = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.assertIn("engine_claims", fns)
        self.assertIn("engine_findings", fns)

        claim_keys: set[str] = set()
        for node in ast.walk(fns["engine_claims"]):
            if isinstance(node, ast.Dict):
                for k in node.keys:
                    if isinstance(k, ast.Constant) and isinstance(k.value, str):
                        claim_keys.add(k.value)
        for forbidden in ("status", "ledger_id", "verdict"):
            self.assertNotIn(forbidden, claim_keys, f"engine_claims must never write '{forbidden}'")

        finding_keys: set[str] = set()
        for node in ast.walk(fns["engine_findings"]):
            if isinstance(node, ast.Dict):
                for k in node.keys:
                    if isinstance(k, ast.Constant) and isinstance(k.value, str):
                        finding_keys.add(k.value)
        self.assertIn("status", finding_keys)
        self.assertIn("ledger_id", finding_keys)


if __name__ == "__main__":
    unittest.main()
