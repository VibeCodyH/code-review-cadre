#!/usr/bin/env bash
# --full target mode, dual-grader gate, admission control (#32), synth order/floor (#29), and findings.json.
set -uo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
. "$ROOT/tests/lib/smoke-helpers.sh"

echo "== ★ --full reviews content as it stands, not as a diff =="
# Asked for directly: "it should be scoped for any review I want", not diffs only.
D=$(case_dir target_full); S="$D/src"
OUT=$(run_cadre "$D" review --full --roster good "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
G=$(ls "$R"/good-*.md 2>/dev/null | head -1)
check "full: a review was produced"    "[ -n \"$G\" ] && [ -s \"$G\" ]"
check "full: the whole tree is there"  "grep -q 'app.js' '$G'"
check "full: the diff shows all of it" "sed -n '/--diff--/,\$p' '$G' | grep -q 'app.js'"
check "full: label is not review--1"   "! grep -q '^review--' <<<\"\$(ls '$D/state/reviews')\""
check "full: manifest names the mode"  "grep -q '^mode:      target' '$R/manifest.txt'"
check "full: no empty base field"      "! grep -qE '^(base|snapshot): *\$' '$R/manifest.txt'"
check "full: banner says as they stand" "grep -q 'as they stand' <<<\"\$OUT\""
check "full: report header too"        "grep -q 'as it stands' '$R/report.md'"
# ★ Provenance. The work dir is a mktemp that is deleted at exit, so without this
# nothing on disk says which files a reviewer actually read.
check "full: the file list is saved"   "[ -s '$R/files.txt' ] && grep -q 'app.js' '$R/files.txt'"
check "full: manifest points at it"    "grep -q 'files: *.*files.txt' '$R/manifest.txt'"
# The brief has to be the target one: a reviewer handed a whole tree under the
# diff brief treats every file as new work and scales its findings to the volume.
check "full: target brief used"        "grep -q 'as it stands' '$R/prompt.txt'"
check "full: no diff framing left"     "! grep -q 'against {{BASE}}' '$R/prompt.txt' && ! grep -q 'git diff' '$R/prompt.txt'"
check "full: no unrendered placeholder" "! grep -q '{{' '$R/prompt.txt'"
check "full: --base is refused"        "grep -q 'opposites' <<<\"\$(run_cadre '$D' review --full --base main '$S')\""
check "full: a missing target is named" "grep -q 'nothing to review' <<<\"\$(run_cadre '$D' review --full '$D/nope')\""
# The diff path must be untouched by all of this.
git -C "$S" checkout -qb feature; echo more >> "$S/app.js"; git -C "$S" commit -qam feat
OUT=$(run_cadre "$D" review --roster good --base main --label difftoo "$S")
check "diff: manifest still says diff" "grep -q '^mode:      diff' '$D/state/reviews/difftoo/manifest.txt'"
check "diff: base still recorded"      "grep -qE '^base: *[0-9a-f]{7}' '$D/state/reviews/difftoo/manifest.txt'"
check "diff: no stray files.txt"       "[ ! -e '$D/state/reviews/difftoo/files.txt' ]"

echo "== ★ --full on a subdirectory of a repo takes only that subdirectory =="
# README promises `cadre review --full ./src/billing`. ls-files run from a
# subdirectory is path-limited to it, which is the whole mechanism.
D=$(case_dir target_sub); S="$D/src"
mkdir -p "$S/billing"; echo 'charge()' > "$S/billing/charge.js"
echo 'unrelated' > "$S/elsewhere.js"
git -C "$S" add -A; git -C "$S" commit -qm sub
OUT=$(run_cadre "$D" review --full --roster good "$S/billing")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "sub: the subdir is reviewed"    "grep -q 'charge.js' '$R/files.txt'"
check "sub: the rest of the repo is NOT" "! grep -q 'elsewhere.js' '$R/files.txt' && ! grep -q 'app.js' '$R/files.txt'"
check "sub: git listing was used"      "grep -q '^source:    git' '$R/manifest.txt'"
# Synthesis has to work here too: it reads the reviews, never the base.
OUT=$(run_cadre "$D" review --full --roster good,good2 --synth echoer --label sy "$S/billing")
check "sub: synthesis ran"             "[ -s '$D/state/reviews/sy/synthesis.md' ]"

echo "== ★ --full on a plain directory, and .gitignore still applies =="
# The dangerous half of target mode: the reviewers see the whole tree, so a
# gitignored .env must not merely be kept out of the index -- it must not be
# in the directory they run in, because secrets_preflight skips ignored files.
D=$(case_dir target_plain)
mkdir -p "$D/plain"; echo 'a doc worth reviewing' > "$D/plain/notes.md"
printf 'secrets.txt\n' > "$D/plain/.gitignore"; echo 'AWS_SECRET_ACCESS_KEY=abc' > "$D/plain/secrets.txt"
OUT=$(run_cadre "$D" review --full --roster good "$D/plain")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
G=$(ls "$R"/good-*.md 2>/dev/null | head -1)
check "plain: non-repo dir reviewed"    "grep -q 'notes.md' '$G'"
check "plain: it says it is not a repo" "grep -q '^source:    plain' '$R/manifest.txt'"
check "plain: ignored file NOT in tree" "! grep -q 'secrets.txt' '$G'"
check "plain: nor in the file list"     "! grep -q 'secrets.txt' '$R/files.txt'"
check "plain: the exclusion is stated"  "grep -q 'excluded by .gitignore' <<<\"\$OUT\""
# A credential NOT covered by .gitignore must still stop the run outright.
D=$(case_dir target_plain2)
mkdir -p "$D/plain"; echo doc > "$D/plain/notes.md"; echo 'API_TOKEN=x' > "$D/plain/.env"
OUT=$(run_cadre "$D" review --full --roster good "$D/plain"); RC=$?
# ★ On the EXIT CODE and the exact path. "$OUT contains .env" also matches
# .env.example and any chatter, and "no review directory" is equally what an
# unrelated early failure looks like -- so the loose version of this check
# passed whether or not the credential check ran at all. 3 is preflight's own
# code, which is the only discriminating signal. Same rule as the diff path.
check "plain: a .env still refuses"     "[ $RC -eq 3 ]"
check "plain: and it names that file"   "grep -qE '^  \./?\.env\$' <<<\"\$OUT\""
check "plain: no reviewer ever ran"     "! grep -q 'REVIEW by good' <<<\"\$OUT\""
# ★ And the same end to end on the DIFF path, which was never asserted either:
# cmd_review collapsed every run-review.sh failure to exit 1, so a refusal was
# indistinguishable from a flaky run to anything wrapping cadre -- and a retry is
# the wrong response to a credential refusal. The preflight's own code is 3.
D=$(case_dir target_rc); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
echo 'API_TOKEN=x' > "$S/.env"; git -C "$S" add -A; git -C "$S" commit -qm env
OUT=$(run_cadre "$D" review --roster good --base main "$S"); RC=$?
check "diff: a refusal exits 3, not 1"  "[ $RC -eq 3 ]"
# A fresh case: the .env above is committed, so reusing that tree would refuse
# again and the assertion would pass for the wrong reason.
D=$(case_dir target_rc2); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster ghost --base main "$S"); RC=$?
check "diff: a failed run still exits 1" "[ $RC -eq 1 ]"
check "diff: and it says every one failed" "grep -q 'every reviewer failed' <<<\"\$OUT\""

