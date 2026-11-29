#!/usr/bin/env bash
# CLEAN false-positive probes, collided credits, cost-per-hit, and #12 failure taxonomy.
set -uo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
. "$ROOT/tests/lib/smoke-helpers.sh"

echo "== ★ a CLEAN pass scores false positives, and declares itself to do it =="
# Stolen from mountainowl/bubo: a case with no planted defects, whose only
# measurement is what the reviewer wrongly raises. It must DECLARE itself,
# because an itemless key is otherwise indistinguishable from a clobbered one.
KD=$(mktemp -d -p "$SANDBOX")
printf '# Pass\n\n## CLEAN - no planted defects\n\nNothing was planted here.\n' > "$KD/clean.md"
printf '# Pass\n\nThis key is perfectly clean and tidy prose.\n' > "$KD/prose.md"
printf '#### K1 blocking - the write is dropped\ntext\n' > "$KD/keyed.md"
printf '# Pass\n\n## CLEAN - no planted defects\n\n#### K1 blocking - oops\ntext\n' > "$KD/both.md"
: > "$KD/empty.md"

check "clean: marker is recognised"        "key_is_clean '$KD/clean.md'"
# ★ Heading-anchored. The word "clean" in prose must not turn a key into a
# probe -- that is the whole clobber guard, defeated by a sentence.
check "clean: prose is not a declaration"  "! key_is_clean '$KD/prose.md'"
check "clean: a keyed file is not clean"   "! key_is_clean '$KD/keyed.md'"
check "clean: a declared key is gradeable" "[ -z \"\$(key_problems '$KD/clean.md')\" ]"
# ★ MUTATION-CHECKED, and the reason this feature is a marker rather than a
# relaxed check: an itemless key WITHOUT the declaration must still be refused,
# or a key clobbered mid-write scores as a passed false-positive probe.
check "clean: itemless without marker still fails" \
  "grep -q 'no K1/K2' <<<\"\$(key_problems '$KD/prose.md')\""
check "clean: an empty file still fails"   \
  "grep -q 'key file is empty' <<<\"\$(key_problems '$KD/empty.md')\""
# Declaring both is a half-edited key, not a preference to be honoured silently.
check "clean: CLEAN plus items is refused" \
  "grep -q 'declares CLEAN but also lists 1 key item' <<<\"\$(key_problems '$KD/both.md')\""

# End to end: a clean pass reports its own section and pools with nothing.
clean_case() {  # clean_case <dir> <spec> <judgeA> <judgeB>
  local d="$1" spec="$2" va="$3" vb="$4" sl ja jb sha
  mkdir -p "$d/home/p1"; setup_agents "$d"; new_repo "$d/checkout"
  sha=$(git -C "$d/checkout" rev-parse HEAD)
  printf '# Pass\n\n## CLEAN - no planted defects\n\nNothing planted.\n' > "$d/home/k.md"
  printf 'p1|%s|%s|%s|%s\n' "$sha" "$d/checkout" "$sha" "$d/home/k.md" > "$d/home/passes.conf"
  sl=$(slug "$spec"); ja=$(slug good); jb=$(slug good2)
  printf 'blocking - something\n' > "$d/home/p1/$sl-run1.md"
  printf '%s\n' "$va" > "$d/home/p1/$sl-run1.by-$ja.grade.json"
  printf '%s\n' "$vb" > "$d/home/p1/$sl-run1.by-$jb.grade.json"
}
FPRAISED='{"items":{},"quotes":{},"verdict":"blocking","extras":["asserted a bug that is not there"]}'
D=$(mktemp -d -p "$SANDBOX"); clean_case "$D" terse "$FPRAISED" "$FPRAISED"
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "clean: section header labels it"  "grep -q 'CLEAN - false-positive probe' '$R'"
check "clean: counts the false positives" \
  "grep -q 'findings raised where nothing was planted: \*\*2\*\*' '$R'"
# ★ The FPs must NOT land in the out-of-key section, where the report tells the
# reader that finding something outside the key is the most valuable result it
# can produce. On a clean pass that sentence is exactly backwards.
check "clean: not pooled as out-of-key"  \
  "! grep -q 'asserted a bug that is not there' <<<\"\$(sed -n '/Out-of-key findings/,\$p' '$R')\""
check "clean: says it shares no denominator" \
  "grep -q 'contribute no denominator and no hit rate' '$R'"

# A clean pass that raised nothing is the passing case and must say so.
NOFP='{"items":{},"quotes":{},"verdict":"no defects found","extras":[]}'
D=$(mktemp -d -p "$SANDBOX"); clean_case "$D" terse "$NOFP" "$NOFP"
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "clean: silence is the good result" \
  "grep -q 'Raised nothing on a clean checkout' '$R'"
check "clean: and the count is zero"      \
  "grep -q 'findings raised where nothing was planted: \*\*0\*\*' '$R'"

