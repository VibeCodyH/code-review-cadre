#!/usr/bin/env bash
# Node unit tests for the Pi SDK adapter and review-v1 evaluation harness.
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
NODE_BIN="${CADRE_NODE:-$(command -v node || true)}"
[ -n "$NODE_BIN" ] || { echo "node is required to run the Pi SDK and eval tests" >&2; exit 1; }
"$NODE_BIN" --test \
  "$ROOT/integrations/pi-review/review.test.mjs" \
  "$ROOT/evals/review-v1/corpus.test.mjs" \
  "$ROOT/evals/review-v1/compare.test.mjs"
