"""Benchmark-side modules for Code Review Cadre.

Seam invariant: modules in `cadre.benchmark` must NEVER import from `cadre.engine`.
"""

__all__ = [
    "adjudicate",
    "anchors",
    "dataset",
    "doctor",
    "grade",
    "grade_report",
    "keys",
    "miner",
    "panel",
    "pass_runner",
    "passes",
    "table_manifest",
]
