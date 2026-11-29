#!/usr/bin/env bash
# Regression tests for Phase 0 bug fixes (review checkout gitignore NULs,
# skipped-vs-absent findings.json/synthesis, panel UNRESOLVED + spread wording,
# prompt '&' rendering, synthesize/settle isolation, ollama/dsh adapters, and
# dead --rescore hint).
set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

PASS=0; FAIL=0
ok()    { PASS=$((PASS + 1)); echo "  ok   $*"; }
bad()   { FAIL=$((FAIL + 1)); echo "  FAIL $*"; }
check() { if "$@"; then ok "$*"; else bad "$*"; fi; }

# ---- 1. --full plain dir with >=2 gitignored files (NUL stripping bug) -------
mkdir -p "$T/plain" "$T/bin" "$T/adapters" "$T/home" "$T/work"
printf '*.log\nsecret.local\n' > "$T/plain/.gitignore"
printf 'ok\n' > "$T/plain/app.js"
printf 'l1\n' > "$T/plain/a.log"
printf 'l2\n' > "$T/plain/b.log"
printf 'tok\n' > "$T/plain/secret.local"

printf '#!/bin/sh\nexit 0\n' > "$T/bin/lister"; chmod +x "$T/bin/lister"
cat > "$T/adapters/lister.sh" <<'EOF'
run_lister() {
  echo "FILES:"
  (cd "$dir" && find . -maxdepth 3 -not -path './.git*' -type f | sort)
  echo "Verdict: ship it"
}
EOF

OUT=$(PATH="$T/bin:$PATH" CADRE_HOME="$T/home" CADRE_WORK="$T/work" CADRE_AGENTS_D="$T/adapters" \
  "$ROOT/bin/cadre" review --full --roster lister --synth none --label plain-ign "$T/plain" 2>&1)
REV="$T/home/reviews/plain-ign"
grep -q '3 file(s) excluded by .gitignore' <<< "$OUT" || { echo "FAIL: expected 3 excluded: $OUT"; exit 1; }
! grep -qE 'a\.log|b\.log|secret\.local' "$REV"/lister-*.md || { echo "FAIL: ignored file leaked into checkout"; exit 1; }
grep -q 'app.js' "$REV"/lister-*.md || { echo "FAIL: app.js missing from checkout"; exit 1; }
ok "plain --full excludes multiple gitignored files cleanly"

# ---- 2. findings.json & synthesis keep dead-skipped seats as skipped ---------
mkdir -p "$T/repo"
git -C "$T/repo" init -q -b main
git -C "$T/repo" config user.name T
git -C "$T/repo" config user.email t@example.invalid
echo v1 > "$T/repo/f.txt"; git -C "$T/repo" add .; git -C "$T/repo" commit -qm init
echo v2 > "$T/repo/f.txt"; git -C "$T/repo" add .; git -C "$T/repo" commit -qm change

for n in ok1 ok2 dead1 echoer; do
  printf '#!/bin/sh\nexit 0\n' > "$T/bin/$n"; chmod +x "$T/bin/$n"
done
cat > "$T/adapters/ok1.sh" <<'EOF'
run_ok1() { echo "1. **blocking** - f.txt:1 bug one"; echo "Verdict: blocking"; }
EOF
cat > "$T/adapters/ok2.sh" <<'EOF'
run_ok2() { echo "1. **should-fix** - f.txt:1 bug two"; echo "Verdict: should-fix"; }
EOF
cat > "$T/adapters/dead1.sh" <<'EOF'
alive_dead1() { echo "dead: 404 model not found"; }
run_dead1() { echo "should never run"; }
EOF
cat > "$T/adapters/echoer.sh" <<'EOF'
run_echoer() {
  printf 'CWD=%s\n' "$dir"
  printf 'CADRE_WORK=%s\n' "${CADRE_WORK:-UNSET}"
  printf 'CADRE_CUSTOM_SECRET=%s\n' "${CADRE_CUSTOM_SECRET:-UNSET}"
  printf '%s\n' "$prompt"
}
EOF

PATH="$T/bin:$PATH" CADRE_HOME="$T/home" CADRE_WORK="$T/work" CADRE_AGENTS_D="$T/adapters" \
  CADRE_CUSTOM_SECRET="should-be-scrubbed" \
  "$ROOT/bin/cadre" review --base main~1 --roster ok1,ok2,dead1 --synth echoer --label skip-sync "$T/repo" >/dev/null 2>&1
R2="$T/home/reviews/skip-sync"
[ "$(jq -r '.panel[] | select(.reviewer=="dead1") | .state' "$R2/findings.json")" = skipped ]
[ "$(jq -r '.panel[] | select(.reviewer=="dead1") | .skipped_gate' "$R2/findings.json")" = dead ]
! grep -q 'NO USABLE REVIEW:.*dead1' "$R2/synthesis.md"
ok "dead-skipped seat is skipped in findings.json and omitted from NO USABLE REVIEW"

# ---- 3. synthesize & settle use isolated empty cwd + dynamic scrubbed_env ----
! grep -q '^CWD=/tmp$' "$R2/synthesis.md"
grep -q '^CADRE_WORK=UNSET$' "$R2/synthesis.md"
grep -q '^CADRE_CUSTOM_SECRET=UNSET$' "$R2/synthesis.md"
ok "cmd_synthesize uses empty temp cwd and scrubs CADRE_WORK + dynamic CADRE_*"

