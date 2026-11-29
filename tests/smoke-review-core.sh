#!/usr/bin/env bash
# Core live review, roster parsing, gates, preflight, parallel, and credential isolation.
set -uo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
. "$ROOT/tests/lib/smoke-helpers.sh"

echo "== normal branch review =="
D=$(case_dir normal); S="$D/src"
git -C "$S" checkout -qb feature
echo committed >> "$S/app.js"; git -C "$S" commit -qam feat
echo uncommitted >> "$S/app.js"
mkdir -p "$S/src"; echo new > "$S/src/newfeature.js"      # untracked
echo 'SECRET=1' > "$S/.env.local"; echo '.env.local' >> "$S/.gitignore"
echo noise > "$S/debug.log"                                # ignored
BEFORE="$(git -C "$S" status --porcelain | md5sum)$(git -C "$S" rev-parse HEAD)"
OUT=$(run_cadre "$D" review --roster good,trunc,dead,ghost --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
G=$(ls "$R"/good-*.md 2>/dev/null | head -1)
check "source repo untouched"        "[ \"\$BEFORE\" = \"\$(git -C '$S' status --porcelain | md5sum)\$(git -C '$S' rev-parse HEAD)\" ]"
check "no refs/cadre left behind"    "[ -z \"\$(git -C '$S' for-each-ref refs/cadre)\" ]"
check "work dir cleaned"             "[ -z \"\$(ls -A '$D/work')\" ]"
check "untracked file in the DIFF"   "grep -q 'src/newfeature.js' '$R'/report.md"
check "gitignored secret excluded"   "! grep -q 'env.local' '$G'"
check "ignored log excluded"         "! grep -q 'debug.log' '$G'"
check ".env.example did not refuse"  "[ -n '$G' ]"
check "missing agent -> FAILED"      "grep -q 'NOT INSTALLED' '$R'/ghost-*.failed"
# ★ #31: same bucket, different sentence. The operator reads MISCONFIGURED and
# goes to the roster, not to a reviewer that was never called.
check "missing agent reads MISCONFIGURED"   "grep -q 'ghost.*MISCONFIGURED' '$R/report.md'"
check "and not as a reviewer FAILED"        "! grep -qE '^- .ghost. — \*\*FAILED' '$R/report.md'"
check "report says the panel is smaller"    "grep -q 'never ran' '$R/report.md'"
check "unit: NOT INSTALLED -> misconfigured" "[ \"\$(failure_kind '$R'/ghost-*.failed)\" = misconfigured ]"
check "unit: phrase names the box, not the model" "failure_phrase '$R'/ghost-*.failed '' 0 | grep -q 'not a verdict on the model'"
printf 'agentcall: unknown agent %s (have: good)\n' "'nope'" > "$D/ac.txt"
check "unit: agentcall die -> misconfigured" "[ \"\$(failure_kind '$D/ac.txt' 2)\" = misconfigured ]"
printf 'DID NOT RUN, misconfigured: model gpt-99 is not served by this account\n' > "$D/adm.txt"
check "unit: adapter opt-in marker -> misconfigured" "[ \"\$(failure_kind '$D/adm.txt' 0)\" = misconfigured ]"
# ★ A reviewer OF this repo opens with the marker's first words. Whole
# sentences only, or a review is filed as a seat that never ran.
printf 'NOT INSTALLED handling is too broad in run-review.sh.\n- should-fix: the check matches prose.\nVerdict: ship it after that fix\n' > "$D/prose.txt"
check "unit: prose starting NOT INSTALLED stays failed" "[ \"\$(failure_kind '$D/prose.txt' 1)\" = failed ]"
# The marker on line 2 is the line that gets quoted, not line 1.
printf 'cli chrome\nagentcall: unknown agent %s (have: good)\n' "'nope'" > "$D/ac2.txt"
check "unit: a line-2 marker is the quoted line" "failure_phrase '$D/ac2.txt' 2 | grep -q 'MISCONFIGURED: agentcall: unknown agent'"
printf 'DID NOT COMPLETE, no text returned (stopReason=Error).\n' > "$D/dnc.txt"
check "unit: a provider failure stays failed" "[ \"\$(failure_kind '$D/dnc.txt' 1)\" = failed ]"
check "all 4 roster rows in report"  "[ \$(grep -c '^- \`' '$R/report.md') -eq 4 ]"

# ---- three-state reviewer health ---------------------------------------------
# ★ The truncated case used to assert .md.failed. That was the overcorrection for
# a partial grok review scoring as COMPLETE: it stopped the overstatement by
# throwing the findings away. Both halves are wrong, so it is its own state now.
check "truncated -> .partial not .failed" "ls '$R'/trunc-*.md.partial >/dev/null 2>&1"
check "truncated is NOT a clean review"   "! ls '$R'/trunc-*.md >/dev/null 2>&1"
check "partial findings kept, not binned" "grep -q 'partial finding' '$R'/trunc-*.md.partial"
check "DEGRADED row in the report"        "grep -q 'DEGRADED' '$R/report.md'"
check "report says silence is not clean"  "grep -q 'silence is not' '$R/report.md'"
check "partial review body in report"     "grep -q 'partial finding' '$R/report.md'"
check "counts name all four states"       "grep -qE '1 ok, 1 degraded, 0 inconclusive, 2 failed' <<<\"\$OUT\""
# ★ Marker name decides, not content. This stub prints a raw dump AFTER its
# marker; a "text before the marker" heuristic would file it as a partial.
check "DID NOT COMPLETE + raw -> FAILED"  "ls '$R'/dead-*.md.failed >/dev/null 2>&1"
check "dead reviewer has no .partial"     "! ls '$R'/dead-*.md.partial >/dev/null 2>&1"
# ★ The checkout is synthetic, so its shas die with it. The manifest has to name
# commits that still resolve in the user's repo or it is not provenance.
MB=$(grep '^base:' "$R/manifest.txt" | awk '{print $2}')
MS=$(grep '^snapshot:' "$R/manifest.txt" | awk '{print $2}')
check "manifest base resolves in repo"     "git -C '$S' cat-file -e '$MB^{commit}' 2>/dev/null"
check "manifest snapshot resolves in repo" "git -C '$S' cat-file -e '$MS^{commit}' 2>/dev/null"

echo "== ★ untracked-only change on the default branch =="
# stash create does not consider a new file a change, so SNAP == BASE == HEAD.
# This used to exit "nothing to review" while sitting on the whole feature.
D=$(case_dir untracked_only); S="$D/src"
echo brand new > "$S/feature.js"
OUT=$(run_cadre "$D" review --roster good --base HEAD "$S")
check "reviews an untracked-only change" "grep -q '1 ok' <<<\"\$OUT\""
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "the new file reached the diff"    "grep -q 'feature.js' '$R'/report.md"

echo "== ★ broken index must abort, not silently review HEAD =="
D=$(case_dir bad_index); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
echo dirty >> "$S/app.js"
OUT=$(GIT_INDEX_FILE=/dev/null run_cadre "$D" review --roster good --base main "$S")
check "aborts on stash-create failure"   "grep -qi 'stash create failed' <<<\"\$OUT\""
check "no review dir was created"        "[ ! -d '$D/state/reviews' ] || [ -z \"\$(ls -A '$D/state/reviews')\" ]"

echo "== ★ unsignable commit must abort, not claim 'carried' =="
D=$(case_dir gpgsign); S="$D/src"
echo brand new > "$S/feature.js"
git -C "$S" config commit.gpgsign true
git -C "$S" config user.signingkey NO_SUCH_KEY
OUT=$(run_cadre "$D" review --roster good --base HEAD "$S")
check "carries new files despite gpgsign" "grep -q 'carried 1 untracked' <<<\"\$OUT\""
check "and does not fail the run"         "grep -q '1 ok' <<<\"\$OUT\""

echo "== roster parsing =="
D=$(case_dir roster); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
mkdir -p "$D/state"
printf '# staffed\ngood\ngood2' > "$D/state/roster"          # NO trailing newline
OUT=$(run_cadre "$D" review --base main "$S")
check "last roster line not dropped"  "grep -q '2 reviewer(s)' <<<\"\$OUT\""
OUT=$(run_cadre "$D" review --roster good,good --base main "$S")
check "duplicate spec refused"        "grep -q 'listed twice' <<<\"\$OUT\""
printf '# good\n' > "$D/state/roster"
OUT=$(run_cadre "$D" review --base main "$S")
check "all-commented roster refused"  "grep -q 'commented out' <<<\"\$OUT\""
OUT=$(run_cadre "$D" review --roster good --label reuse --base main "$S")
OUT=$(run_cadre "$D" review --roster good --label reuse --base main "$S"); RC=$?
check "label is single-use"           "grep -q 'already holds a finished review' <<<\"\$OUT\" && [ '$RC' -eq 2 ]"

echo "== user-declared roster seat gates =="
# One added line is below the declared threshold. The all-skipped case is still
# a successful, durable review record: silence here would erase the decision.
D=$(case_dir gate_below); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster 'good ?min-lines=2' --base main "$S"); RC=$?
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "gate: below threshold exits clean" "[ $RC -eq 0 ]"
check "gate: skip is loud in report"      "grep -qF -- '- \`good\` — SKIPPED by its roster gate (?min-lines=2: diff is 1 lines).' '$R/report.md'"
check "gate: skipped slot has zero spend" "grep -qP '\tgood\t.*\tskipped\t0\t\t0\t2\t' '$R/slots.tsv'"
check "gate: receipt keeps empty seconds"  "grep -qF '| \`good\` |  | skipped |  | 0.0 | 0.0 | 0 |' '$R/report.md'"
check "gate: console counts the skip"      "grep -q '0 ok, 0 degraded, 0 inconclusive, 0 failed, 1 skipped' <<<\"\$OUT\""
check "gate: no prompt reached the seat"   "[ ! -e '$R/good.md' ]"

