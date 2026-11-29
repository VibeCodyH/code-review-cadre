#!/usr/bin/env bash
# Offline evidence export checks.
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
python3 -m unittest "$ROOT/tests/export-evidence.py"