printf 'L1 | wontfix | already accepted\n' > "$T/home/ledger"
printf '#!/bin/sh\nexit 0\n' > "$T/bin/settlej"; chmod +x "$T/bin/settlej"
cat > "$T/adapters/settlej.sh" <<EOF
run_settlej() {
  printf '%s|%s|%s\n' "\$dir" "\${CADRE_WORK:-UNSET}" "\${CADRE_CUSTOM_SECRET:-UNSET}" > "$T/settle.env"
  echo '{"findings":[]}'
}
EOF
PATH="$T/bin:$PATH" CADRE_HOME="$T/home" CADRE_WORK="$T/work" CADRE_AGENTS_D="$T/adapters" \
  CADRE_CUSTOM_SECRET="should-be-scrubbed" \
  "$ROOT/bin/cadre" settle "$R2/report.md" --judge settlej >/dev/null 2>&1
[ "$(cut -d'|' -f1 "$T/settle.env")" != "/tmp" ]
[ "$(cut -d'|' -f2 "$T/settle.env")" = "UNSET" ]
[ "$(cut -d'|' -f3 "$T/settle.env")" = "UNSET" ]
ok "cmd_settle uses empty temp cwd and scrubs CADRE_WORK + dynamic CADRE_*"

# ---- 4. cmd_panel keeps UNRESOLVED items and distinguishes unavailable spread
mkdir -p "$T/pstate" "$T/pwork"
cat > "$T/pstate/report-candA-by-j1j2.md" <<'EOF'
# Gauntlet: `candA`

## pass1

- run 1: K1=HIT K2=UNRESOLVED, verdict "blocking"
- run 2: K1=UNRESOLVED K2=UNRESOLVED, verdict "blocking"

## Verdict: UNRESOLVED, not slottable

- blocking items hit: **1 to 4 / 4** (3 UNRESOLVED)
- est. tokens per blocking item hit: **1000**
- run-to-run spread (blocking hit rate): **unavailable**, 3 UNRESOLVED item(s) leave each sweep a lower bound (run 1: 1/2 (+1 unresolved), run 2: 0/2 (+2 unresolved)); tighten the key and re-grade
- rounds per pass behind the blocking hit rate: **2** (the fewest scored runs any pass had)
EOF
POUT=$(CADRE_HOME="$T/pstate" CADRE_WORK="$T/pwork" "$ROOT/bin/cadre" panel 2>&1)
grep -q 'K2' <<< "$POUT"
grep -q 'UNRES' <<< "$POUT"
grep -q 'HIT\*' <<< "$POUT"
grep -q 'NOTHING in this lineup catches: pass1/K2' <<< "$POUT"
! grep -q 'Every key item is caught' <<< "$POUT"
grep -q 'Noise floor: NOT MEASURED\. Spread was unavailable' <<< "$POUT"
! grep -q 'No report ran a pass more than once' <<< "$POUT"
ok "cmd_panel renders UNRESOLVED, marks flips, flags gaps, and avoids 1-run noise lie"

# ---- 5. render_review_prompt preserves '&' and backslashes literally ---------
PROUT=$(CADRE_HOME="$T/home" CADRE_WORK="$T/work" \
  CADRE_STACK='Next.js & Postgres \ path' CADRE_TEST_CMD='npm run build && npm test' \
  bash -c '. "$1/tests/lib/py-helpers.sh"; render_review_prompt "$1/lib/prompts/review-live.md" HEAD~1 "$2"' _ "$ROOT" "$T/repo")
grep -qF 'Next.js & Postgres \ path' <<< "$PROUT"
grep -qF 'npm run build && npm test' <<< "$PROUT"
! grep -qF '{{STACK_LINE}}' <<< "$PROUT"
! grep -qF '{{TEST_PARAGRAPH}}' <<< "$PROUT"
ok "render_review_prompt handles '&' and backslashes without placeholder corruption"

# ---- 6. ollama NUM_PREDICT & dsh nomodel/argv guards -------------------------
OLBIN=$(env -i HOME="$T/home" PATH=/usr/bin:/bin CADRE_OLLAMA_NUM_PREDICT=4096 \
  bash -c '. "$1/agents.d/ollama.sh"; bin_ollama' _ "$ROOT")
[ "$OLBIN" = "cadre-ollama-no-host-configured" ]
ok "ollama NUM_PREDICT alone does not mark ollama installed"

set +e
DSH_OUT=$(env -i HOME="$T/home" PATH=/usr/bin:/bin "$ROOT/bin/agentcall" dsh -M fake-model "hi" 2>&1)
DSH_RC=$?
set -e
[ "$DSH_RC" -eq 2 ]
grep -q 'dsh takes no model' <<< "$DSH_OUT"
ok "dsh refuses agent:model specs via nomodel_dsh"

printf '#!/bin/sh\necho SHOULD_NOT_EXEC\n' > "$T/bin/dsh"; chmod +x "$T/bin/dsh"
BIG_OUT=$(python3 -c 'print("x" * 100500)' | env -i HOME="$T/home" PATH="$T/bin:/usr/bin:/bin" \
  "$ROOT/bin/agentcall" dsh -d "$T" 2>&1)
grep -q 'DID NOT RUN' <<< "$BIG_OUT"
! grep -q 'SHOULD_NOT_EXEC' <<< "$BIG_OUT"
ok "dsh refuses >100KB prompts before exec via argv_prompt_ok"

# ---- 7. benchmark grader no longer emits dead --rescore hint -----------------
! grep -rn 'cadre grade --rescore' "$ROOT/lib/cadre/benchmark/"
ok "lib/cadre/benchmark/ does not recommend nonexistent --rescore flag"

echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