echo "== ★ --full on a single file =="
D=$(case_dir target_file)
echo 'lone document content' > "$D/lone.md"
OUT=$(run_cadre "$D" review --full --roster good "$D/lone.md")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
G=$(ls "$R"/good-*.md 2>/dev/null | head -1)
check "file: a lone file reviewed"    "grep -q 'lone.md' '$G'"
check "file: and only that file"      "[ \$(grep -c . '$R/files.txt') -eq 1 ]"
check "file: label names the file"    "ls '$D/state/reviews' | grep -q 'lone'"

echo "== ★ --full refuses a target too big to hand four models =="
# secrets_preflight catches credentials. Nothing caught pointing this at a tree
# with node_modules in it: every reviewer reads all of it, so it is a bill too.
D=$(case_dir target_big)
mkdir -p "$D/big/vendor"; for i in $(seq 1 30); do echo x > "$D/big/vendor/f$i.js"; done
echo one > "$D/big/main.js"
OUT=$(CADRE_TARGET_MAX_FILES=10 run_cadre "$D" review --full --roster good "$D/big")
check "big: refused"                  "grep -q 'too big to review whole' <<<\"\$OUT\""
check "big: names the file count"     "grep -q '31 file' <<<\"\$OUT\""
check "big: names the worst dir"      "grep -q 'vendor (30 files)' <<<\"\$OUT\""
check "big: names the way out"        "grep -q 'CADRE_TARGET_MAX_FILES' <<<\"\$OUT\""
check "big: no reviewer ever ran"     "! grep -q 'REVIEW by good' <<<\"\$OUT\""
OUT=$(CADRE_TARGET_MAX_FILES=100 run_cadre "$D" review --full --roster good "$D/big")
check "big: raising the cap works"    "! grep -q 'too big' <<<\"\$OUT\""
OUT=$(CADRE_TARGET_MAX_FILES=abc run_cadre "$D" review --full --roster good "$D/big")
check "big: a bad cap is refused"     "grep -q 'must be numbers' <<<\"\$OUT\""

echo "== ★ --full still refuses CADRE_HOME under the target =="
# Stricter here than in diff mode, not looser: --full copies the WHOLE tree, so
# the keys reach the reviewers even when nothing has changed.
D=$(case_dir target_home)
mkdir -p "$D/tree/.cadre/keys"; echo 'K1 the answer' > "$D/tree/.cadre/keys/k.md"
echo doc > "$D/tree/notes.md"
OUT=$(CADRE_HOME="$D/tree/.cadre" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      PATH="$D/bin:$PATH" "$ROOT/bin/cadre" review --full --roster good "$D/tree" 2>&1)
check "full: nested CADRE_HOME refused" "grep -q 'sits inside it' <<<\"\$OUT\""
OUT=$(CADRE_HOME="$D/tree" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      PATH="$D/bin:$PATH" "$ROOT/bin/cadre" review --full --roster good "$D/tree" 2>&1)
check "full: equality refused too"      "grep -q 'sits inside it' <<<\"\$OUT\""

echo "== ★ the dual-grader gate: agreement is the grade, a split scores NOTHING =="
# The rule was decided 2026-07-27 and lived only in the prompts and the notes:
# two graders agree -> that is the grade; they split -> UNRESOLVED, scores
# nothing, report a range; and a split is evidence the KEY is underspecified, not
# a tie to break. Two graders here split on about ONE ITEM IN THREE, and three
# readers scored one candidate 2/6, 4/6 and 6/6 ordered by nothing but leniency.
# Fixtures, not live judges: pre-written grade files are reused when rescore=0,
# so these exercise the reconciliation itself with no model in the loop.
gauntlet_case() {  # gauntlet_case <dir> <spec> <judgeA-verdicts> <judgeB-verdicts>
  local d="$1" spec="$2" va="$3" vb="$4" sl ja jb sha
  mkdir -p "$d/home/p1"
  setup_agents "$d"
  new_repo "$d/checkout"
  sha=$(git -C "$d/checkout" rev-parse HEAD)
  printf '#### K1 blocking - the write is dropped\ntext\n\n#### K2 blocking - the token leaks\ntext\n' \
    > "$d/home/k.md"
  printf 'p1|%s|%s|%s|%s\n' "$sha" "$d/checkout" "$sha" "$d/home/k.md" > "$d/home/passes.conf"
  sl=$(slug "$spec")
  printf 'blocking - the write is dropped\nblocking - the token leaks\n' > "$d/home/p1/$sl-run1.md"
  ja=$(slug good); jb=$(slug good2)
  printf '%s\n' "$va" > "$d/home/p1/$sl-run1.by-$ja.grade.json"
  printf '%s\n' "$vb" > "$d/home/p1/$sl-run1.by-$jb.grade.json"
}
run_gaunt() {  # run_gaunt <dir> <judge-spec> <candidate>
  local d="$1" j="$2" c="$3"
  CADRE_HOME="$d/home" CADRE_WORK="$d/work" CADRE_AGENTS_D="$d/agents.d" \
  CADRE_JUDGE="$j" PATH="$d/bin:$PATH" locked_run "$c" "${GAUNT_RUNS:-1}" p1 2>&1
}
# A second round of the same review and grades: a seat needs two (#23).
second_round() {  # second_round <dir> <spec>
  local f sl; sl=$(slug "$2")
  for f in "$1/home/p1/$sl-run1".*; do cp "$f" "${f/-run1./-run2.}"; done
}
HITBOTH='{"items":{"K1":"HIT","K2":"HIT"},"quotes":{"K1":"the write is dropped","K2":"the token leaks"},"verdict":"found","extras":[]}'
SPLITK2='{"items":{"K1":"HIT","K2":"MISS"},"quotes":{"K1":"the write is dropped"},"verdict":"found","extras":[]}'