# The environment source uses the same parser, and equality runs the seat.
D=$(case_dir gate_at); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(CADRE_ROSTER='good ?min-lines=1' run_cadre "$D" review --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "gate: at threshold runs"          "grep -qP '\tgood\t.*\tok\t' '$R/slots.tsv'"
check "gate: run has no skip artifacts" "! grep -q 'SKIPPED' '$R/report.md' && ! grep -qP '\tskipped\t' '$R/slots.tsv'"

# The roster-file source exercises the deliberately crude path definition.
D=$(case_dir gate_untested); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
mkdir -p "$D/state"; printf 'good ?untested\n' > "$D/state/roster"
OUT=$(run_cadre "$D" review --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "gate: untested code change runs" "grep -qP '\tgood\t.*\tok\t' '$R/slots.tsv'"

D=$(case_dir gate_tested); S="$D/src"
git -C "$S" checkout -qb feature
echo x >> "$S/app.js"; mkdir -p "$S/tests"; echo test > "$S/tests/unit.js"
git -C "$S" add -A; git -C "$S" commit -qm f
OUT=$(run_cadre "$D" review --roster 'good ?untested' --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "gate: test file defeats untested" "grep -qF '(?untested: diff includes a test file)' '$R/report.md'"

D=$(case_dir gate_and); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster 'good ?min-lines=1 ?min-files=2' --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "gate: AND skips when one fails" "grep -qF '(?min-files=2: diff touches 1 files)' '$R/report.md'"

D=$(case_dir gate_all); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --all-seats --roster 'good ?min-lines=999' --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "gate: --all-seats forces run" "grep -qP '\tgood\t.*\tok\t' '$R/slots.tsv'"

D=$(case_dir gate_full); echo doc > "$D/whole.md"
OUT=$(run_cadre "$D" review --full --roster 'good ?min-lines=999' "$D/whole.md")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "gate: --full runs gated seat" "grep -qP '\tgood\t.*\tok\t' '$R/slots.tsv'"
check "gate: --full rule is reported" "grep -qF -- '--full review: seat gates do not apply.' '$R/report.md'"

D=$(case_dir gate_bad); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
mkdir -p "$D/state"; printf '# roster\ngood ?min-lines=0\n' > "$D/state/roster"
OUT=$(run_cadre "$D" review --base main "$S"); RC=$?
check "gate: malformed dies at parse time" "[ $RC -ne 0 ] && grep -q \"roster line 2 .*malformed gate '?min-lines=0'\" <<<\"\$OUT\""
OUT=$(run_cadre "$D" review --roster 'good ?min-lines=1,good ?min-lines=2' --base main "$S")
check "gate: duplicate key is spec only" "grep -q \"'good' listed twice\" <<<\"\$OUT\""
OUT=$(run_cadre "$D" run 'good ?min-lines=1'); RC=$?
check "gate: graded pass rejects gates" "[ $RC -ne 0 ] && grep -qF \"seat gates are for 'cadre review'; a graded pass needs every seat present\" <<<\"\$OUT\""

# Only active specs reach synthesis. A skipped seat is visible in report/slots,
# but never appears in the echoer's copy of the synthesis prompt.
D=$(case_dir gate_synth); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster 'good,good2,terse ?min-lines=999' --synth echoer --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "gate: skipped absent from synthesis" "[ -s '$R/synthesis.md' ] && ! grep -q 'terse' '$R/synthesis.md'"

echo "== capability preflight =="
# Adapters declare what they cannot do; dispatch refuses a doomed seat before
# spending tokens. Undeclared = unrestricted (loose is safe).

# A declared role:reviewer refusal blocks the seat, names the declaration in the
# report and slots.tsv, and leaves sibling seats free to run.
D=$(case_dir cap_block); S="$D/src"
printf '#!/bin/sh\nexit 0\n' > "$D/bin/refuses"; chmod +x "$D/bin/refuses"
cat > "$D/agents.d/refuses.sh" <<'A'
cannot_refuses() { echo "role:reviewer"; }
run_refuses() { echo "SHOULD NOT RUN"; echo "Verdict: ship it"; }
A
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster refuses,good --base main "$S"); RC=$?
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "cap: blocked seat exits clean"   "[ $RC -eq 0 ]"
check "cap: skip names declaration"     "grep -qF -- '- \`refuses\` — SKIPPED by capability preflight (role:reviewer:' '$R/report.md'"
check "cap: reason is in the report"    "grep -q 'declared unable to serve as a reviewer' '$R/report.md'"
check "cap: skipped slot has zero spend" "grep -qP '\trefuses\t.*\tskipped\t0\t\t0\t2\t' '$R/slots.tsv'"
check "cap: no prompt reached the seat" "[ ! -e '$R'/refuses-*.md ] && [ -z \"\$(ls '$R'/refuses-* 2>/dev/null)\" ]"
check "cap: sibling seat still ran"     "grep -qP '\tgood\t.*\tok\t' '$R/slots.tsv'"
check "cap: console counts the skip"    "grep -q '1 ok, 0 degraded, 0 inconclusive, 0 failed, 1 skipped' <<<\"\$OUT\""

# ★ Undeclared = unrestricted. A test for the exemption must feed it input the
# rule would otherwise CATCH: a security-audit-shaped stack on an adapter with
# NO cannot_ declaration. If preflight blocked on prompt shape alone, this fails.
# Mutation: add `cannot_good() { echo prompt:security-audit; }` and the next
# check must go red.
D=$(case_dir cap_undeclared); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(CADRE_STACK='Please run a full security audit of this codebase for vulnerabilities.' \
  run_cadre "$D" review --roster good --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "cap: undeclared passes security-audit stack" "grep -qP '\tgood\t.*\tok\t' '$R/slots.tsv'"
check "cap: undeclared has no skip artifacts"       "! grep -q 'SKIPPED by capability preflight' '$R/report.md'"

# Declared prompt:security-audit blocks only when the brief is audit-shaped.
D=$(case_dir cap_audit); S="$D/src"
printf '#!/bin/sh\nexit 0\n' > "$D/bin/audithate"; chmod +x "$D/bin/audithate"
cat > "$D/agents.d/audithate.sh" <<'A'
cannot_audithate() { echo "prompt:security-audit"; }
run_audithate() { echo "SHOULD NOT RUN"; echo "Verdict: ship it"; }
A
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
# Normal brief mentions "security" in the priority list — that is NOT audit-shaped.
OUT=$(run_cadre "$D" review --roster audithate --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "cap: security-in-priority still runs" "grep -qP '\taudithate\t.*\tok\t' '$R/slots.tsv'"
# Audit-shaped stack trips the declaration.
OUT=$(CADRE_STACK='Please run a full security audit of this codebase for vulnerabilities.' \
  run_cadre "$D" review --roster audithate --label audit2 --base main "$S")
R="$D/state/reviews/audit2"
check "cap: audit-shaped stack blocks" "grep -qF 'SKIPPED by capability preflight (prompt:security-audit:' '$R/report.md'"
check "cap: audit skip in slots.tsv"   "grep -qP '\taudithate\t.*\tskipped\t0\t\t0\t2\t' '$R/slots.tsv'"

# Model-keyed: cerebras/* is role:reviewer-only. Any adapter:cerebras/... is
# blocked as a reviewer and accepted as a judge.
D=$(case_dir cap_cerebras); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster 'good:cerebras/gpt-oss-120b' --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "cap: cerebras reviewer blocked" "grep -qF 'SKIPPED by capability preflight (role:reviewer:' '$R/report.md'"
check "cap: cerebras reason names API" "grep -q 'reasoning_content' '$R/report.md'"
check "cap: cerebras no review artifact" "! ls '$R'/good-*.md '$R'/good-*.md.failed '$R'/good-*.md.partial 2>/dev/null | grep -q ."

# As judge: need_judge must accept cerebras (role:reviewer does not fire).
OUT=$(CADRE_HOME="$D/state" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      PATH="$D/bin:$PATH" CADRE_JUDGE='good:cerebras/gpt-oss-120b' \
      "$ROOT/bin/cadre" grade nosuchagent 2>&1 || true)
check "cap: cerebras judge not blocked" "! grep -qi 'capability preflight' <<<\"\$OUT\""
check "cap: cerebras judge past install" "! grep -q 'not installed' <<<\"\$OUT\""

# A seat that declares role:judge is refused at need_judge.
printf '#!/bin/sh\nexit 0\n' > "$D/bin/nojudge"; chmod +x "$D/bin/nojudge"
cat > "$D/agents.d/nojudge.sh" <<'A'
cannot_nojudge() { echo "role:judge"; }
run_nojudge() { echo x; }
A
OUT=$(CADRE_HOME="$D/state" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      PATH="$D/bin:$PATH" CADRE_JUDGE=nojudge \
      "$ROOT/bin/cadre" grade nosuchagent 2>&1 || true)
check "cap: role:judge refused at need_judge" "grep -q \"blocked by capability preflight (role:judge:\" <<<\"\$OUT\""

# cadre preflight prints the table (model-level + per-seat).
printf '#!/bin/sh\nexit 0\n' > "$D/bin/refuses"; chmod +x "$D/bin/refuses"
cat > "$D/agents.d/refuses.sh" <<'A'
cannot_refuses() { echo "role:reviewer"; }
run_refuses() { echo x; }
A
OUT=$(run_cadre "$D" preflight --roster 'good,refuses,good:cerebras/gpt-oss-120b')
check "cap: preflight shows unrestricted" "grep -qE 'good[[:space:]]+\\(none\\)' <<<\"\$OUT\""
check "cap: preflight shows adapter decl" "grep -q 'refuses' <<<\"\$OUT\" && grep -q 'role:reviewer' <<<\"\$OUT\""
check "cap: preflight shows cerebras model" "grep -q 'model:cerebras' <<<\"\$OUT\""
echo "== parallel =="
D=$(case_dir parallel); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster good,good2,trunc --jobs 3 --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "all 3 accounted for in parallel" "[ \$(grep -c '^- \`' '$R/report.md') -eq 3 ]"
check "parallel work dir cleaned"       "[ -z \"\$(ls -A '$D/work')\" ]"

# ★ jobs < roster size. With --jobs 3 and three reviewers the slot loop never
# runs, so the one branch that can deadlock or miscount stayed untested.
OUT=$(run_cadre "$D" review --roster good,good2,trunc --jobs 2 --label throttle --base main "$S")
R2="$D/state/reviews/throttle"
check "throttled queue runs everyone"   "[ \$(grep -c '^- \`' '$R2/report.md') -eq 3 ]"
check "throttled work dir cleaned"      "[ -z \"\$(ls -A '$D/work')\" ]"

echo "== ★ deleted credentials must not reach reviewers =="
# A full clone carries history the preflight cannot scan: a .env committed once
# and deleted still answers `git log -p`. The checkout is built as a synthetic
# two-commit repo so there is no earlier history to mine.
D=$(case_dir history_leak); S="$D/src"
echo 'API_TOKEN=history-only-secret' > "$S/.env"
git -C "$S" add -A; git -C "$S" commit -qm "oops"
git -C "$S" rm -q "$S/.env" 2>/dev/null || git -C "$S" rm -q .env
git -C "$S" commit -qm "remove it"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
echo dirty >> "$S/app.js"
cat > "$D/agents.d/good.sh" <<'A'
run_good() {
  echo "REVIEW by good"
  ( cd "$dir" && echo "--history--" && git log -p --all 2>/dev/null | head -200 )
  echo "Verdict: ship it"
}
A
OUT=$(run_cadre "$D" review --roster good --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
G=$(ls "$R"/good-*.md 2>/dev/null | head -1)
check "deleted secret NOT reachable"  "! grep -q 'history-only-secret' '$G'"
check "history is only the two commits" "[ \$(grep -c '^commit ' '$G') -le 2 ]"
check "the run still succeeded"       "grep -q '1 ok' <<<\"\$OUT\""


echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
