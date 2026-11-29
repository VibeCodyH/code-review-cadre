#!/usr/bin/env bash
# Holds the engine/benchmark seam (#25). Static and fast: no models, no reviews.
#
#   tests/engine-seam.sh
#
# Verifies both halves of the seam:
# 1. Python AST & static invariants (`tests/python/test_seam.py`):
#    - `lib/cadre/core/` imports neither `engine` nor `benchmark`
#    - `lib/cadre/ops.py` imports neither `engine` nor `benchmark`
#    - `lib/cadre/benchmark/` never imports `lib/cadre/engine/`
#    - `lib/cadre/engine/` never imports `lib/cadre/benchmark/`
#    - `ledger.py` is strictly read-only
#    - `settle.py` never writes the ledger and never touches `claims`
#    - `claims.py` writes no `status`, `ledger_id`, or `verdict` onto `claims[]`,
#      keeps `status` and `ledger_id` on `findings[]`, and reuses `core.classify`
# 2. A foreign `findings.json` fixture is readable with plain `jq` and zero cadre code.
set -uo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
PASS=0; FAIL=0
ok()   { PASS=$((PASS + 1)); echo "  ok   $*"; }
bad()  { FAIL=$((FAIL + 1)); echo "  FAIL $*"; }
check(){ if eval "$2"; then ok "$1"; else bad "$1"; fi; }

echo "== Python AST engine <-> benchmark seam =="
check "AST seam, read-only ledger/settle, and verbatim claims[]" \
  "PYTHONPATH='$ROOT/lib:$ROOT' python3 -B -m unittest tests.python.test_seam >/dev/null 2>&1"

echo "== a FOREIGN findings.json is readable with no cadre code at all =="
FX="$ROOT/tests/fixtures/foreign-findings.json"
check "the fixture is valid json"    "jq -e . '$FX' >/dev/null"
check "it declares the schema"       "[ \"\$(jq -r .schema '$FX')\" = 'cadre/findings@1' ]"
check "it is content-addressed"      "jq -e '.target.base_tree and .target.reviewed_tree' '$FX' >/dev/null"
check "every claim names a reviewer" \
  "[ \$(jq '[.claims[] | select(.reviewer == null)] | length' '$FX') -eq 0 ]"
check "every claim carries its own words" \
  "[ \$(jq '[.claims[] | select(.source_text == null or .source_text == \"\")] | length' '$FX') -eq 0 ]"
check "a foreign severity is not rewritten" \
  "[ \"\$(jq -r '.claims[0].severity_stated' '$FX')\" = 'major' ]"
check "an unknown key does not invalidate it" "jq -e '._note' '$FX' >/dev/null"

echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