# Both judges agree on both items: that IS the grade, no range, seated alone.
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$HITBOTH" "$HITBOTH"
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "gate: agreement scores"        "grep -q 'blocking items hit: \*\*2 / 2\*\*' '$R'"
check "gate: one round seats nobody"  "grep -q 'Verdict: ONE ROUND, not slottable' '$R'"
second_round "$D" terse
OUT=$(GAUNT_RUNS=2 run_gaunt "$D" good,good2 terse)
check "gate: and seats the candidate" "grep -q 'Verdict: SEAT: can review alone' '$R'"
# Not the word anywhere -- the header explains the rule and should say it. No
# ITEM may be unresolved, and no range may be reported.
check "gate: no item is UNRESOLVED"   "! grep -q '=UNRESOLVED' '$R' && ! grep -q ' to .* / ' '$R'"
check "gate: report names both judges" "grep -q 'Judges: .*good.*good2' '$R'"
check "gate: both quotes are shown"   "[ \$(grep -c 'K1 (good' '$R') -ge 1 ]"

# One item split: it scores NEITHER way, and the range straddles "can review
# alone" and "needs a second reader", so there is no seat to recommend.
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$HITBOTH" "$SPLITK2"
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "split: reported as a RANGE"     "grep -q 'blocking items hit: \*\*1 to 2 / 2\*\* (1 UNRESOLVED)' '$R'"
check "split: the item is UNRESOLVED"  "grep -q 'K2=UNRESOLVED' '$R'"
check "split: refuses to slot"         "grep -q 'Verdict: UNRESOLVED, not slottable' '$R'"
check "split: names the two bands"     "grep -q \"straddles the line\" '$R'"
check "split: blames the KEY"          "grep -q 'bug in the KEY' '$R' && grep -q 'another judge swap' '$R'"
check "split: prints BOTH readings"    "grep -q 'good: HIT' '$R' && grep -q 'good2: MISS' '$R'"
check "split: K1 still scored"         "grep -q 'K1=HIT' '$R'"
# ★ The agreed item still counts. A gate that threw away the whole run on one
# split would make the second judge a downgrade rather than a measurement.
check "split: agreed item in the total" "grep -qE 'all items hit: 1 / 2' '$R'"

# ★ A run needs EVERY judge. One judge's reading reconciled against a missing one
# is a single-judge score wearing a two-judge label.
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$HITBOTH" '{"unusable":true}'
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "outage: the run is UNUSABLE"    "grep -q 'run 1: \*\*UNUSABLE\*\*' '$R'"
check "outage: it names which judge"   "grep -q 'good2:' '$R'"
# ★ A pass whose every run was UNUSABLE now says NOTHING MEASURED, not 0/0. It
# used to report "INCONCLUSIVE, no blocking items were graded" and point at the
# registry -- and this assertion accepted that, which is how the shape survived
# to the overnight sweep where 11 of 12 passes produced nothing and the artifact
# still read like a result. 0/0 out of a pass that ran is not a score, so the
# verdict has to be about the measurement failing, and the exit code has to
# agree: a driver piping stdout to /dev/null sees only that.
check "outage: not a 0/0 score"        "! grep -qE '^(- blocking items hit:|\\| graded-only \\| [0-9])' '$R'"
# ★ NOTHING GRADED, not NOTHING MEASURED, and the difference is the whole point:
# the review is on disk. A driver told "4" stops the sweep, which for a judge
# outage means abandoning hours of review production to save one cheap re-grade.
check "outage: NOTHING GRADED"         "grep -q 'Verdict: NOTHING GRADED' '$R'"
check "outage: says reviews exist"     "grep -q 'The reviews exist' '$R'"
check "outage: says do not re-review"  "grep -q 'Do not re-review' '$R'"
check "outage: names the pass"         "grep -q 'p1: 1 review(s) exist but none was gradeable' '$R'"
RCO=0
D3=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D3" terse "$HITBOTH" '{"unusable":true}'
run_gaunt "$D3" good,good2 terse >/dev/null 2>&1 || RCO=$?
check "outage: exit 5, not 4"          "[ '$RCO' -eq 5 ]"
check "outage: the good grade is kept" "[ -s \"\$(ls '$D/home/p1'/*by-\$(slug good).grade.json)\" ]"
check "outage: and says so"            "grep -q 'was NOT discarded' '$R'"