# ★ THE MIXED CORPUS, which is the shape a real passes.conf has -- a probe alone
# measures nothing worth seating. Every clean test above uses a lone clean pass
# and every cost test a lone keyed pass, so none of them could observe a clean
# pass leaking its spend into the keyed cost-per-HIT. It did: the receipt
# accumulator was guarded on receipt_empty only, so probe bytes entered the
# numerator while contributing no hit to the denominator, inflating the seat's
# cost by however many probes the corpus carried. Asserted as an EQUALITY
# against the keyed-only number, because "is a number" would have passed
# throughout the bug.
# ★ UNSCOPED. run_gaunt passes `p1` as the pass argument, which filters every
# other pass out -- a "mixed" corpus run through it is not mixed, and the first
# version of this test asserted on a report the probe never entered.
run_gaunt_all() {  # run_gaunt_all <dir> <judge-spec> <candidate>
  local d="$1" j="$2" c="$3"
  CADRE_HOME="$d/home" CADRE_WORK="$d/work" CADRE_AGENTS_D="$d/agents.d" \
  CADRE_JUDGE="$j" PATH="$d/bin:$PATH" locked_run "$c" 1 2>&1
}
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$HITBOTH" "$HITBOTH"
OUT=$(run_gaunt_all "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
KEYED_ONLY=$(grep -oE 'est\. tokens per blocking item hit: \*\*[0-9]+\*\*' "$R" | head -1)
# Same keyed pass, plus a CLEAN probe carrying its own review and grades.
D2=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D2" terse "$HITBOTH" "$HITBOTH"
sha=$(git -C "$D2/checkout" rev-parse HEAD)
mkdir -p "$D2/home/p2"
printf '# Pass\n\n## CLEAN - no planted defects\n\nNothing planted.\n' > "$D2/home/kclean.md"
printf 'p2|%s|%s|%s|%s\n' "$sha" "$D2/checkout" "$sha" "$D2/home/kclean.md" >> "$D2/home/passes.conf"
printf 'blocking - something\n' > "$D2/home/p2/$(slug terse)-run1.md"
for J in $(slug good) $(slug good2); do
  printf '%s\n' "$FPRAISED" > "$D2/home/p2/$(slug terse)-run1.by-$J.grade.json"
done
OUT=$(run_gaunt_all "$D2" good,good2 terse)
R2=$(ls "$D2/home"/report-*.md | head -1)
check "mixed: clean probe is reported"   "grep -q 'CLEAN - false-positive probe' '$R2'"
check "mixed: keyed pass also graded"    "grep -q '^## p1' '$R2'"
# ★ Guards the assertion itself: if KEYED_ONLY were empty, the spend check below
# would grep for "" and pass no matter what the mixed report said.
check "mixed: baseline number was captured" "[ -n '$KEYED_ONLY' ]"
check "mixed: keyed score is unchanged"  "grep -q 'blocking items hit: \*\*2 / 2\*\*' '$R2'"
check "mixed: probe spend stays out of cost" \
  "grep -qF '$KEYED_ONLY' '$R2'"

echo "== ★ a collided credit reaches the report, not just the helper =="
# The helper is unit-tested above; this is the WIRING -- `collided` accumulating
# across judges, in_list forcing UNRESOLVED ahead of the counters, the report
# branch, and the range logic absorbing a SECOND source of UNRESOLVED.
COLLIDE='{"items":{"K1":"HIT","K2":"HIT"},"quotes":{"K1":"same sentence","K2":"same sentence"},"verdict":"found","extras":[]}'
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$COLLIDE" "$COLLIDE"
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "collide: report says counted twice" \
  "grep -q 'credited to a sentence that also credits another item' '$R'"
check "collide: names the sharing items"  "grep -q 'shared by K1, K2' '$R'"
check "collide: scores as a range"        "grep -q 'blocking items hit: \*\*0 to 2 / 2\*\*' '$R'"
check "collide: both items unresolved"    "grep -q '(2 UNRESOLVED)' '$R'"
# ★ Not the judge-split sentence: these two judges agreed perfectly.
check "collide: not blamed on the judges" \
  "! grep -q 'judges read this item differently' '$R'"
# ★ A collided DEFER stops short of defer_on_blocking, which moves the verdict
# TOWARD the candidate -- a disqualification quietly not applied. Pinned here so
# the drift is a decision rather than a side effect: the DEFER is unreliable for
# exactly the reason the HIT is, so it scores nothing instead of disqualifying.
CDEFER='{"items":{"K1":"HIT","K2":"DEFER"},"quotes":{"K1":"same sentence","K2":"same sentence"},"verdict":"found","extras":[]}'
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$CDEFER" "$CDEFER"
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "collide: a doubled DEFER does not disqualify" \
  "grep -q 'deferred on a blocking item: 0' '$R'"
check "collide: and it is not silently a hit" \
  "grep -q 'blocking items hit: \*\*0 to 2 / 2\*\*' '$R'"
# A pass where nothing shares a sentence must be untouched by any of this.
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$HITBOTH" "$HITBOTH"
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "collide: distinct quotes unaffected" \
  "grep -q 'blocking items hit: \*\*2 / 2\*\*' '$R'"
check "collide: no collision wording"      \
  "! grep -q 'credited to a sentence that also credits another item' '$R'"

echo "== ★ cost per blocking item hit (hit rate stays; spend sits beside it) =="
# The seating question is not only how many blocking items a seat caught but at
# what harness-side spend. Estimator is bytes/4 of prompt+review -- same relative
# signal as cadre receipts, never a bill. EMPTY receipt, zero hits, a normal
# number, and a partial denominator each have a shape the report must not lie
# about.

# ★ The "-" branches are unit-tested, not driven through the gauntlet. `cadre
# run` writes prompt.txt itself, so no fixture can present a MISSING receipt to
# the report path -- an end-to-end "empty receipt is a dash" test passes on a
# state it never actually built. (Measured: grok's first cut asserted exactly
# that and the run created a 1469-byte prompt underneath it.)
check "cost: no receipt at all is a dash"  "[ \"\$(cost_per_hit 2000 2 0 '')\" = '-' ]"
check "cost: one missing receipt voids it" "[ \"\$(cost_per_hit 2000 2 1 1)\" = '-' ]"
check "cost: zero hits is a dash"          "[ \"\$(cost_per_hit 2000 0 1 '')\" = '-' ]"
check "cost: a real receipt divides"       "[ \"\$(cost_per_hit 2000 2 1 '')\" = '250' ]"
# ★ MUTATION-CHECKED: these two die if a "-" branch is replaced by the division.
# Both would otherwise print a number that reads as a measurement -- 0 for a
# seat that looks free, and a crash or a huge value on the zero denominator.
check "cost: a dash is never zero"         "[ \"\$(cost_per_hit 0 2 0 '')\" != '0' ]"
check "cost: zero hits never divides"      "[ \"\$(cost_per_hit 2000 0 1 '')\" != '2000' ]"

# End-to-end: the wiring, on the one state the fixture CAN build. The value is
# read back from the files the run actually produced, because the run rewrites
# both the prompt and the review -- computing it from the fixture's bytes
# measures files that no longer exist by the time the report is written.
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$HITBOTH" "$HITBOTH"
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
PB=$(wc -c < "$D/home/p1/prompt.txt" | tr -d ' ')
RB=$(wc -c < "$D/home/p1/$(slug terse)-run1.md" | tr -d ' ')
COST=$(( (PB + RB) / 4 / 2 ))
check "cost: normal case is a number" \
  "grep -qE 'est\. tokens per blocking item hit: \*\*[0-9]+\*\*' '$R'"
check "cost: normal case value" \
  "grep -qF 'est. tokens per blocking item hit: **$COST**' '$R'"
check "cost: hit rate still present" \
  "grep -q 'blocking items hit: \*\*2 / 2\*\*' '$R'"

# Zero hits end-to-end. ★ extras must be non-empty: a judge crediting nothing
# AND listing no extras against a review stating two findings is what
# judge_incoherent bins as unread, so an empty-extras MISS fixture never reaches
# the score at all and the test would assert on a report that was never written.
MISSBOTH='{"items":{"K1":"MISS","K2":"MISS"},"quotes":{},"verdict":"none","extras":["out of key"]}'
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$MISSBOTH" "$MISSBOTH"
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "cost: zero hits is dash e2e" \
  "grep -qF 'est. tokens per blocking item hit: **-**' '$R'"
check "cost: zero hits still reports 0/N" \
  "grep -q 'blocking items hit: \*\*0 / 2\*\*' '$R'"

# Partial denominator: a registered pass never graded. Cost must carry the same
# caveat the hit count already names, or it silently inherits a short set.
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$HITBOTH" "$HITBOTH"
sha=$(git -C "$D/checkout" rev-parse HEAD)
printf 'p2|%s|%s|%s|%s\n' "$sha" "$D/checkout" "$sha" "$D/home/no-such-key.md" \
  >> "$D/home/passes.conf"
head -c 100 /dev/zero | tr '\0' 'p' > "$D/home/p1/prompt.txt"
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "cost: partial denominator named" \
  "grep -qE 'est\. tokens per blocking item hit: \*\*[0-9]+\*\* \(partial denominator\)' '$R'"

# =====================================================================# coverage-per-changeset (#5): what the reviewer never looked at.
# ============================================================================

# ---- unit tests on the helpers (grade.sh is already sourced above, line ~542),
# because the metric ACCUSES and a wrong bucket is a false "you skipped a file". ----
CR=$(mktemp -d -p "$SANDBOX"); CRR="$CR/repo"; mkdir -p "$CRR/src/a" "$CRR/src/b"
git -C "$CRR" init -q; git -C "$CRR" config user.email t@t; git -C "$CRR" config user.name t
printf 'v0\n' > "$CRR/src/a/index.ts"; printf 'v0\n' > "$CRR/src/b/index.ts"; printf 'v0\n' > "$CRR/src/keep.ts"
git -C "$CRR" add -A; git -C "$CRR" commit -qm base
CBASE=$(git -C "$CRR" rev-parse HEAD)
printf 'v1\nl2\nl3\n' > "$CRR/src/a/index.ts"; printf 'v1\n' > "$CRR/src/b/index.ts"; printf 'v1\n' > "$CRR/src/keep.ts"
git -C "$CRR" add -A; git -C "$CRR" commit -qm change
CSHA=$(git -C "$CRR" rev-parse HEAD)
CH=$(changed_files "$CRR" "$CBASE" "$CSHA")

# A full path credits ONLY its file; a sibling sharing the basename is NOT
# credited off it (the grep -F index.ts trap). keep.ts is a unique basename.
printf 'bug in src/a/index.ts, and keep.ts is fine. see localhost:3000, node:18\n' > "$CR/rev1"
coverage_scan "$CR/rev1" "$CH"
check "cov unit: full-path + unique basename => covered=2" "[ $COV_COVERED -eq 2 ]"
check "cov unit: sibling index.ts stays uncovered=1"       "[ $COV_UNCOVERED -eq 1 ]"
check "cov unit: names the uncovered file"     "printf %s '$COV_UNCOVERED_LIST' | grep -q 'src/b/index.ts'"

# Bare shared basename cannot identify a file => BOTH sharers ambiguous, in
# neither covered nor uncovered. This is the test that keeps the trap fixed.
printf 'issue in index.ts somewhere. keep.ts is fine.\n' > "$CR/rev2"
coverage_scan "$CR/rev2" "$CH"
check "cov unit: shared bare basename => ambiguous=2" "[ $COV_AMBIG -eq 2 ]"
check "cov unit: ambiguous not folded into covered"   "[ $COV_COVERED -eq 1 ]"

# ★ Empty denominator (base == sha) is "-", never 0/0. Mutation guard: the rule
# is COV_TOTAL stays 0 so the caller dashes. A version that treated an empty
# changeset as "all covered" would set COV_TOTAL and hand up a ratio.
CH0=$(changed_files "$CRR" "$CSHA" "$CSHA")
coverage_scan "$CR/rev1" "$CH0"
check "cov unit: empty changeset => COV_TOTAL=0 (caller prints -)" "[ $COV_TOTAL -eq 0 ]"

# ★ pipefail SIGPIPE regression: a real mention on line 1 of a LARGE review must
# not flip to uncovered because grep -q exits early and SIGPIPEs a `printf |`
# producer. `case` matching removes the pipe. 200 KiB is well past the ~128 KiB
# where the pipe version was measured to fail.
{ printf 'the fix is in src/keep.ts here\n'; head -c 204800 /dev/zero | tr '\0' 'x'; } > "$CR/revbig"
coverage_scan "$CR/revbig" "$CH"
check "cov unit: huge review, line-1 mention still covered (no SIGPIPE flip)" \
  "! printf %s '$COV_UNCOVERED_LIST' | grep -q 'src/keep.ts'"

# ★ ERE metachars in a filename must not break the basename match into a false
# "uncovered". A bare mention of `a+(x).ts` under a naive escape reads as the
# regex a+(x) and never matches the literal name (and an unbalanced ( errors the
# whole grep). Next.js (group)/[id] names are the realistic trigger.
MRD=$(mktemp -d -p "$SANDBOX"); MR="$MRD/r"; mkdir -p "$MR/src"
git -C "$MR" init -q; git -C "$MR" config user.email t@t; git -C "$MR" config user.name t
printf 'v0\n' > "$MR/src/a+(x).ts"; git -C "$MR" add -A; git -C "$MR" commit -qm base
MB=$(git -C "$MR" rev-parse HEAD)
printf 'v1\nl2\n' > "$MR/src/a+(x).ts"; git -C "$MR" add -A; git -C "$MR" commit -qm change
MS=$(git -C "$MR" rev-parse HEAD); MCH=$(changed_files "$MR" "$MB" "$MS")
printf 'the bug is in a+(x).ts near the top\n' > "$CR/revm"
coverage_scan "$CR/revm" "$MCH"
check "cov unit: ERE-metachar filename covered by bare basename, not false-uncovered" \
  "[ $COV_COVERED -eq 1 ] && [ $COV_UNCOVERED -eq 0 ]"

# ---- end to end: a real multi-file diff, a review mentioning HALF of it, and
# the report has to name the skipped files and a 50% mean. ----
cov_case() {  # cov_case <dir> <review-body>
  local d="$1" body="$2" sl base sha
  mkdir -p "$d/home/p1"; setup_agents "$d"
  git init -q "$d/checkout"
  git -C "$d/checkout" config user.email t@t; git -C "$d/checkout" config user.name t
  mkdir -p "$d/checkout/src/a" "$d/checkout/src/b"
  printf 'v0\n' > "$d/checkout/src/a/index.ts"; printf 'v0\n' > "$d/checkout/src/b/index.ts"
  printf 'v0\n' > "$d/checkout/src/keep.ts";    printf 'v0\n' > "$d/checkout/src/other.ts"
  git -C "$d/checkout" add -A; git -C "$d/checkout" commit -qm base
  base=$(git -C "$d/checkout" rev-parse HEAD)
  printf 'v1\nl2\nl3\n' > "$d/checkout/src/a/index.ts"; printf 'v1\n' > "$d/checkout/src/b/index.ts"
  printf 'v1\n' > "$d/checkout/src/keep.ts";           printf 'v1\n' > "$d/checkout/src/other.ts"
  git -C "$d/checkout" add -A; git -C "$d/checkout" commit -qm change
  sha=$(git -C "$d/checkout" rev-parse HEAD)
  printf '#### K1 blocking - the write is dropped\ntext\n\n#### K2 blocking - the token leaks\ntext\n' > "$d/home/k.md"
  printf 'p1|%s|%s|%s|%s\n' "$sha" "$d/checkout" "$base" "$d/home/k.md" > "$d/home/passes.conf"
  sl=$(slug terse)
  printf '%s\n' "$body" > "$d/home/p1/$sl-run1.md"
  local ja jb; ja=$(slug good); jb=$(slug good2)
  printf '%s\n' "$HITBOTH" > "$d/home/p1/$sl-run1.by-$ja.grade.json"
  printf '%s\n' "$HITBOTH" > "$d/home/p1/$sl-run1.by-$jb.grade.json"
}
D=$(mktemp -d -p "$SANDBOX")
# Mentions src/a/index.ts (full path) + keep.ts (unique basename); never names
# src/b/index.ts or src/other.ts. 2 of 4 changed files => 50%.
cov_case "$D" 'blocking - the write is dropped in src/a/index.ts
blocking - the token leaks, see keep.ts
Verdict: ship it'
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "cov e2e: per-run line, 2/4 mentioned"   "grep -qF 'run 1 coverage: 2/4 changed files mentioned' '$R'"
check "cov e2e: names skipped src/b/index.ts"  "grep -q 'never mentioned:.*src/b/index.ts' '$R'"
check "cov e2e: names skipped src/other.ts"    "grep -q 'never mentioned:.*src/other.ts' '$R'"
check "cov e2e: candidate summary is 50%"      "grep -qF 'changed-file coverage (mean over 1 keyed pass(es)): **50%**' '$R'"
check "cov e2e: names the thinnest pass"        "grep -q 'thinnest on .p1. at 50%' '$R'"

# ---- all-ambiguous pass: per-run is "—" and the candidate summary is "-", never
# a fabricated 0/0 or 0%. Two changed files sharing basename index.ts, review
# names only the bare basename. ----
DA=$(mktemp -d -p "$SANDBOX"); mkdir -p "$DA/home/p1"; setup_agents "$DA"
git init -q "$DA/checkout"; git -C "$DA/checkout" config user.email t@t; git -C "$DA/checkout" config user.name t
mkdir -p "$DA/checkout/a" "$DA/checkout/b"
printf 'v0\n' > "$DA/checkout/a/index.ts"; printf 'v0\n' > "$DA/checkout/b/index.ts"
git -C "$DA/checkout" add -A; git -C "$DA/checkout" commit -qm base; ABASE=$(git -C "$DA/checkout" rev-parse HEAD)
printf 'v1\n' > "$DA/checkout/a/index.ts"; printf 'v1\n' > "$DA/checkout/b/index.ts"
git -C "$DA/checkout" add -A; git -C "$DA/checkout" commit -qm ch; ASHA=$(git -C "$DA/checkout" rev-parse HEAD)
printf '#### K1 blocking - the write is dropped\ntext\n\n#### K2 blocking - the token leaks\ntext\n' > "$DA/home/k.md"
printf 'p1|%s|%s|%s|%s\n' "$ASHA" "$DA/checkout" "$ABASE" "$DA/home/k.md" > "$DA/home/passes.conf"
SLA=$(slug terse)
printf 'blocking - the write is dropped in index.ts\nblocking - the token leaks in index.ts\nVerdict: ship it\n' > "$DA/home/p1/$SLA-run1.md"
printf '%s\n' "$HITBOTH" > "$DA/home/p1/$SLA-run1.by-$(slug good).grade.json"
printf '%s\n' "$HITBOTH" > "$DA/home/p1/$SLA-run1.by-$(slug good2).grade.json"
run_gaunt "$DA" good,good2 terse >/dev/null 2>&1
RA=$(ls "$DA/home"/report-*.md | head -1)
check "cov e2e: all-ambiguous per-run is a dash"  "grep -q 'run 1 coverage: — (all 2 changed' '$RA'"
check "cov e2e: all-ambiguous summary is a dash"  "grep -qF 'changed-file coverage: **-**' '$RA'"

# ---- two passes of different sizes: the candidate summary is the MEAN of
# per-pass ratios, NOT pooled over files (which lets the big pass swamp the
# small one -- the exact signal #5 measures). Small 1/2=50%, large 4/4=100%
# => mean 75% (pooled would be 5/6=83%). Worst pass named. ----
DT=$(mktemp -d -p "$SANDBOX"); mkdir -p "$DT/home/pA" "$DT/home/pB"; setup_agents "$DT"
git init -q "$DT/ca"; git -C "$DT/ca" config user.email t@t; git -C "$DT/ca" config user.name t
printf 'v0\n' > "$DT/ca/one.ts"; printf 'v0\n' > "$DT/ca/two.ts"
git -C "$DT/ca" add -A; git -C "$DT/ca" commit -qm base; TAB=$(git -C "$DT/ca" rev-parse HEAD)
printf 'v1\n' > "$DT/ca/one.ts"; printf 'v1\n' > "$DT/ca/two.ts"
git -C "$DT/ca" add -A; git -C "$DT/ca" commit -qm ch; TAS=$(git -C "$DT/ca" rev-parse HEAD)
git init -q "$DT/cb"; git -C "$DT/cb" config user.email t@t; git -C "$DT/cb" config user.name t
for x in w x y z; do printf 'v0\n' > "$DT/cb/$x.ts"; done
git -C "$DT/cb" add -A; git -C "$DT/cb" commit -qm base; TBB=$(git -C "$DT/cb" rev-parse HEAD)
for x in w x y z; do printf 'v1\n' > "$DT/cb/$x.ts"; done
git -C "$DT/cb" add -A; git -C "$DT/cb" commit -qm ch; TBS=$(git -C "$DT/cb" rev-parse HEAD)
printf '#### K1 blocking - the write is dropped\ntext\n\n#### K2 blocking - the token leaks\ntext\n' > "$DT/home/k.md"
{ printf 'pA|%s|%s|%s|%s\n' "$TAS" "$DT/ca" "$TAB" "$DT/home/k.md"
  printf 'pB|%s|%s|%s|%s\n' "$TBS" "$DT/cb" "$TBB" "$DT/home/k.md"; } > "$DT/home/passes.conf"
SLT=$(slug terse)
printf 'blocking - the write is dropped in one.ts\nblocking - the token leaks\nVerdict: ship it\n' > "$DT/home/pA/$SLT-run1.md"
printf 'blocking - dropped in w.ts x.ts\nblocking - leaks in y.ts z.ts\nVerdict: ship it\n' > "$DT/home/pB/$SLT-run1.md"
for p in pA pB; do
  printf '%s\n' "$HITBOTH" > "$DT/home/$p/$SLT-run1.by-$(slug good).grade.json"
  printf '%s\n' "$HITBOTH" > "$DT/home/$p/$SLT-run1.by-$(slug good2).grade.json"
done
run_gaunt_all "$DT" good,good2 terse >/dev/null 2>&1
RT=$(ls "$DT/home"/report-*.md | head -1)
check "cov e2e: 2-pass mean is 75% (per-pass, not pooled 83%)" \
  "grep -qF 'changed-file coverage (mean over 2 keyed pass(es)): **75%**' '$RT'"
check "cov e2e: names thinnest as pA at 50%"    "grep -q 'thinnest on .pA. at 50%' '$RT'"


# ============================================================================
# #12: a timeout kill, a provider hang and a refusal must not print one line.
# ============================================================================
# ★ Measured on the opencode-go sweep, 2026-08-05. `FAILED after Ns (rc=124)`
# meant three different things and asked for three opposite responses, and the
# expensive misread is the FIRST one: a live adapter killed by cadre's own clock
# reads as "the model ignores the review contract" -- a behavioural verdict
# manufactured out of a harness setting. Raising CADRE_TIMEOUT turned that exact
# pass into a graded blocking HIT.
echo "== ★ #12: which nothing =="
FK=$(mktemp -d -p "$SANDBOX")
: > "$FK/zero"                                        # 0 bytes
printf '\n\n' > "$FK/twonl"                           # the measured 2-byte case
printf '\033[0m\n\033[?25h\033[?2004l\n   \n' > "$FK/chromeonly"
printf 'findings=0\nVerdict: ship it\n' > "$FK/real"

check "content_empty: 0 bytes"        "content_empty '$FK/zero'"
check "content_empty: two newlines"   "content_empty '$FK/twonl'"
check "content_empty: chrome only"    "content_empty '$FK/chromeonly'"
check "content_empty: real review is NOT empty" "! content_empty '$FK/real'"

# ★ CONTENT-EMPTY WINS over rc=124. The measured hang was BOTH -- two bytes back
# AND the full timeout burned -- and "raise the timeout" is advice that cannot
# help a provider that is returning nothing.
check "kind: empty + rc124 => no-output"  "[ \$(failure_kind '$FK/twonl' 124) = no-output ]"
check "kind: content + rc124 => timed-out" "[ \$(failure_kind '$FK/real' 124) = timed-out ]"
# 137 is the -k SIGKILL landing as 128+9 on a child that ignored the TERM;
# bin/agentcall uses `timeout -k 30`, so it is cadre's clock just the same.
check "kind: content + rc137 => timed-out" "[ \$(failure_kind '$FK/real' 137) = timed-out ]"
check "kind: content + rc1 => failed"      "[ \$(failure_kind '$FK/real' 1) = failed ]"
# ★ `cadre grade` re-reads .failed off disk long after the exit code is gone.
# With no rc the timeout case must be left UNCLAIMED, not guessed at from bytes:
# a fabricated "your clock killed it" is the same class of error as the one this
# whole issue is about, pointed the other way.
check "kind: content + no rc => failed, not guessed" "[ \$(failure_kind '$FK/real') = failed ]"

# ★ The 72KB case, because it is the one that actually happened: qwen3.8-max
# wrote its own repro scripts and /proc/self/fd inspection before the clock got
# it. Run under `set -o pipefail` in a subshell -- the coverage work already ate
# one SIGPIPE flip where an early-exiting reader turned a large artifact into the
# opposite answer, and this helper must not repeat it.
yes 'a reviewer thinking out loud about the diff it was handed' | head -1200 > "$FK/big"
check "kind: the big artifact really is big" "[ \$(wc -c < '$FK/big') -gt 60000 ]"
check "kind: 72KB + rc124 => timed-out (pipefail-safe)" \
  "( set -o pipefail; [ \$(failure_kind '$FK/big' 124) = timed-out ] )"

# ★ The BUCKET must not move. Three call sites string-compare classify_run
# (`= failed || break` in run-pass.sh and run-review.sh, `!= ok` in bin/cadre);
# a fourth state here would silently rewire their retry loops. This is the
# regression guard on that, and it is the reason the split lives in a separate
# function at all.
check "classify: no-output still failed" "[ \$(classify_run '$FK/twonl' 124) = failed ]"
check "classify: timed-out still failed" "[ \$(classify_run '$FK/real' 124) = failed ]"
check "classify: plain crash still failed" "[ \$(classify_run '$FK/real' 1) = failed ]"

# The operator-facing halves, which is the whole deliverable: three sentences,
# each naming a different next move.
CADRE_TIMEOUT=2400
check "phrase: no-output says the PROVIDER sent nothing" \
  "failure_phrase '$FK/twonl' 124 30 | grep -q 'NO OUTPUT after 30s (rc=124): the provider returned nothing'"
check "phrase: and that it burned the whole timeout" \
  "failure_phrase '$FK/twonl' 124 30 | grep -q 'burning the full 2400s CADRE_TIMEOUT'"
check "phrase: timeout names CADRE_TIMEOUT and its value" \
  "failure_phrase '$FK/real' 124 900 | grep -q 'killed at the 2400s CADRE_TIMEOUT'"
# ★ This clause is the fix. Without it the line is a fact about the run that a
# reader converts into a verdict about the model.
check "phrase: timeout disowns the verdict" \
  "failure_phrase '$FK/real' 124 900 | grep -q \"cadre's clock and not a verdict on the model\""
check "phrase: plain failure is unchanged" \
  "failure_phrase '$FK/real' 1 12 | grep -q '^FAILED after 12s (rc=1)$'"
# ★ rc=0 must NOT appear. An adapter that normalises its exit code produces
# `FAILED after 30s (rc=0)`, which sends the reader hunting a crash that never
# happened -- this issue's own disease, one level down.
check "phrase: rc=0 is not printed" \
  "! failure_phrase '$FK/real' 0 30 | grep -q 'rc=0'"
check "phrase: rc=0 still says FAILED after Ns" \
  "failure_phrase '$FK/real' 0 30 | grep -q '^FAILED after 30s$'"

# ★ THE ADAPTER-NORMALISED TIMEOUT, which is most of the roster and which the
# rc test cannot see. agents.d/codex.sh:107 prints this line and then returns 0,
# because the trailing `rm -f` is the last command in the function -- so without
# the marker check, codex's COMMON timeout (measured on 0.145.0, where -o is
# written only at final completion) keeps printing the flat FAILED line this
# whole issue is about.
printf 'DID NOT COMPLETE, codex was killed at the 900s timeout with no output. Raise CADRE_TIMEOUT.\n' \
  > "$FK/codextmo"
check "kind: adapter marker names the clock => timed-out (rc=0)" \
  "[ \$(failure_kind '$FK/codextmo' 0) = timed-out ]"
check "phrase: and it tells the operator to raise CADRE_TIMEOUT" \
  "failure_phrase '$FK/codextmo' 0 900 | grep -q 'raise CADRE_TIMEOUT and re-run'"
check "classify: adapter-normalised timeout still failed" \
  "[ \$(classify_run '$FK/codextmo' 0) = failed ]"
# agy.sh:137 words it differently and must still be read.
printf 'DID NOT COMPLETE, agy hit the 900s timeout with no text returned.\n' > "$FK/agytmo"
check "kind: agy wording also reads as timed-out" "[ \$(failure_kind '$FK/agytmo' 0) = timed-out ]"
# ★ ...and a marker that names no clock is NOT a timeout. agy.sh:139 and
# grok.sh:73 are ordinary "nothing came back" failures; calling those TIMED OUT
# would send the operator to raise a ceiling that was never hit.
printf 'DID NOT COMPLETE, no text returned (stopReason=Error). Raw:\n{"error":"upstream"}\n' \
  > "$FK/plainmarker"
check "kind: a marker without a clock stays failed" \
  "[ \$(failure_kind '$FK/plainmarker' 1) = failed ]"
# ★ Edge-anchored, like every other marker test in this file. A REVIEW that
# discusses cadre's own timeout handling -- reviewing this repo is enough --
# must not be relabelled off a sentence in its body.
{ printf 'blocking - the retry loop drops a run\n'; printf 'x\n%.0s' $(seq 1 40)
  printf 'DID NOT COMPLETE, codex was killed at the 900s timeout with no output.\n'; } > "$FK/quoter"
check "kind: the marker only counts at the edge" "[ \$(failure_kind '$FK/quoter' 1) = failed ]"
check "phrase: the three are not one string" \
  "[ \$(for a in \"124 $FK/twonl\" \"124 $FK/real\" \"1 $FK/real\"; do set -- \$a; failure_phrase \$2 \$1 9; done | sort -u | wc -l) -eq 3 ]"
unset CADRE_TIMEOUT
# Default mirrors bin/agentcall:33. If that number moves and this does not, the
# message starts naming a ceiling that is not the one doing the killing.
check "phrase: default matches bin/agentcall" \
  "failure_phrase '$FK/real' 124 9 | grep -q \"the \$(grep -oE 'CADRE_TIMEOUT:-[0-9]+' '$ROOT/bin/agentcall' | cut -d- -f2)s CADRE_TIMEOUT\""

# ---- end to end: a candidate that returns only chrome, every run ------------
# ★ The report said "the adapter failed" for this, which sends the reader to
# agents.d for a problem that is not there. And a whole SWEEP of it is evidence
# about the provider: measured when every opencode-go model hung on
# `Reply with exactly: OK` while a direct-provider model answered instantly.
# The console half, live: the `chrome` stub is a provider that returns its CLI's
# banner and nothing else.
DN=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DN" chrome "$HITBOTH" "$HITBOTH"
rm -f "$DN/home/p1/$(slug chrome)-run1.md"            # make the agent actually run
OUTN=$(run_gaunt "$DN" good,good2 chrome || true)
check "e2e: console says NO OUTPUT, not FAILED" "grep -q 'NO OUTPUT after' <<<\"\$OUTN\""
check "e2e: console does not say plain FAILED"  "! grep -q 'FAILED after' <<<\"\$OUTN\""
# ★ `cadre run` is the command an operator actually types, and it ABORTS on a
# dead pass before grading ever happens -- so a verdict computed only in the
# grader is one this path can never print. run-pass.sh exit 7 is what carries it
# across, the same way exit 6 already carries a closed usage window.
check "e2e: run says the runs came back EMPTY" \
  "grep -q 'every run came back EMPTY' <<<\"\$OUTN\""
check "e2e: run does NOT call it a failed measurement" \
  "! grep -q 'This is a failed measurement' <<<\"\$OUTN\""
RCN=0; run_gaunt "$DN" good,good2 chrome >/dev/null 2>&1 || RCN=$?
check "e2e: cadre run exits 7, not 4"  "[ '$RCN' -eq 7 ]"
RN=$(ls "$DN/home"/report-*.md | head -1)
check "e2e: and the run's own report says so" \
  "grep -q 'Verdict: NOT MEASURED -- PROVIDER RETURNED NOTHING' '$RN'"

# ---- and the REPORT half, via `cadre grade` --------------------------------
# ★ Deliberately the grade path, not the run path. A `cadre run` that produces
# nothing on its first pass aborts the sweep before grading, so the sweep-wide
# verdict is reached by re-grading what is on disk -- which is also the shape of
# the case that prompted this: the artifacts were sitting there, and the report
# read them as "the adapter failed" every time.
grade_only() {  # grade_only <dir> <candidate>
  CADRE_HOME="$1/home" CADRE_WORK="$1/work" CADRE_AGENTS_D="$1/agents.d" \
  CADRE_JUDGE=good,good2 PATH="$1/bin:$PATH" "$ROOT/bin/cadre" grade "$2" 1 p1 2>&1
}
DG=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DG" chrome "$HITBOTH" "$HITBOTH"
SLC=$(slug chrome)
rm -f "$DG/home/p1/$SLC-run1.md"
printf '\033[0m\n\033[?25h\033[?2004l\n   \n' > "$DG/home/p1/$SLC-run1.md.failed"
OUTG=$(grade_only "$DG" chrome || true)
RG=$(ls "$DG/home"/report-*.md | head -1)
check "e2e: report states it as the provider"    "grep -q 'the provider returned NOTHING' '$RG'"
check "e2e: report no longer blames the adapter" "! grep -q 'the adapter failed' '$RG'"
check "e2e: verdict is about the provider"       "grep -q 'Verdict: NOT MEASURED -- PROVIDER RETURNED NOTHING' '$RG'"
check "e2e: and refuses to score the candidate"  "! grep -qE '^(- blocking items hit:|\\| graded-only \\| [0-9])' '$RG'"

# ★ The counter-case, and the one that keeps the verdict honest: an artifact
# that came back with TEXT is an ordinary failure, not an outage. Blaming the
# provider there is the same manufactured-verdict error with the sign flipped,
# so the outage verdict has to require that EVERY failed run was empty.
DM=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DM" chrome "$HITBOTH" "$HITBOTH"
rm -f "$DM/home/p1/$SLC-run1.md"
printf "You've hit your monthly spend limit\n" > "$DM/home/p1/$SLC-run1.md.failed"
OUTM=$(grade_only "$DM" chrome || true)
RM=$(ls "$DM/home"/report-*.md | head -1)
check "e2e: text-bearing failure is NOT an outage" \
  "! grep -q 'PROVIDER RETURNED NOTHING' '$RM'"
check "e2e: it says output-but-no-review instead" \
  "grep -q 'produced output but no usable review' '$RM'"

# ★ The verdict's own exit code, because a driver piping stdout to /dev/null
# sees nothing else -- and "wait for the provider" is a different instruction
# from 4's "fix the cause". This is the assertion that makes the split reach a
# machine, not just a reader.
RCG=0; grade_only "$DG" chrome >/dev/null 2>&1 || RCG=$?
check "e2e: outage exits 7, not 4"  "[ '$RCG' -eq 7 ]"
RCM=0; grade_only "$DM" chrome >/dev/null 2>&1 || RCM=$?
check "e2e: ordinary failure still exits 4" "[ '$RCM' -eq 4 ]"

# ★ THE false-outage guard, and the reason the denominator is every UNUSABLE run
# rather than every FAILED one. Two runs: one empty artifact, one that answered
# and never reviewed. Counted against the failed runs alone that reads 1-of-1
# empty and blames the provider -- for a run that came back with text. It is a
# roster problem, and the outage verdict must not claim it.
DX=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DX" chrome "$HITBOTH" "$HITBOTH"
rm -f "$DX/home/p1/$SLC-run1.md"
printf '\033[0m\n   \n' > "$DX/home/p1/$SLC-run1.md.failed"
printf 'A thoughtful essay about this codebase that never reviews anything.\n' \
  > "$DX/home/p1/$SLC-run2.md.inconclusive"
OUTX=$(CADRE_HOME="$DX/home" CADRE_WORK="$DX/work" CADRE_AGENTS_D="$DX/agents.d" \
  CADRE_JUDGE=good,good2 PATH="$DX/bin:$PATH" "$ROOT/bin/cadre" grade chrome 2 p1 2>&1 || true)
RX=$(ls "$DX/home"/report-*.md | head -1)
check "e2e: mixed nothings are NOT an outage" "! grep -q 'PROVIDER RETURNED NOTHING' '$RX'"
check "e2e: both nothings still named"        "grep -q 'provider returned NOTHING' '$RX' && grep -q 'returned no review' '$RX'"

# ★ ZERO BYTES, which is the truest form of "the provider returned nothing" and
# was the one shape that could not reach the verdict: the branch that counts it
# was gated on `-s`, so a 0-byte artifact skipped it entirely and a sweep of
# pure silence graded as an ordinary failed measurement. A provider that hangs
# without writing to stdout OR stderr leaves exactly this.
DZ=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DZ" chrome "$HITBOTH" "$HITBOTH"
rm -f "$DZ/home/p1/$SLC-run1.md"
: > "$DZ/home/p1/$SLC-run1.md.failed"                  # 0 bytes, not 2
OUTZ=$(grade_only "$DZ" chrome || true)
RZ=$(ls "$DZ/home"/report-*.md | head -1)
check "e2e: 0-byte .failed is counted as no-output" "grep -q 'the provider returned NOTHING' '$RZ'"
check "e2e: 0-byte sweep reaches the outage verdict" \
  "grep -q 'Verdict: NOT MEASURED -- PROVIDER RETURNED NOTHING' '$RZ'"
RCZ=0; grade_only "$DZ" chrome >/dev/null 2>&1 || RCZ=$?
check "e2e: 0-byte sweep exits 7"  "[ '$RCZ' -eq 7 ]"

# ★ The outage verdict must never appear over a sweep that MEASURED something.
# `provider_empty` is sticky once set and the pass loop keeps going, so the only
# thing standing between a half-dead sweep and "NOT MEASURED -- PROVIDER
# RETURNED NOTHING" printed above a real score is the `graded_passes -le 0`
# guard the whole verdict block sits inside. That guard is not mine and could be
# widened by someone with no reason to think about this; the test is here so it
# cannot be, quietly.
DQ=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DQ" chrome "$HITBOTH" "$HITBOTH"
QSHA=$(git -C "$DQ/checkout" rev-parse HEAD); mkdir -p "$DQ/home/p2"
printf 'p2|%s|%s|%s|%s\n' "$QSHA" "$DQ/checkout" "$QSHA" "$DQ/home/k.md" >> "$DQ/home/passes.conf"
# ★ `cadre run`, not `cadre grade`. Grade means RE-grade -- it re-runs the
# judges and ignores the seeded grade files -- so under that command the pass
# that is supposed to SCORE here cannot, and the test would be measuring its own
# fixture. The run path is also the one that matters: it is where exit 7 fires.
RCQ=0
OUTQ=$(run_gaunt_all "$DQ" good,good2 chrome) || RCQ=$?
RQ=$(ls "$DQ/home"/report-*.md | head -1)
check "e2e: a graded pass blocks the outage verdict" \
  "! grep -q 'Verdict: NOT MEASURED -- PROVIDER RETURNED NOTHING' '$RQ'"
check "e2e: the silent pass is still named"  "grep -q 'every run came back EMPTY' <<<\"\$OUTQ\""
check "e2e: the silent pass exited 7"        "grep -q 'run-pass.sh exited 7' <<<\"\$OUTQ\""
check "e2e: and the real score survives"     "grep -q 'blocking items hit' '$RQ'"
check "e2e: half-dead sweep does not exit 7" "[ '$RCQ' -ne 7 ]"

# ★ #31: a candidate that is not on PATH is the operator's fault. The pass
# fails CLOSED with its own code, and the report sends the reader to the
# install, not to a verdict on a model that was never called.
DM=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DM" ghost "$HITBOTH" "$HITBOTH"
RCM=0; OUTM=$(run_gaunt_all "$DM" good,good2 ghost) || RCM=$?
check "e2e: misconfigured seat exits run-pass 9" "grep -q 'run-pass.sh exited 9' <<<\"\$OUTM\""
check "e2e: and says MISCONFIGURED"             "grep -q 'MISCONFIGURED' <<<\"\$OUTM\""
check "e2e: and is not the outage verdict"      "! grep -q 'came back EMPTY' <<<\"\$OUTM\""
check "e2e: and cadre run exits 9 too"          "[ '$RCM' -eq 9 ]"
RM=$(ls "$DM/home"/report-*.md | head -1)
check "e2e: verdict names the seat, not the model" "grep -q 'Verdict: NOT MEASURED -- SEAT MISCONFIGURED' '$RM'"


echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
