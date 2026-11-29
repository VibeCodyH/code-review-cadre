#!/usr/bin/env bash
# Python core + agentcall --inspect + AST seam tests.
set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
command -v python3 >/dev/null 2>&1 || { echo "cadre: python3 is required for python-core tests" >&2; exit 1; }

python3 -B -m unittest discover -s "$ROOT/tests/python" -t "$ROOT" -v