# A single judge still works, and says out loud that it is not a measurement.
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$HITBOTH" "$HITBOTH"
OUT=$(run_gaunt "$D" good terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "solo: still grades"             "grep -q 'blocking items hit: \*\*2 / 2\*\*' '$R'"
check "solo: warns it is one reading"  "grep -q 'ONE judge graded this' '$R'"
check "solo: quotes the real split rate" "grep -q 'one item in three' '$R'"
check "solo: hands over the command"   "grep -q \"CADRE_JUDGE='good,<other-agent>'\" '$R'"
# ★ Two judges must not overwrite a (A,B) report with an (A,C) one: the report
# reconciles every judge that graded, so its name carries the whole list.
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$HITBOTH" "$HITBOTH"
cp "$D/home/p1/$(slug terse)-run1.by-$(slug good2).grade.json" \
   "$D/home/p1/$(slug terse)-run1.by-$(slug trunc).grade.json"
run_gaunt "$D" good,good2 terse >/dev/null 2>&1
run_gaunt "$D" good,trunc  terse >/dev/null 2>&1
check "pairs: two reports, not one"    "[ \$(ls '$D/home'/report-*.md | grep -c .) -eq 2 ]"

# ★ A split DEFER is the most consequential split there is: a deferred blocking
# item is the one finding this tool treats as worse than a miss, so "the gate
# declined to decide" must not read as "the candidate is clear".
DEFERK2='{"items":{"K1":"HIT","K2":"DEFER"},"quotes":{"K1":"the write is dropped","K2":"argued it was fine"},"verdict":"found","extras":[]}'
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$DEFERK2" "$SPLITK2"
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "split DEFER: not disqualifying" "! grep -q 'Verdict: DO NOT SLOT' '$R'"
check "split DEFER: but called out"    "grep -q 'did NOT disqualify' '$R'"
check "split DEFER: says it is undecided" "grep -q 'declined to decide, it did not clear it' '$R'"
# Both judges agreeing on DEFER still disqualifies outright. That rule is the
# one thing in this tool with no tuning knob and the gate must not soften it.
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$DEFERK2" "$DEFERK2"
OUT=$(run_gaunt "$D" good,good2 terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "agreed DEFER disqualifies"      "grep -q 'Verdict: DO NOT SLOT' '$R'"

# ★ Per judge, not against the whole CADRE_JUDGE string: with two judges
# spec_agent returns "a,b" and the self-grading warning silently stopped firing.
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" good "$HITBOTH" "$HITBOTH"
OUT=$(run_gaunt "$D" good,good2 good)
check "self-grading warned per judge"  "grep -q \"judge 'good' are the same CLI\" <<<\"\$OUT\""
check "and the call budget doubles"    "grep -q '2 judge calls' <<<\"\$OUT\""

echo "== ★ more than two judges is a vote, and this does not vote =="
D=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D" terse "$HITBOTH" "$HITBOTH"
OUT=$(run_gaunt "$D" good,good2,trunc terse)
check "three judges refused"           "grep -q 'Two is the most this scores' <<<\"\$OUT\""
check "and it says why"                "grep -q 'becomes a vote' <<<\"\$OUT\""
# Two graders of one lineage are one grader in two seats: warn, never refuse.
# This checks the warning, not a live provider. Supply both the install probe
# and the adapter so it works without opencode installed and never calls it.
printf '#!/bin/sh\nexit 0\n' > "$D/bin/opencode"; chmod +x "$D/bin/opencode"
printf 'run_opencode() { echo "DID NOT RUN, offline lineage fixture."; }\n' > "$D/agents.d/opencode.sh"
OUT=$(run_gaunt "$D" 'opencode:openai/gpt-5,opencode:openai/gpt-5-mini' terse)
check "same-lineage judges warned"     "grep -q 'are both .* models' <<<\"\$OUT\""
check "warned, not refused"            "! grep -q 'Two is the most' <<<\"\$OUT\""
# A duplicate is not a second opinion; it collapses to one judge.
OUT=$(run_gaunt "$D" good,good terse)
R=$(ls "$D/home"/report-*.md | head -1)
check "a repeated judge is deduped"    "grep -q 'ONE judge graded this' '$R'"

echo "== ★ admission control: one review per label at a time (#32) =="
# The label is the identity of the measurement, so two callers reaching for it
# compute the same path and `mkdir` decides. The loser has to hear WHY it lost:
# a live run is "go back to sleep" (exit 8), a finished one is a spent label
# (refuse, or --force), a dead one is reclaimed with the corpse parked.
D=$(case_dir claim); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
run_cadre "$D" review --roster good --synth none --base main --label pr-1 "$S" >/dev/null
L="$D/state/reviews/pr-1"
check "claim: a finished run leaves no .claim"   "[ -s '$L/report.md' ] && [ ! -e '$L/.claim' ]"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-1 "$S"); RC=$?
check "claim: a spent label refuses"             "[ '$RC' -eq 2 ]"
check "claim: and says how to re-measure"        "grep -q -- '--force' <<<\"\$OUT\""
check "claim: refusing parks nothing"            "! ls -d '$L'.stale.* >/dev/null 2>&1"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-1 --force "$S"); RC=$?
check "claim: --force re-measures (exit 0)"      "[ '$RC' -eq 0 ]"
check "claim: --force parked the old review"     "ls -d '$L'.stale.* >/dev/null 2>&1"
check "claim: --force says it reclaimed"         "grep -q 'reclaimed pr-1' <<<\"\$OUT\""
check "claim: and the new review is real"        "[ -s '$L/report.md' ]"
# A LIVE claim: this test shell's own pid, which is certainly alive.
mkdir -p "$D/state/reviews/pr-2"
printf '%s\n%s\n%s\n' "$$" "${HOSTNAME:-$(uname -n)}" "$(date +%s)" > "$D/state/reviews/pr-2/.claim"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-2 "$S"); RC=$?
check "claim: a live run exits 8"                "[ '$RC' -eq 8 ]"
check "claim: and names the holder"              "grep -q \"pid $$\" <<<\"\$OUT\""
check "claim: and says it is not a failure"      "grep -q 'not a failure' <<<\"\$OUT\""
check "claim: live dir untouched"                "[ -f '$D/state/reviews/pr-2/.claim' ] && [ ! -e '$D/state/reviews/pr-2/report.md' ]"
# ★ --force never displaces a live run.
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-2 --force "$S"); RC=$?
check "claim: --force still exits 8 on a live run" "[ '$RC' -eq 8 ]"
check "claim: and parked nothing"                "! ls -d '$D/state/reviews/pr-2.stale.'* >/dev/null 2>&1"
# A DEAD claim: a pid that has already exited, same host.
( : ) & DEADPID=$!; wait "$DEADPID" 2>/dev/null
mkdir -p "$D/state/reviews/pr-3"; echo "half-written" > "$D/state/reviews/pr-3/prompt.txt"
printf '%s\n%s\n%s\n' "$DEADPID" "${HOSTNAME:-$(uname -n)}" "$(date +%s)" > "$D/state/reviews/pr-3/.claim"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-3 "$S"); RC=$?
check "claim: a dead holder is reclaimed"        "[ '$RC' -eq 0 ] && [ -s '$D/state/reviews/pr-3/report.md' ]"
check "claim: the corpse is parked, not deleted" "grep -q half-written '$D'/state/reviews/pr-3.stale.*/prompt.txt"
check "claim: reclaim is announced"              "grep -q 'is gone' <<<\"\$OUT\""
# A claim from ANOTHER host cannot be probed: live inside the TTL, stale past it.
mkdir -p "$D/state/reviews/pr-4"
printf '%s\n%s\n%s\n' "1" "some-other-box" "$(( $(date +%s) - 60 ))" > "$D/state/reviews/pr-4/.claim"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-4 "$S"); RC=$?
check "claim: foreign host inside TTL is live"   "[ '$RC' -eq 8 ]"
OUT=$(CADRE_CLAIM_TTL=30 run_cadre "$D" review --roster good --synth none --base main --label pr-4 "$S"); RC=$?
check "claim: foreign host past TTL is reclaimed" "[ '$RC' -eq 0 ] && [ -s '$D/state/reviews/pr-4/report.md' ]"
# A failed run releases the claim too, and the empty dir is still removed.
OUT=$(run_cadre "$D" review --roster ghost --synth none --base main --label pr-5 "$S"); RC=$?
check "claim: a failed run leaves no .claim"     "[ ! -e '$D/state/reviews/pr-5/.claim' ]"
# ★ Identity, not just a live pid. The claim carries the holder's process
# start time; a live pid with a different one is a reincarnation.
mkdir -p "$D/state/reviews/pr-10"
printf '%s\n%s\n%s\n%s\n' "$$" "${HOSTNAME:-$(uname -n)}" "$(date +%s)" "$(ps -o lstart= -p $$ | tr -s ' ' | sed 's/^ //;s/ $//')" > "$D/state/reviews/pr-10/.claim"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-10 "$S"); RC=$?
check "claim: matching start time is live (8)"   "[ '$RC' -eq 8 ]"
printf '%s\n%s\n%s\n%s\n' "$$" "${HOSTNAME:-$(uname -n)}" "$(date +%s)" "Thu Jan  1 00:00:00 1970" > "$D/state/reviews/pr-10/.claim"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-10 "$S"); RC=$?
check "claim: live pid, other start time = dead"  "[ '$RC' -eq 0 ] && [ -s '$D/state/reviews/pr-10/report.md' ]"
# A half-written record (the winner's publication window) is busy, not dead.
mkdir -p "$D/state/reviews/pr-11"; : > "$D/state/reviews/pr-11/.claim"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-11 "$S"); RC=$?
check "claim: an empty .claim on a fresh dir is busy" "[ '$RC' -eq 8 ]"
# A sidecar with no owner (older than a minute) is recovered, not obeyed.
mkdir -p "$D/state/reviews/pr-12.taking"; touch -d '-2 minutes' "$D/state/reviews/pr-12.taking" 2>/dev/null || touch -A -000200 "$D/state/reviews/pr-12.taking"
mkdir -p "$D/state/reviews/pr-12"; touch -d '-2 minutes' "$D/state/reviews/pr-12" 2>/dev/null || touch -A -000200 "$D/state/reviews/pr-12"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-12 "$S"); RC=$?
check "claim: an abandoned sidecar is recovered" "[ '$RC' -eq 0 ] && [ -s '$D/state/reviews/pr-12/report.md' ] && [ ! -d '$D/state/reviews/pr-12.taking' ]"
# The claim is held through synthesis and released after it.
OUT=$(run_cadre "$D" review --roster good,good2 --synth echoer --base main --label pr-13 "$S"); RC=$?
check "claim: released after synthesis"          "[ -s '$D/state/reviews/pr-13/synthesis.md' ] && [ ! -e '$D/state/reviews/pr-13/.claim' ]"
# ★ Two losers on one label: the reclaim sequence is serialised by a sidecar,
# and a caller that finds the sidecar taken is looking at a live reclaim.
mkdir -p "$D/state/reviews/pr-6" "$D/state/reviews/pr-6.taking"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-6 "$S"); RC=$?
check "claim: a reclaim in progress exits 8"     "[ '$RC' -eq 8 ]"
check "claim: and parks nothing"                 "! ls -d '$D/state/reviews/pr-6.stale.'* >/dev/null 2>&1"
# ★ The winner between its mkdir and its first write: no record, no report, a
# directory seconds old. Busy, not dead.
mkdir -p "$D/state/reviews/pr-7"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-7 "$S"); RC=$?
check "claim: a fresh empty dir is busy (8)"     "[ '$RC' -eq 8 ]"
check "claim: and is left alone"                 "[ -d '$D/state/reviews/pr-7' ] && ! ls -d '$D/state/reviews/pr-7.stale.'* >/dev/null 2>&1"
# The same dir two minutes old is a run that died before it could say so.
touch -d '-2 minutes' "$D/state/reviews/pr-7" 2>/dev/null || touch -A -000200 "$D/state/reviews/pr-7"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-7 "$S"); RC=$?
check "claim: an old empty dir is reclaimed"     "[ '$RC' -eq 0 ] && [ -s '$D/state/reviews/pr-7/report.md' ]"
# ★ pid reuse after a reboot: a same-host claim whose pid is alive but whose
# start is past the TTL is dead. pid 1 is always alive.
mkdir -p "$D/state/reviews/pr-8"
printf '%s\n%s\n%s\n' "1" "${HOSTNAME:-$(uname -n)}" "$(( $(date +%s) - 20000 ))" > "$D/state/reviews/pr-8/.claim"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-8 "$S"); RC=$?
check "claim: same-host live pid past TTL is dead" "[ '$RC' -eq 0 ] && [ -s '$D/state/reviews/pr-8/report.md' ]"
# pid 0 is the process group, so kill -0 0 always succeeds; it is not a holder.
mkdir -p "$D/state/reviews/pr-9"
printf '%s\n%s\n%s\n' "0" "${HOSTNAME:-$(uname -n)}" "$(date +%s)" > "$D/state/reviews/pr-9/.claim"
OUT=$(run_cadre "$D" review --roster good --synth none --base main --label pr-9 "$S"); RC=$?
check "claim: pid 0 is not a live holder"        "[ '$RC' -eq 0 ] && [ -s '$D/state/reviews/pr-9/report.md' ]"
# No sidecar left behind by any path above.
check "claim: no .taking sidecars remain"        "! ls -d '$D/state/reviews/'*.taking 2>/dev/null | grep -v pr-6 | grep -q ."

echo "== ★ #29: the synthesizer's seat runs last; a thin panel exits 10 =="
D=$(case_dir seatorder); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster good,good2,terse --synth good --base main --label so "$S")
check "order: synth's seat moved last"      "grep -q 'seat order: good moved last' <<<\"\$OUT\""
check "order: good2 dispatched before good" "[ \$(grep -n '^  good2: started' <<<\"\$OUT\" | cut -d: -f1) -lt \$(grep -n '^  good: started' <<<\"\$OUT\" | cut -d: -f1) ]"
check "order: terse dispatched before good" "[ \$(grep -n '^  terse: started' <<<\"\$OUT\" | cut -d: -f1) -lt \$(grep -n '^  good: started' <<<\"\$OUT\" | cut -d: -f1) ]"
check "order: all three still reviewed"     "grep -q '3 ok, 0 degraded' <<<\"\$OUT\""
OUT=$(run_cadre "$D" review --roster good,good2 --synth none --base main --label so2 "$S")
check "order: no synth, roster order kept"  "! grep -q 'seat order' <<<\"\$OUT\" && [ \$(grep -n '^  good: started' <<<\"\$OUT\" | cut -d: -f1) -lt \$(grep -n '^  good2: started' <<<\"\$OUT\" | cut -d: -f1) ]"
OUT=$(run_cadre "$D" review --roster good --synth good --base main --label so3 "$S")
check "order: a synth-only roster is not shuffled" "! grep -q 'seat order' <<<\"\$OUT\""
# The floor: off by default, exit 10 after synthesis when set and unmet.
OUT=$(run_cadre "$D" review --roster good,dead --synth none --base main --label fl0 "$S"); RC=$?
check "floor: off by default"               "[ '$RC' -eq 0 ]"
OUT=$(CADRE_PANEL_MIN=2 run_cadre "$D" review --roster good,good2,dead --synth echoer --base main --label fl1 "$S"); RC=$?
check "floor: met -> exit 0"                "[ '$RC' -eq 0 ]"
OUT=$(CADRE_PANEL_MIN=2 run_cadre "$D" review --roster good,dead,chrome --synth none --base main --label fl2 "$S"); RC=$?
R="$D/state/reviews/fl2"
check "floor: unmet -> exit 10"             "[ '$RC' -eq 10 ]"
check "floor: says how thin"                "grep -q 'PANEL BELOW FLOOR: 1 of 3' <<<\"\$OUT\""
check "floor: the real review survives"     "ls '$R'/good-*.md >/dev/null 2>&1"
check "floor: report carries the note"      "grep -q 'Panel below floor' '$R/report.md'"
check "floor: claim released"               "[ ! -e '$R/.claim' ]"
# Degraded counts as usable: partial findings are still findings.
OUT=$(CADRE_PANEL_MIN=2 run_cadre "$D" review --roster good,trunc,dead --synth none --base main --label fl3 "$S"); RC=$?
check "floor: degraded counts as usable"    "[ '$RC' -eq 0 ]"
# Synthesis still ran on the thin panel: the artifacts are what a runner posts.
OUT=$(CADRE_PANEL_MIN=3 run_cadre "$D" review --roster good,good2,dead --synth echoer --base main --label fl4 "$S"); RC=$?
check "floor: synthesis ran before exit 10" "[ '$RC' -eq 10 ] && [ -s '$D/state/reviews/fl4/synthesis.md' ]"
# ★ A malformed floor is refused, never silently "off".
OUT=$(CADRE_PANEL_MIN=3x run_cadre "$D" review --roster good,dead --synth none --base main --label fl5 "$S"); RC=$?
check "floor: malformed value is refused"   "[ '$RC' -eq 2 ] && grep -q 'whole number' <<<\"\$OUT\""
check "floor: and releases the claim"       "[ ! -e '$D/state/reviews/fl5/.claim' ]"
# The denominator is the whole roster, gate-skipped seats included.
OUT=$(CADRE_PANEL_MIN=2 run_cadre "$D" review --roster 'good,dead,good2?min-lines=99999' --synth none --base main --label fl6 "$S"); RC=$?
check "floor: gated seats count as requested" "[ '$RC' -eq 10 ] && grep -q 'PANEL BELOW FLOOR: 1 of 3' <<<\"\$OUT\""

echo "== ★ findings.json: the engine's output, and what it must never lose =="
# The engine/benchmark seam (#25). findings.json is what a consumer grades, so
# every assertion here is about a way the file could look right and be wrong.
D=$(case_dir engine_out); S="$D/src"
git -C "$S" checkout -qb feature; echo change >> "$S/app.js"; git -C "$S" commit -qam feat
OUT=$(run_cadre "$D" review --roster finder,good,dead --base main --synth echoer --label fj "$S")
FJ="$D/state/reviews/fj/findings.json"
check "fj: findings.json is written"   "[ -s '$FJ' ]"
check "fj: it is valid json"           "jq -e . '$FJ' >/dev/null"
check "fj: schema is declared"         "[ \"\$(jq -r .schema '$FJ')\" = 'cadre/findings@1' ]"

# ★ Content-addressed, per run-review.sh: the snapshot COMMIT is an unreferenced
# stash that `git gc` reclaims, so a consumer holding a commit sha cannot prove
# later what was reviewed. The tree ids can.
check "fj: base_tree recorded"     "jq -e '.target.base_tree | test(\"^[0-9a-f]{7,}\$\")' '$FJ' >/dev/null"
check "fj: reviewed_tree recorded" "jq -e '.target.reviewed_tree | test(\"^[0-9a-f]{7,}\$\")' '$FJ' >/dev/null"

# The four shapes the anchor is built for, and the two that must stay out.
check "fj: every stated severity is claimed" \
  "[ \$(jq '[.claims[] | select(.reviewer | startswith(\"finder\"))] | length' '$FJ') -eq 4 ]"
check "fj: prose about blocking is NOT a claim" \
  "! jq -e '.claims[] | select(.source_text | test(\"This is not blocking\"))' '$FJ' >/dev/null"
check "fj: the verdict line is NOT a claim" \
  "! jq -e '.claims[] | select(.source_text | test(\"^Verdict\"))' '$FJ' >/dev/null"
# ★ The severity is the tail of the anchored match, not the leftmost vocabulary
# word on the line. `**Critical:** should-fix` is a real shape and the leftmost
# word is in the LABEL, so a bare word scan records the wrong severity -- and
# records it confidently, in the layer a reviewer is scored from.
check "fj: a label does not steal the severity" \
  "[ \"\$(jq -r '.claims[] | select(.source_text | test(\"Critical:\")) | .severity_stated' '$FJ')\" = 'should-fix' ]"
check "fj: severity_stated is verbatim, not mapped" \
  "jq -e '[.claims[].severity_stated] | index(\"nit\")' '$FJ' >/dev/null"
check "fj: a claim cites its own file and line" \
  "jq -e '.claims[] | select(.source.file | startswith(\"finder\")) | .source.line > 0' '$FJ' >/dev/null"
check "fj: location is null, never guessed" \
  "[ \$(jq '[.claims[] | select(.location != null)] | length' '$FJ') -eq 0 ]"

# ★ THE RAIL. Nothing downstream may reach the graded layer: no verify verdict,
# no settle disposition, no ledger id. If one of those keys ever appears on a
# claim, a reviewer's score has quietly become a function of a later model's
# quality -- and it will still look like a score, which is why this is asserted
# rather than commented.
check "fj: claims carry no settle/verify fields" \
  "[ \$(jq '[.claims[] | keys[] | select(. == \"status\" or . == \"ledger_id\" or . == \"verdict\")] | length' '$FJ') -eq 0 ]"
check "fj: verify is off by default"   "[ \"\$(jq -r .verify.ran '$FJ')\" = 'false' ]"


# ★ A reviewer that produced nothing is IN the panel as absent. Dropping it would
# leave a consumer computing denominators over survivors only, which is the
# false-clearance shape the NO USABLE REVIEW block in the merge exists to stop --
# there is no point fixing it in the prose and losing it in the JSON.
check "fj: the dead reviewer is in the panel" \
  "[ \"\$(jq -r '.panel[] | select(.reviewer | startswith(\"dead\")) | .state' '$FJ')\" = 'absent' ]"
check "fj: and it contributes no claims" \
  "[ \$(jq '[.claims[] | select(.reviewer | startswith(\"dead\"))] | length' '$FJ') -eq 0 ]"
check "fj: synthesis status is recorded" "[ \"\$(jq -r .synthesis.status '$FJ')\" = 'ok' ]"

# ★ findings[] asserted NON-EMPTY, and the count named. The first version of
# this check was `length == 0 or (has the slots)`, which is true of an empty
# array -- so it passed while engine_findings was reading the wrong path and
# emitting nothing at all, for an entire commit. A test with an `or length == 0`
# escape hatch on the thing it is measuring measures nothing.
D=$(case_dir engine_merge); S="$D/src"
git -C "$S" checkout -qb feature; echo change >> "$S/app.js"; git -C "$S" commit -qam feat
OUT=$(run_cadre "$D" review --roster finder,good --base main --synth synthmerge --label mg "$S")
MJ="$D/state/reviews/mg/findings.json"
check "mg: the merge produced findings"  "[ \$(jq '.findings | length' '$MJ') -eq 3 ]"
check "mg: findings carry the settle slots" \
  "jq -e '[.findings[] | select(has(\"status\") and has(\"ledger_id\"))] | length == 3' '$MJ' >/dev/null"
check "mg: the settle slots start null" \
  "[ \$(jq '[.findings[] | select(.status != null or .ledger_id != null)] | length' '$MJ') -eq 0 ]"
# ★ agreement is COPIED from the synthesizer's own [n/d], never recomputed. A
# denominator derived here from a count of files would restore the bug the merge
# already fixed: an absent reviewer read as a dissent.
check "mg: the quorum is copied verbatim" \
  "[ \"\$(jq -c '.findings[] | select(.source_text | test(\"session token\")) | .agreement' '$MJ')\" = '{\"numerator\":2,\"denominator\":3}' ]"
check "mg: a second tag is read too" \
  "[ \"\$(jq -c '.findings[] | select(.severity == \"nit\") | .agreement' '$MJ')\" = '{\"numerator\":1,\"denominator\":3}' ]"
# ★ No tag means null, NOT [n/1]. Inventing a denominator is how a lone finding
# starts looking like a finding the panel considered and declined to back.
check "mg: an untagged finding gets null, not a guess" \
  "[ \"\$(jq -r '.findings[] | select(.source_text | test(\"no quorum tag\")) | .agreement' '$MJ')\" = 'null' ]"
# The claims layer is untouched by any of it.
check "mg: claims are unaffected by the merge" \
  "[ \$(jq '.claims | length' '$MJ') -eq 4 ]"

# ★ A GATE-SKIPPED seat is still in the panel, and `skipped` is not `absent`.
# cmd_review filters a failed-gate seat out of $specs before dispatch, so a panel
# built from $specs alone reports a roster of one where the user asked for two --
# the same panel-reads-cleaner-than-it-was shape as losing a dead reviewer, just
# sourced from config rather than from a failure. Found by a cross-model review.
D=$(case_dir engine_gate); S="$D/src"
git -C "$S" checkout -qb feature; echo one >> "$S/app.js"; git -C "$S" commit -qam feat
OUT=$(run_cadre "$D" review --roster 'finder,good2 ?min-lines=999' --base main --synth none --label gt "$S")
GJ="$D/state/reviews/gt/findings.json"
check "gt: the gated seat is in the panel" \
  "[ \$(jq '[.panel[] | select(.state == \"skipped\")] | length' '$GJ') -eq 1 ]"
check "gt: it is skipped, NOT absent" \
  "! jq -e '.panel[] | select(.reviewer | startswith(\"good2\")) | select(.state == \"absent\")' '$GJ' >/dev/null"
check "gt: the gate that stopped it is named" \
  "jq -e '.panel[] | select(.state == \"skipped\") | .skipped_gate | test(\"min-lines\")' '$GJ' >/dev/null"
check "gt: and the reason is kept"  \
  "jq -e '.panel[] | select(.state == \"skipped\") | .skipped_reason | test(\"lines\")' '$GJ' >/dev/null"
check "gt: the roster size is honest" "[ \$(jq '.panel | length' '$GJ') -eq 2 ]"
check "gt: a skipped seat contributes no claims" \
  "[ \$(jq '[.claims[] | select(.reviewer | startswith(\"good2\"))] | length' '$GJ') -eq 0 ]"

# ★ ONE BAD BYTE MUST NOT ERASE A REVIEW, and `-a` on the extraction grep is the
# whole defence. Measured here, GNU grep 3.12: a NUL byte anywhere in the file
# makes it binary, and the entire output collapses to one "binary file matches"
# line -- ON STDERR, so it never even enters the pipeline. Every finding in that
# review disappears from claims[] and the reviewer reads as having found nothing.
# There is no diagnostic to notice and the digit guard never fires; without -a it
# is completely silent, in the direction that clears a reviewer that did its job.
#
# A NUL is not exotic in this corpus: an adapter that dumps a provider's raw
# bytes on a failure is a shape cadre already models (see the `dead` stub, which
# prints a wall of raw output). Other greps draw the binary line elsewhere --
# ugrep treats invalid UTF-8 as binary too -- which is the argument for forcing
# text mode rather than reasoning about any one implementation's heuristic.
D=$(case_dir engine_bytes); S="$D/src"
git -C "$S" checkout -qb feature; echo one >> "$S/app.js"; git -C "$S" commit -qam feat
OUT=$(run_cadre "$D" review --roster finder,good --base main --synth none --label by "$S")
BJ="$D/state/reviews/by/findings.json"
FR=$(ls "$D/state/reviews/by"/finder-*.md | head -1)
# A NUL mid-review, on a line that is NOT itself a finding.
printf -- '- blocking: a genuine defect after the bad byte\n' >> "$FR"
printf -- 'chatter carrying a NUL: \000 here\n' >> "$FR"
printf -- '* **Severity**: nit trailing finding\n' >> "$FR"
# Both halves, or the test proves nothing about which flag does the work.
check "by: without -a the whole review is suppressed" \
  "[ \$(grep -nEi 'blocking|nit' '$FR' 2>/dev/null | wc -l) -eq 0 ]"
check "by: with -a every line comes back" \
  "[ \$(grep -anEi 'blocking|nit' '$FR' 2>/dev/null | wc -l) -ge 2 ]"
# Re-project over the mutated file: same code path cmd_review uses.
( set -uo pipefail; export CADRE_ROOT="$ROOT"
  . "$ROOT/tests/lib/py-helpers.sh"
  engine_write_findings "$D/state/reviews/by" none "" finder good >/dev/null 2>&1 )
check "by: the pre-existing claims survive" \
  "[ \$(jq '[.claims[] | select(.reviewer | startswith(\"finder\"))] | length' '$BJ') -eq 6 ]"
check "by: the finding after the bad byte is claimed" \
  "jq -e '.claims[] | select(.source_text | test(\"genuine defect\"))' '$BJ' >/dev/null"
check "by: and so is the one below it" \
  "jq -e '.claims[] | select(.source_text | test(\"trailing finding\"))' '$BJ' >/dev/null"

# ★ The most degraded panel that still leaves a record: ONE truncated review and
# one reviewer that never returned. This is the shape the "written on every path"
# claim is really about, and cmd_review has an early return above the projection
# (`rmdir "$out"; return "$rrc"`) that could plausibly have skipped it. Measured:
# a surviving .partial keeps the run at rc 0, so the projection does run.
D=$(case_dir engine_degraded); S="$D/src"
git -C "$S" checkout -qb feature; echo one >> "$S/app.js"; git -C "$S" commit -qam feat
OUT=$(run_cadre "$D" review --roster trunc,dead --base main --synth none --label dg "$S")
DJ="$D/state/reviews/dg/findings.json"
check "dg: a partial-only panel is recorded" "[ -s '$DJ' ]"
check "dg: the truncated seat is degraded" \
  "[ \"\$(jq -r '.panel[] | select(.reviewer | startswith(\"trunc\")) | .state' '$DJ')\" = 'degraded' ]"
check "dg: the failed seat is absent"       \
  "[ \"\$(jq -r '.panel[] | select(.reviewer | startswith(\"dead\")) | .state' '$DJ')\" = 'absent' ]"
# ★ And the case that legitimately has NO findings.json: every reviewer failed, so
# cmd_review rmdirs an empty review dir and there is nothing to project. The file
# being absent is correct here -- which is exactly why a missing findings.json must
# never be read as a clean panel.
D=$(case_dir engine_allfail); S="$D/src"
git -C "$S" checkout -qb feature; echo one >> "$S/app.js"; git -C "$S" commit -qam feat
OUT=$(run_cadre "$D" review --roster dead,dead --base main --synth none --label af "$S"); RC=$?
check "af: an all-failed panel exits nonzero" "[ '$RC' -ne 0 ]"
check "af: and leaves no review dir at all"   "[ ! -d '$D/state/reviews/af' ]"

# ★ CLAIMS COME FROM DISK, NOT FROM THE MERGE, and this is the test that proves
# it rather than the comment that claims it. bigfinder's only severity is its
# LAST line and the cap cuts the review well before it, so the synthesizer never
# saw that finding. A projection built by parsing synthesis.md would score this
# reviewer as having missed a cleartext-token bug it actually reported.
export CADRE_SYNTH_MAX=300
D=$(case_dir engine_cap); S="$D/src"
git -C "$S" checkout -qb feature; echo change >> "$S/app.js"; git -C "$S" commit -qam feat
OUT=$(run_cadre "$D" review --roster bigfinder,good --base main --synth echoer --label cap "$S")
unset CADRE_SYNTH_MAX
FJ="$D/state/reviews/cap/findings.json"
check "cap: the merge was truncated"   "grep -q 'CADRE SENT ONLY ITS FIRST' '$D/state/reviews/cap/synthesis.md'"
check "cap: the finding is NOT in the merge" \
  "! grep -q 'PAST_THE_CAP' '$D/state/reviews/cap/synthesis.md'"
check "cap: but it IS claimed"          \
  "[ \$(jq '[.claims[] | select(.source_text | test(\"PAST_THE_CAP\"))] | length' '$FJ') -eq 1 ]"

# ★ Written when no merge happened at all. A degraded panel is exactly the one a
# benchmark most needs to see, and hanging the write off cmd_synthesize's success
# path would delete it from the record instead -- absence read as nothing, one
# layer above the block that already fixed this inside the merge.
D=$(case_dir engine_nosynth); S="$D/src"
git -C "$S" checkout -qb feature; echo change >> "$S/app.js"; git -C "$S" commit -qam feat
OUT=$(run_cadre "$D" review --roster finder,good --base main --synth none --label ns "$S")
FJ="$D/state/reviews/ns/findings.json"
check "ns: no synthesis ran"            "[ ! -e '$D/state/reviews/ns/synthesis.md' ]"
check "ns: findings.json still written" "[ -s '$FJ' ]"
check "ns: status says not_run"         "[ \"\$(jq -r .synthesis.status '$FJ')\" = 'not_run' ]"
check "ns: the claims survived anyway"  "[ \$(jq '.claims | length' '$FJ') -eq 4 ]"
check "ns: and findings[] is empty"     "[ \$(jq '.findings | length' '$FJ') -eq 0 ]"

# A single-reviewer panel has nothing to merge, and still made claims.
D=$(case_dir engine_one); S="$D/src"
git -C "$S" checkout -qb feature; echo change >> "$S/app.js"; git -C "$S" commit -qam feat
OUT=$(run_cadre "$D" review --roster finder --base main --synth echoer --label one "$S")
FJ="$D/state/reviews/one/findings.json"
check "one: findings.json written"      "[ -s '$FJ' ]"
check "one: status says skipped"        "[ \"\$(jq -r .synthesis.status '$FJ')\" = 'skipped' ]"
check "one: claims survived"            "[ \$(jq '.claims | length' '$FJ') -eq 4 ]"
# ============================================================================
# #2: the benchmark path gets the same record the panel path has.
# ============================================================================
# ★ grade.sh used to reconstruct every run's state by probing which suffix
# existed on disk -- a state machine encoded in filenames, which cannot carry a
# duration, an exit code or a prompt size at all.

echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
