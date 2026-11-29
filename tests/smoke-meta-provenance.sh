#!/usr/bin/env bash
# Benchmark run record (#2), declared state field, served model (#51), language slice (#9), and TMPDIR (#85).
set -uo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
. "$ROOT/tests/lib/smoke-helpers.sh"

echo "== ★ #2: the benchmark run record =="
DB=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DB" terse "$HITBOTH" "$HITBOTH"
SLB2=$(slug terse)
rm -f "$DB/home/p1/$SLB2-run1.md"            # make the agent actually run
run_gaunt "$DB" good,good2 terse >/dev/null 2>&1 || true
BREC="$DB/home/p1/runs.jsonl"
check "bench: a record is written"     "[ -s '$BREC' ]"
check "bench: dispatch before complete" \
  "[ \$(grep -n dispatch '$BREC' | head -1 | cut -d: -f1) -lt \$(grep -n complete '$BREC' | tail -1 | cut -d: -f1) ]"
check "bench: state is a field"        "grep -q '\"state\":\"ok\"' '$BREC'"
# ★ `run` is the field the benchmark side needs and the panel side does not: one
# pass asks the SAME seat for N runs, so seat alone does not identify a row.
check "bench: the run index is recorded" "grep -q '\"run\":1' '$BREC'"
check "bench: rc is recorded"          "grep -qE '\"rc\":[0-9]+' '$BREC'"
check "bench: attempts are recorded"   "grep -qE '\"attempts\":[0-9]+' '$BREC'"
check "bench: prompt size is recorded, not reconstructed" \
  "grep -qE '\"prompt_bytes\":[1-9][0-9]*' '$BREC'"
check "bench: reader round-trips the state" \
  "[ \"\$(record_rows '$BREC' complete run state | awk -F'\t' '\$1==1{print \$2}')\" = ok ]"

# ★ THE gap #12 had to leave open. At grade time the exit code was gone, so a
# clock kill and an ordinary crash read identically and #12 deliberately refused
# to guess one from bytes. The record carries rc, so a pass WITH a record can
# name the timeout -- and a pass WITHOUT one must still refuse.
DT2=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DT2" terse "$HITBOTH" "$HITBOTH"
rm -f "$DT2/home/p1/$SLB2-run1.md"
printf 'a reviewer thinking out loud before the clock got it\n' > "$DT2/home/p1/$SLB2-run1.md.failed"
printf '{"event":"complete","pass":"p1","seat":"terse","slug":"%s","run":1,"state":"failed","rc":124,"secs":900}\n' "$SLB2" \
  > "$DT2/home/p1/runs.jsonl"
OUTT=$(CADRE_HOME="$DT2/home" CADRE_WORK="$DT2/work" CADRE_AGENTS_D="$DT2/agents.d" \
  CADRE_JUDGE=good,good2 PATH="$DT2/bin:$PATH" "$ROOT/bin/cadre" grade terse 1 p1 2>&1 || true)
RT2=$(ls "$DT2/home"/report-*.md | head -1)
check "bench: a recorded rc names the timeout at grade time" \
  "grep -q 'TIMED OUT' '$RT2'"
check "bench: and says it is not a verdict on the model" \
  "grep -q \"cadre's own clock killed it\" '$RT2'"

# ★ The legacy half of the same criterion: a pass with NO record still grades,
# and still declines to claim a timeout it cannot know about. Identical
# artifact, no runs.jsonl.
DL=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DL" terse "$HITBOTH" "$HITBOTH"
rm -f "$DL/home/p1/$SLB2-run1.md"
printf 'a reviewer thinking out loud before the clock got it\n' > "$DL/home/p1/$SLB2-run1.md.failed"
OUTL=$(CADRE_HOME="$DL/home" CADRE_WORK="$DL/work" CADRE_AGENTS_D="$DL/agents.d" \
  CADRE_JUDGE=good,good2 PATH="$DL/bin:$PATH" "$ROOT/bin/cadre" grade terse 1 p1 2>&1 || true)
RL=$(ls "$DL/home"/report-*.md | head -1)
check "bench: no record => no timeout claimed"  "! grep -q 'TIMED OUT' '$RL'"
check "bench: legacy pass still names the run"  "grep -q 'produced output but no usable review' '$RL'"

# ★ The record is APPEND-ONLY and `cadre run` re-dispatches a run whose .md is
# missing, so two invocations of the same failing run leave TWO completions for
# it. Taking the first would describe the artifact on disk with an earlier
# attempt's exit code -- a run that timed out once and crashed the next time
# would be reported "TIMED OUT, cadre's own clock killed it" about the crash.
# The manufactured verdict #12 exists to kill, arriving through the record.
DS=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DS" terse "$HITBOTH" "$HITBOTH"
rm -f "$DS/home/p1/$SLB2-run1.md"
printf 'a reviewer that crashed outright\n' > "$DS/home/p1/$SLB2-run1.md.failed"
{ printf '{"event":"complete","pass":"p1","seat":"terse","slug":"%s","run":1,"state":"failed","rc":124,"secs":900}\n' "$SLB2"
  printf '{"event":"complete","pass":"p1","seat":"terse","slug":"%s","run":1,"state":"failed","rc":1,"secs":3}\n' "$SLB2"
} > "$DS/home/p1/runs.jsonl"
OUTS=$(CADRE_HOME="$DS/home" CADRE_WORK="$DS/work" CADRE_AGENTS_D="$DS/agents.d" \
  CADRE_JUDGE=good,good2 PATH="$DS/bin:$PATH" "$ROOT/bin/cadre" grade terse 1 p1 2>&1 || true)
RS2=$(ls "$DS/home"/report-*.md | head -1)
check "bench: the LAST completion wins, not the first" "! grep -q 'TIMED OUT' '$RS2'"
check "bench: and the crash is described as one" \
  "grep -q 'produced output but no usable review' '$RS2'"

# ★ The half that last-match does NOT fix, and the worse one: runs.jsonl lives
# at $CADRE_HOME/<label>/ and is SHARED BY EVERY CANDIDATE benchmarked on that
# pass. Keyed on run index alone, `run == 1` matches run 1 of every seat that
# ever ran there -- so grading one candidate reads another's exit code, with no
# re-run involved at all. Here the OTHER seat's row is the last one in the file,
# so a last-match-without-a-seat-filter still gets it wrong.
DX2=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DX2" terse "$HITBOTH" "$HITBOTH"
rm -f "$DX2/home/p1/$SLB2-run1.md"
printf 'this seat crashed outright\n' > "$DX2/home/p1/$SLB2-run1.md.failed"
{ printf '{"event":"complete","pass":"p1","seat":"terse","slug":"%s","run":1,"state":"failed","rc":1,"secs":3}\n' "$SLB2"
  printf '{"event":"complete","pass":"p1","seat":"waffle","slug":"%s","run":1,"state":"failed","rc":124,"secs":900}\n' "$(slug waffle)"
} > "$DX2/home/p1/runs.jsonl"
OUTX2=$(CADRE_HOME="$DX2/home" CADRE_WORK="$DX2/work" CADRE_AGENTS_D="$DX2/agents.d" \
  CADRE_JUDGE=good,good2 PATH="$DX2/bin:$PATH" "$ROOT/bin/cadre" grade terse 1 p1 2>&1 || true)
RX2=$(ls "$DX2/home"/report-*.md | head -1)
check "bench: another seat's rc is not borrowed" "! grep -q 'TIMED OUT' '$RX2'"

# ============================================================================
# #2 criterion 2: the adapter DECLARES its state, out of band.
# ============================================================================
# ★ The only channel used to be a marker in the review text, which cadre
# edge-matched back out -- and text a MODEL controls can collide with text the
# contract reserves. Both known collisions are that shape.
echo "== ★ #2: state as a declared field =="
MD=$(mktemp -d -p "$SANDBOX")
printf 'a fluent review with findings\nVerdict: ship it\n' > "$MD/art"

check "meta: no declaration => the text still decides" \
  "[ \$(classify_run '$MD/art' 0) = ok ]"
printf 'state=degraded\n' > "$MD/art.meta"
check "meta: a declared state outranks the text" \
  "[ \$(classify_run '$MD/art' 0) = degraded ]"
# ★ ...including against the EXIT CODE, which is the case the marker contract
# already privileged: an adapter that stopped early and also exited nonzero.
check "meta: it outranks a nonzero exit too" \
  "[ \$(classify_run '$MD/art' 1) = degraded ]"

# ★ THE collision this criterion exists to kill. A synthesis is ASKED to say
# which reviewers were truncated, so its own text quoting the marker is the most
# likely legitimate answer in the system -- and no text test can tell that from
# a real truncation. Quoting is not declaring.
printf 'The codex seat stopped early:\n_TRUNCATED, it was killed at the timeout._\nVerdict: ship it\n' \
  > "$MD/quoted"
check "meta: quoting a marker is not declaring a state" \
  "[ \$(classify_run '$MD/quoted' 0 synth) = ok ]"
printf 'state=degraded\n' > "$MD/quoted.meta"
check "meta: but the adapter can still declare one" \
  "[ \$(classify_run '$MD/quoted' 0 synth) = degraded ]"

# ★ EMPTY still wins. An adapter that declared `ok` and returned nothing is
# describing an intention, not a result -- and a chrome-only artifact scored as
# a clean review is the worst failure in the system.
printf '\033[0m\n   \n' > "$MD/empty"; printf 'state=ok\n' > "$MD/empty.meta"
check "meta: a declaration cannot rescue an empty artifact" \
  "[ \$(classify_run '$MD/empty' 0) = failed ]"

# ★ A typo must not silently become a state. Falling back is the safe direction:
# a wrong FIELD outranks the text and would be believed.
printf 'state=nonsense\n' > "$MD/art.meta"
check "meta: an unknown state falls back to the text" \
  "[ \$(classify_run '$MD/art' 0) = ok ]"
# Last declaration wins, so an adapter that revises itself is not ambiguous.
printf 'state=failed\nstate=degraded\n' > "$MD/art.meta"
check "meta: the last declaration wins" \
  "[ \$(classify_run '$MD/art' 0) = degraded ]"

# ---- the channel, end to end -----------------------------------------------
# ★ An adapter that calls cadre_state must reach classify_run, and the state it
# declares must be the one recorded. `terse` returns a valid short review, so
# without the declaration this run would be `ok` -- the assertion is that the
# declaration, not the text, decided.
DD=$(case_dir declared)
cat > "$DD/agents.d/declarer.sh" <<'A'
run_declarer() {
  cadre_state degraded "caught its own stopReason"
  echo "a partial finding, and no marker anywhere in this text"
}
A
printf '#!/bin/sh\nexit 0\n' > "$DD/bin/declarer"; chmod +x "$DD/bin/declarer"
git -C "$DD/src" checkout -qb feature
echo committed >> "$DD/src/app.js"; git -C "$DD/src" commit -qam feat
OUTD=$(run_cadre "$DD" review --roster declarer --synth none --base main --label dc "$DD/src")
RD="$DD/state/reviews/dc"
check "meta: the declared state reaches the record" \
  "grep -q '\"state\":\"degraded\"' '$RD/runs.jsonl'"
check "meta: and the artifact is filed as partial" \
  "ls '$RD'/declarer*.md.partial >/dev/null 2>&1"
# ★ Names the ACTUAL baseline. This asserted "text alone would have said ok",
# which was wrong: that artifact states no findings and no verdict, so without
# the declaration classify_run would have called it `inconclusive`. Either way
# the declaration decided -- but a test that misnames what it is comparing
# against is a test nobody can check.
check "meta: no marker in the text at all" \
  "! grep -q '_TRUNCATED' '$RD'/declarer*.md.partial"
check "meta: and without the .meta that text is inconclusive, not degraded" \
  "[ \$(classify_run '$RD'/declarer*.md.partial 0) = inconclusive ]"
# ★ Consumed, not left behind. A .meta outliving its run would classify the NEXT
# attempt at that slot by this one's field.
check "meta: the declaration does not outlive the run" \
  "! ls '$RD'/*.meta >/dev/null 2>&1"

# ★ The path handed to the adapter must not be inside the panel directory. $OUT
# holds every other reviewer's output, which is what CADRE_WORK was added to the
# scrub list to protect; a writable path into it would route straight around
# that. The adapter echoes what it was given.
cat > "$DD/agents.d/peeker.sh" <<'A'
run_peeker() {
  echo "META_WAS=${CADRE_RUN_META:-unset}"
  echo "Verdict: ship it"
}
A
printf '#!/bin/sh\nexit 0\n' > "$DD/bin/peeker"; chmod +x "$DD/bin/peeker"
OUTP=$(run_cadre "$DD" review --roster peeker --synth none --base main --label pk "$DD/src")
RP="$DD/state/reviews/pk"
check "meta: the adapter does get a channel" \
  "grep -q 'META_WAS=/' '$RP'/peeker*.md"
check "meta: and it is NOT inside the panel dir" \
  "! grep -q \"META_WAS=\$RP\" '$RP'/peeker*.md"

# ★ THE containment claim, which the peeker above cannot make: an adapter is a
# function inside agentcall, so it is on the ALLOWED side of the boundary. What
# must not see CADRE_RUN_META is the CLI the adapter spawns. This stub binary
# prints its own environment, which is the only place that boundary is visible.
cat > "$DD/bin/envdump" <<'B'
#!/bin/sh
env | grep -c '^CADRE_RUN_META=' || true
B
chmod +x "$DD/bin/envdump"
cat > "$DD/agents.d/envdump.sh" <<'A'
run_envdump() {
  echo "SPAWNED_SAW=$(envdump)"
  echo "ADAPTER_SAW=${CADRE_RUN_META:+yes}"
  echo "Verdict: ship it"
}
A
OUTE=$(run_cadre "$DD" review --roster envdump --synth none --base main --label ev "$DD/src")
RE2="$DD/state/reviews/ev"
# Guards the assertion itself: if the adapter never saw it either, the next
# check would pass while proving nothing about the boundary.
check "meta: the adapter itself DOES see it"   "grep -q 'ADAPTER_SAW=yes' '$RE2'/envdump*.md"
check "meta: the spawned CLI does NOT"         "grep -q 'SPAWNED_SAW=0' '$RE2'/envdump*.md"

# ★ The synth slot gets the channel too, and it is the slot the doc uses as its
# motivating example: a synthesis quoting `_TRUNCATED` cannot be told from a
# real truncation by any text test, which is why ctx=synth ignores the marker.
# Without this wiring `cadre_state` would be a no-op in exactly the seat that
# needs it most.
cat > "$DD/agents.d/synthdecl.sh" <<'A'
run_synthdecl() {
  cadre_state failed "the merge never completed"
  echo "a merged review that looks perfectly fine"
}
A
printf '#!/bin/sh\nexit 0\n' > "$DD/bin/synthdecl"; chmod +x "$DD/bin/synthdecl"
# Two seats: a synthesis of one review is skipped as pointless, so a one-seat
# roster would leave the synth adapter never dispatched.
OUTSD=$(run_cadre "$DD" review --roster good,good2 --synth synthdecl --base main --label sd "$DD/src" 2>&1)
RSD="$DD/state/reviews/sd"
check "meta: a synth adapter can declare failure" \
  "grep -q 'synthesis' <<<\"\$OUTSD\" && [ ! -s '$RSD/synthesis.md' ]"
check "meta: the declared failure is kept as .failed" \
  "[ -s '$RSD/synthesis.md.failed' ]"
check "meta: and the declaration does not outlive it" \
  "[ ! -e '$RSD/.synth-tmp.meta' ]"

# ★ agentcall standing alone must not require cadre to be driving it. With no
# CADRE_RUN_META in the environment, cadre_state is a no-op that cannot fail.
STANDALONE=$(CADRE_AGENTS_D="$DD/agents.d" PATH="$DD/bin:$PATH" \
  "$ROOT/bin/agentcall" declarer -d "$DD/src" hi 2>&1)
check "meta: cadre_state is a no-op outside cadre" \
  "grep -q 'a partial finding' <<<\"\$STANDALONE\""
check "meta: and it says nothing on the way through" \
  "! grep -qi 'cadre_state\|CADRE_RUN_META' <<<\"\$STANDALONE\""

echo "== ★ #51: the served model is a field on the record and the row =="
# An adapter whose spec pins no model declares the one that actually served it.
# The fixture reads the model from a file so two panels can differ with one
# adapter -- which is exactly the mid-sweep default-model change #51 is about.
DM=$(case_dir modelfield)
cat > "$DM/agents.d/modeller.sh" <<A
run_modeller() {
  cadre_model "\$(cat "$DM/served-model")"
  echo "**should-fix**"
  echo "app.js:1 -- a finding"
  echo "Verdict: should-fix"
}
A
printf '#!/bin/sh\nexit 0\n' > "$DM/bin/modeller"; chmod +x "$DM/bin/modeller"
git -C "$DM/src" checkout -qb feature
echo committed >> "$DM/src/app.js"; git -C "$DM/src" commit -qam feat
echo model-alpha > "$DM/served-model"
run_cadre "$DM" review --roster modeller,good --synth none --base main --label m1 "$DM/src" >/dev/null
RM1="$DM/state/reviews/m1"
check "model: the declaration reaches the record" \
  "grep -q '\"model\":\"model-alpha\"' '$RM1/runs.jsonl'"
check "model: and slots.tsv column 12" \
  "awk -F'\t' '\$2 == \"modeller\" && \$12 == \"model-alpha\" { f=1 } END { exit !f }' '$RM1/slots.tsv'"
# ★ EMPTY, never a default: the pinned seat's spec already says what ran, and
# a value copied from it would read as a measurement.
check "model: a seat that declares nothing is EMPTY" \
  "awk -F'\t' '\$2 == \"good\" && NF == 12 && \$12 == \"\" { f=1 } END { exit !f }' '$RM1/slots.tsv'"
check "model: columns 1-11 did not move" \
  "awk -F'\t' '\$2 == \"modeller\" && \$4 == \"ok\" && \$8 == 2 && \$11 ~ /^[0-9a-f]{12}\$/ { f=1 } END { exit !f }' '$RM1/slots.tsv'"
check "model: the report's receipts name it" \
  "grep -qF '| \`modeller\` | model-alpha | ok |' '$RM1/report.md'"
check "model: and leave the pinned seat blank" \
  "grep -qF '| \`good\` |  | ok |' '$RM1/report.md'"
check "model: the meta file does not outlive the run" \
  "! ls '$RM1'/*.meta >/dev/null 2>&1"
# ★ Same channel, second key: an adapter that had to retry its CLI (agy.sh)
# declares attempts=N and the record carries it as adapter_attempts, beside the
# harness's own rate-limit `attempts`. A seat that declares nothing reads null.
cat > "$DM/agents.d/retrier.sh" <<A
run_retrier() {
  [ -n "\${CADRE_RUN_META:-}" ] && printf 'attempts=2\n' >> "\$CADRE_RUN_META"
  echo "**should-fix**"
  echo "app.js:1 -- a finding"
  echo "Verdict: should-fix"
}
A
printf '#!/bin/sh\nexit 0\n' > "$DM/bin/retrier"; chmod +x "$DM/bin/retrier"
run_cadre "$DM" review --roster retrier,good --synth none --base main --label m1r "$DM/src" >/dev/null
RM1R="$DM/state/reviews/m1r"
check "attempts: the adapter's count reaches the record" \
  "grep -q '\"seat\":\"retrier\".*\"adapter_attempts\":2' '$RM1R/runs.jsonl'"
check "attempts: a seat that declares none is null, not 0" \
  "grep -q '\"seat\":\"good\".*\"adapter_attempts\":null' '$RM1R/runs.jsonl'"
# The same seat under a different default: two rows, named as such.
echo model-beta > "$DM/served-model"
run_cadre "$DM" review --roster modeller,good --synth none --base main --label m2 "$DM/src" >/dev/null
OUT=$(run_cadre "$DM" receipts "$DM/state/reviews")
check "model: receipts name the seat served by two model sets" \
  "grep -q '^Model: seat modeller was served by 2 different model sets (model-alpha; model-beta)' <<<\"\$OUT\""
# ★ Not just a warning: the totals are split too. Two rows for the family,
# one per served model, and the MODEL column says which is which.
check "model: the family is listed once per model" \
  "awk '\$NF == \"model-alpha\" { a=1 } \$NF == \"model-beta\" { b=1 } END { exit !(a && b) }' <<<\"\$OUT\""
check "model: and each row holds one run" \
  "awk '\$NF == \"model-alpha\" && \$2 == 1 { a=1 } \$NF == \"model-beta\" && \$2 == 1 { b=1 } END { exit !(a && b) }' <<<\"\$OUT\""
check "model: the pinned seat is not accused" \
  "! grep -q 'seat good was served' <<<\"\$OUT\""
# ★ Both branches: agreement is said out loud too, and a table with no model
# column at all says nothing rather than agreeing about nothing.
OUT=$(run_cadre "$DM" receipts "$RM1")
check "model: one model is stated, not implied" \
  "grep -q '^Model: every seat that names its served model was served by one model set' <<<\"\$OUT\""
mkdir -p "$DM/nomodel"
printf 'r1\tcodex:a\topenai\tok\t1024\t7\t2048\t2\taaaaaaaaaaaa\tbbbbbbbbbbbb\tcccccccccccc\n' > "$DM/nomodel/slots.tsv"
OUT=$(run_cadre "$DM" receipts "$DM/nomodel")
check "model: no column, no Model line" "! grep -q '^Model:' <<<\"\$OUT\""
# The dataset carries the column, before `source`.
OUT=$(run_cadre "$DM" dataset "$DM/dataset" 2>&1)
check "model: dataset header names the column" \
  "head -1 '$DM/dataset/slots.tsv' | grep -qP '\tharness_sha\tmodel\tsource\$'"
check "model: dataset row carries it"  "grep -qP '^m1\tmodeller\t.*\tmodel-alpha\trecorded\$' '$DM/dataset/slots.tsv'"
check "model: dataset pinned seat is empty" "grep -qP '^m1\tgood\t.*\t[0-9a-f]{12}\t\trecorded\$' '$DM/dataset/slots.tsv'"
# ★ receipts reads a dataset by its HEADER. The new one names `model`, so the
# split survives aggregation; a dataset written BEFORE this field had `source`
# in column 12, and reading that blindly would file `recorded` as a model.
OUT=$(run_cadre "$DM" receipts "$DM/dataset")
check "model: the dataset still shows the split" \
  "grep -q '^Model: seat modeller was served by 2 different model sets' <<<\"\$OUT\""
mkdir -p "$DM/olddataset"
printf 'panel\tslot\tfamily\tstatus\tbytes\tsecs\tprompt_bytes\tv\tprompt_sha\tadapter_sha\tharness_sha\tsource\n' > "$DM/olddataset/slots.tsv"
printf 'o1\tcodex:a\topenai\tok\t1024\t7\t2048\t2\taaaaaaaaaaaa\tbbbbbbbbbbbb\tcccccccccccc\trecorded\no2\tcodex:a\topenai\tok\t1024\t\t\t\t\t\t\treconstructed\n' >> "$DM/olddataset/slots.tsv"
OUT=$(run_cadre "$DM" receipts "$DM/olddataset")
check "model: an old dataset's source column is not a model" \
  "! grep -q '^Model:' <<<\"\$OUT\" && ! grep -q 'recorded\|reconstructed' <<<\"\$OUT\""

# The benchmark path writes the same field.
DMB=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DMB" modeller "$HITBOTH" "$HITBOTH"
cp "$DM/agents.d/modeller.sh" "$DMB/agents.d/"; cp "$DM/bin/modeller" "$DMB/bin/"
echo model-alpha > "$DM/served-model"
rm -f "$DMB/home/p1/$(slug modeller)-run1.md"
run_gaunt "$DMB" good,good2 modeller >/dev/null 2>&1 || true
check "model: the benchmark record carries it" \
  "grep -q '\"model\":\"model-alpha\"' '$DMB/home/p1/runs.jsonl'"

# ★ claudecr is the seat this exists for. The stub answers as the CLI does under
# --output-format json; the adapter must unwrap the review and declare every
# model in modelUsage -- high and xhigh dispatch subagents, so there can be more
# than one, and naming only the first would hide exactly that.
CJ=$(case_dir claudecr-json); cp "$ROOT/agents.d/claudecr.sh" "$ROOT/agents.d/claude.sh" "$CJ/agents.d/"
cat > "$CJ/bin/claude" <<S
#!/bin/sh
printf '%s\n' "\$@" > "$CJ/claude.argv"
printf '{"type":"result","subtype":"success","is_error":false,"result":"**blocking**\\\\nsrc/x.js:3 -- missing await\\\\nVerdict: blocking","modelUsage":{"claude-test-1":{"inputTokens":1},"claude-sub-2":{"inputTokens":1}}}\n'
S
chmod +x "$CJ/bin/claude"
CJM=$(mktemp -d)
OUT=$(CADRE_RUN_META="$CJM/state" CADRE_AGENTS_D="$CJ/agents.d" PATH="$CJ/bin:$PATH" \
  "$ROOT/bin/agentcall" claudecr -d /tmp -m ro -M low 2>&1 </dev/null); RC=$?
check "claudecr: asks for the JSON result"        "grep -qx -- '--output-format' '$CJ/claude.argv' && grep -qx json '$CJ/claude.argv'"
check "claudecr: unwraps the review text"         "grep -q '^src/x.js:3 -- missing await' <<<\"\$OUT\" && [ $RC -eq 0 ]"
check "claudecr: and none of the envelope"        "! grep -q 'modelUsage\|\"result\"' <<<\"\$OUT\""
check "claudecr: declares every served model"     "grep -qx 'model=claude-sub-2,claude-test-1' '$CJM/state'"
# ★ stderr comes FIRST, as it did under 2>&1: a diagnostic after the review
# would push the Verdict: line out of the classifier's tail window.
cat > "$CJ/bin/claude" <<'S'
#!/bin/sh
echo "some CLI warning" >&2
printf '{"type":"result","subtype":"success","is_error":false,"result":"**nit**\\nx.js:1 -- t\\nVerdict: no defects found","modelUsage":{"claude-test-1":{}}}\n'
S
OUT=$(CADRE_AGENTS_D="$CJ/agents.d" PATH="$CJ/bin:$PATH" \
  "$ROOT/bin/agentcall" claudecr -d /tmp -m ro -M low 2>&1 </dev/null); RC=$?
check "claudecr: stderr lands ahead of the review"  "[ \"\$(head -1 <<<\"\$OUT\")\" = 'some CLI warning' ]"
check "claudecr: and the verdict stays last"        "[ \"\$(tail -1 <<<\"\$OUT\")\" = 'Verdict: no defects found' ] && [ $RC -eq 0 ]"
# ★ An error object that exited 0 is still an error: its text must not be read
# as a review that found nothing.
cat > "$CJ/bin/claude" <<'S'
#!/bin/sh
printf '{"type":"result","subtype":"error_during_execution","is_error":true,"result":"Verdict: no defects found","modelUsage":{}}\n'
exit 0
S
OUT=$(CADRE_AGENTS_D="$CJ/agents.d" PATH="$CJ/bin:$PATH" \
  "$ROOT/bin/agentcall" claudecr -d /tmp -m ro -M low 2>&1 </dev/null); RC=$?
check "claudecr: an error object with exit 0 is nonzero" "[ $RC -ne 0 ] && grep -q 'no defects found' <<<\"\$OUT\""
# A clock kill with only stderr is NOT a partial review.
printf '#!/bin/sh\necho "still thinking" >&2\nexit 124\n' > "$CJ/bin/claude"
OUT=$(CADRE_AGENTS_D="$CJ/agents.d" PATH="$CJ/bin:$PATH" \
  "$ROOT/bin/agentcall" claudecr -d /tmp -m ro -M low 2>&1 </dev/null); RC=$?
check "claudecr: timeout with only stderr is DID NOT COMPLETE" "head -1 <<<\"\$OUT\" | grep -q '^DID NOT COMPLETE.*timeout with no output' && grep -q 'still thinking' <<<\"\$OUT\""
# An error object still carries its text, and the exit code still governs.
cat > "$CJ/bin/claude" <<'S'
#!/bin/sh
printf '{"type":"result","subtype":"error_during_execution","is_error":true,"result":"You have reached your Opus limit. Switch to another model to continue.","modelUsage":{}}\n'
exit 1
S
rm -f "$CJM/state"
OUT=$(CADRE_RUN_META="$CJM/state" CADRE_AGENTS_D="$CJ/agents.d" PATH="$CJ/bin:$PATH" \
  "$ROOT/bin/agentcall" claudecr -d /tmp -m ro -M low 2>&1 </dev/null); RC=$?
check "claudecr: an error object keeps its text"  "grep -q 'reached your Opus limit' <<<\"\$OUT\" && [ $RC -ne 0 ]"
check "claudecr: and an empty modelUsage declares nothing" "[ ! -e '$CJM/state' ]"
# Plain text (an older CLI, or no jq) passes through and leaves the field
# undetermined -- never defaulted from a setting.
printf '#!/bin/sh\necho "**nit**"\necho "x.js:1 -- t"\necho "Verdict: nit"\n' > "$CJ/bin/claude"
OUT=$(CADRE_RUN_META="$CJM/state" CADRE_AGENTS_D="$CJ/agents.d" PATH="$CJ/bin:$PATH" \
  "$ROOT/bin/agentcall" claudecr -d /tmp -m ro -M low 2>&1 </dev/null); RC=$?
check "claudecr: plain text still passes through" "grep -q '^x.js:1 -- t' <<<\"\$OUT\" && [ $RC -eq 0 ]"
check "claudecr: and the model stays undetermined" "[ ! -e '$CJM/state' ]"
rm -rf "$CJM"
# ★ cadre_model outside cadre is a no-op, like cadre_state.
STANDALONE=$(CADRE_AGENTS_D="$DM/agents.d" PATH="$DM/bin:$PATH" \
  "$ROOT/bin/agentcall" modeller -d "$DM/src" hi 2>&1)
check "model: cadre_model is a no-op outside cadre" \
  "grep -q 'a finding' <<<\"\$STANDALONE\" && ! grep -qi 'cadre_model\|CADRE_RUN_META' <<<\"\$STANDALONE\""

echo "== ★ #9: language on the run record, observational slice in the report =="
# Deterministic detection: count desc, then name asc; docs never count; EMPTY
# when nothing recognisable changed.
DLG=$(mktemp -d -p "$SANDBOX"); new_repo "$DLG/r"
LB=$(git -C "$DLG/r" rev-parse HEAD)
printf 'x\n' > "$DLG/r/a.py"; printf 'x\n' > "$DLG/r/b.py"; printf 'x\n' > "$DLG/r/c.js"
printf 'x\n' > "$DLG/r/d.md"; printf 'x\n' > "$DLG/r/e.md"; printf 'x\n' > "$DLG/r/f.md"
git -C "$DLG/r" add -A; git -C "$DLG/r" commit -qm langs
LANGF="bash -c 'source \"$ROOT/tests/lib/py-helpers.sh\"; detect_language \"\$1\" \"\$2\" HEAD' _"
check "lang: the dominant code language wins, docs do not count" \
  "[ \"\$($LANGF '$DLG/r' '$LB')\" = python ]"
git -C "$DLG/r" checkout -q "$LB" 2>/dev/null; git -C "$DLG/r" checkout -q -B tie
printf 'x\n' > "$DLG/r/x.rs"; printf 'x\n' > "$DLG/r/y.go"
git -C "$DLG/r" add -A; git -C "$DLG/r" commit -qm tie
check "lang: a tie resolves by name, the same way every time" \
  "[ \"\$($LANGF '$DLG/r' '$LB')\" = go ]"
git -C "$DLG/r" checkout -q "$LB" 2>/dev/null; git -C "$DLG/r" checkout -q -B docsonly
printf 'x\n' > "$DLG/r/README.md"; git -C "$DLG/r" add -A; git -C "$DLG/r" commit -qm docs
check "lang: nothing recognisable is EMPTY, not a guess" \
  "[ -z \"\$($LANGF '$DLG/r' '$LB')\" ]"
check "lang: no base is EMPTY too" "[ -z \"\$($LANGF '$DLG/r' '')\" ]"
# A name git would C-quote without -z: the extension must still be seen.
git -C "$DLG/r" checkout -q "$LB" 2>/dev/null; git -C "$DLG/r" checkout -q -B unicode
printf 'x\n' > "$DLG/r/café.py"; git -C "$DLG/r" add -A; git -C "$DLG/r" commit -qm unicode
check "lang: a non-ASCII filename still counts" "[ \"\$($LANGF '$DLG/r' '$LB')\" = python ]"

# The panel path stamps it on the manifest and on every record line.
DLP=$(case_dir langpanel)
git -C "$DLP/src" checkout -qb feature; echo more >> "$DLP/src/app.js"; git -C "$DLP/src" commit -qam feat
run_cadre "$DLP" review --roster good --synth none --base main --label lp "$DLP/src" >/dev/null
RLP="$DLP/state/reviews/lp"
check "lang: the manifest names it"            "grep -q '^language:  javascript$' '$RLP/manifest.txt'"
check "lang: the dispatch event carries it"    "grep '\"event\":\"dispatch\"' '$RLP/runs.jsonl' | grep -q '\"language\":\"javascript\"'"
check "lang: the complete event carries it"    "grep '\"event\":\"complete\"' '$RLP/runs.jsonl' | grep -q '\"language\":\"javascript\"'"

# The benchmark path: two passes in two languages, each with a real base so
# the checkout has a change to classify. The slice appears; a single-language
# sweep prints no slice at all.
# `finder`, not `terse`: terse deliberately returns no review, so a pass that
# actually runs it is unusable and lends nothing to the slice.
DL2=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DL2" finder "$HITBOTH" "$HITBOTH"
SLT=$(slug finder); JA=$(slug good); JB=$(slug good2)
echo change >> "$DL2/checkout/app.js"; git -C "$DL2/checkout" commit -qam change
S1=$(git -C "$DL2/checkout" rev-parse HEAD); B1=$(git -C "$DL2/checkout" rev-parse HEAD~1)
new_repo "$DL2/checkout2"; printf 'print(1)\n' > "$DL2/checkout2/main.py"
git -C "$DL2/checkout2" add -A; git -C "$DL2/checkout2" commit -qm py
S2=$(git -C "$DL2/checkout2" rev-parse HEAD); B2=$(git -C "$DL2/checkout2" rev-parse HEAD~1)
mkdir -p "$DL2/home/p2"
printf '%s\n' "$HITBOTH" > "$DL2/home/p2/$SLT-run1.by-$JA.grade.json"
printf '%s\n' "$HITBOTH" > "$DL2/home/p2/$SLT-run1.by-$JB.grade.json"
{ printf 'p1|%s|%s|%s|%s\n' "$S1" "$DL2/checkout" "$B1" "$DL2/home/k.md"
  printf 'p2|%s|%s|%s|%s\n' "$S2" "$DL2/checkout2" "$B2" "$DL2/home/k.md"
} > "$DL2/home/passes.conf"
rm -f "$DL2/home/p1/$SLT-run1.md"                 # make both passes actually run
run_gaunt_all "$DL2" good,good2 finder >/dev/null 2>&1 || true
RL2=$(ls "$DL2/home"/report-*.md | head -1)
check "lang: each pass names its language"     "grep -q 'Language: \`javascript\`' '$RL2' && grep -q 'Language: \`python\`' '$RL2'"
check "lang: the slice renders across two languages" "grep -q '^## By language (observational)' '$RL2'"
check "lang: one row per language, blocking items only" \
  "grep -qF '| \`javascript\` | 1 | 2 | 2 | 0 |' '$RL2' && grep -qF '| \`python\` | 1 | 2 | 2 | 0 |' '$RL2'"
check "lang: and it says what it is not"       "grep -q 'NOT a' '$RL2' && grep -q 'confounded' '$RL2'"
# A docs-only pass detects nothing, is said so, and is listed apart in the
# slice rather than folded into a language.
new_repo "$DL2/checkout3"; printf 'notes\n' > "$DL2/checkout3/NOTES.md"
git -C "$DL2/checkout3" add -A; git -C "$DL2/checkout3" commit -qm docs
S3=$(git -C "$DL2/checkout3" rev-parse HEAD); B3=$(git -C "$DL2/checkout3" rev-parse HEAD~1)
mkdir -p "$DL2/home/p3"
printf '%s\n' "$HITBOTH" > "$DL2/home/p3/$SLT-run1.by-$JA.grade.json"
printf '%s\n' "$HITBOTH" > "$DL2/home/p3/$SLT-run1.by-$JB.grade.json"
printf 'p3|%s|%s|%s|%s\n' "$S3" "$DL2/checkout3" "$B3" "$DL2/home/k.md" >> "$DL2/home/passes.conf"
run_gaunt_all "$DL2" good,good2 finder >/dev/null 2>&1 || true
RL2=$(ls -t "$DL2/home"/report-*.md | head -1)
check "lang: a docs-only change reads 'none detected'" "grep -q '^Language: none detected' '$RL2'"
check "lang: and is listed apart in the slice" "grep -qF '| none detected / not recorded | 1 | - | - | - |' '$RL2'"
# ★ The LAST completion decides. An older event naming a language must not
# outlive a newer one that recorded none.
printf '{"event":"complete","pass":"p3","seat":"finder","slug":"%s","run":1,"state":"ok","language":"javascript"}\n{"event":"complete","pass":"p3","seat":"finder","slug":"%s","run":1,"state":"ok","language":""}\n' "$SLT" "$SLT" > "$DL2/home/p3/runs.jsonl"
CADRE_HOME="$DL2/home" CADRE_WORK="$DL2/work" CADRE_AGENTS_D="$DL2/agents.d" CADRE_JUDGE=good,good2 PATH="$DL2/bin:$PATH" \
  "$ROOT/bin/cadre" grade finder 1 p3 >/dev/null 2>&1 || true
RL3=$(ls -t "$DL2/home"/report-*-only-p3-*.md | head -1)
check "lang: a stale earlier value is not resurrected" "grep -q '^Language: none detected' '$RL3' && ! grep -q 'Language: \`javascript\`' '$RL3'"
# Exactly ONE recorded language is not a split: no slice.
DL1=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DL1" finder "$HITBOTH" "$HITBOTH"
echo change >> "$DL1/checkout/app.js"; git -C "$DL1/checkout" commit -qam change
S4=$(git -C "$DL1/checkout" rev-parse HEAD); B4=$(git -C "$DL1/checkout" rev-parse HEAD~1)
printf 'p1|%s|%s|%s|%s\n' "$S4" "$DL1/checkout" "$B4" "$DL1/home/k.md" > "$DL1/home/passes.conf"
rm -f "$DL1/home/p1/$SLT-run1.md"
run_gaunt_all "$DL1" good,good2 finder >/dev/null 2>&1 || true
RL1=$(ls "$DL1/home"/report-*.md | head -1)
check "lang: one recorded language renders no slice" "grep -q 'Language: \`javascript\`' '$RL1' && ! grep -q 'By language' '$RL1'"
# And a pass with no record at all says so.
DL0=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$DL0" terse "$HITBOTH" "$HITBOTH"
run_gaunt "$DL0" good,good2 terse >/dev/null 2>&1 || true
RL0=$(ls "$DL0/home"/report-*.md | head -1)
check "lang: no record reads 'not recorded'"   "grep -q '^Language: not recorded' '$RL0'"

echo "== ★ per-run TMPDIR owned by agentcall (#85) =="
# Every adapter's bare mktemp (and agy's ${TMPDIR:-/tmp}) must land inside one
# dir that agentcall removes even on INT/TERM. Stub records the paths it
# created so the test knows what to look for without scanning /tmp.
TD=$(case_dir tmp85)
cat > "$TD/agents.d/tmp85.sh" <<A
run_tmp85() {
  local pf out
  pf=\$(mktemp); printf '%s' "\$prompt" > "\$pf"
  out=\$(mktemp); printf 'hello' > "\$out"
  printf '%s:%s:%s' "\$pf" "\$out" "\$TMPDIR" > "$TD/marker"
  cat "\$out"
  rm -f "\$pf" "\$out"
  return \${TMP85_RC:-0}
}
A
printf '#!/bin/sh\nexit 0\n' > "$TD/bin/tmp85"; chmod +x "$TD/bin/tmp85"
# normal 0: rc passes through and per-run dir is gone (which implies the files are too)
TMP85_RC=0
OUT=$(TMP85_RC=0 CADRE_AGENTS_D="$TD/agents.d" PATH="$TD/bin:$PATH" "$ROOT/bin/agentcall" tmp85 -d /tmp -m ro "hi" 2>&1); RC=$?
check "tmp85: normal rc 0 passes through" "[ $RC -eq 0 ]"
check "tmp85: normal per-run dir gone" "d=\$(cut -d: -f3 < '$TD/marker' 2>/dev/null); [ -n \"\$d\" ] && [ ! -d \"\$d\" ]"
check "tmp85: normal mktemp files gone" "IFS=: read pf out _ < '$TD/marker' 2>/dev/null; [ ! -e \"\$pf\" ] && [ ! -e \"\$out\" ]"
# normal nonzero: rc must not be masked by the cleanup
OUT=$(TMP85_RC=7 CADRE_AGENTS_D="$TD/agents.d" PATH="$TD/bin:$PATH" "$ROOT/bin/agentcall" tmp85 -d /tmp -m ro "hi" 2>&1); RC=$?
check "tmp85: nonzero rc passes through" "[ $RC -eq 7 ]"
check "tmp85: nonzero per-run dir gone" "d=\$(cut -d: -f3 < '$TD/marker' 2>/dev/null); [ -n \"\$d\" ] && [ ! -d \"\$d\" ]"
# agy's ${TMPDIR:-/tmp} lands inside the same per-run dir
cat > "$TD/agents.d/tmpagy.sh" <<A
run_tmpagy() {
  local pd
  pd=\$(mktemp -d "\${TMPDIR:-/tmp}/cadre-agy.XXXXXXXX") || { echo "no dir"; return 1; }
  printf '%s:%s' "\$pd" "\$TMPDIR" > "$TD/marker-agy"
  printf 'ok'
  rm -rf "\$pd"
}
A
printf '#!/bin/sh\nexit 0\n' > "$TD/bin/tmpagy"; chmod +x "$TD/bin/tmpagy"
OUT=$(CADRE_AGENTS_D="$TD/agents.d" PATH="$TD/bin:$PATH" "$ROOT/bin/agentcall" tmpagy -d /tmp -m ro "hi" 2>&1); RC=$?
check "tmp85: agy subdir inside per-run dir" "pd=\$(cut -d: -f1 < '$TD/marker-agy' 2>/dev/null); td=\$(cut -d: -f2 < '$TD/marker-agy' 2>/dev/null); case \"\$pd\" in \"\$td\"/*) true;; *) false;; esac"
check "tmp85: agy per-run dir gone" "td=\$(cut -d: -f2 < '$TD/marker-agy' 2>/dev/null); [ -n \"\$td\" ] && [ ! -d \"\$td\" ]"
# interrupted: stub sleeps after creating a file; TERM must exit 143 and the file must not remain
cat > "$TD/agents.d/sleep85.sh" <<A
run_sleep85() {
  local pf
  pf=\$(mktemp); printf 'secret' > "\$pf"
  printf '%s:%s' "\$pf" "\$TMPDIR" > "$TD/marker-sleep"
  sleep 10
  cat "\$pf"
  rm -f "\$pf"
}
A
printf '#!/bin/sh\nexit 0\n' > "$TD/bin/sleep85"; chmod +x "$TD/bin/sleep85"
rm -f "$TD/marker-sleep" "$TD/ac85_out" "$TD/ac85_rc" "$TD/ac85_pid"
( CADRE_AGENTS_D="$TD/agents.d" PATH="$TD/bin:$PATH" "$ROOT/bin/agentcall" sleep85 -d /tmp -m ro "hi" > $TD/ac85_out 2>&1 & echo $! > $TD/ac85_pid; wait $(cat $TD/ac85_pid); echo $? > $TD/ac85_rc ) &
# outer shell waits for the background job that issued wait; poll for pid file then send TERM
for i in 1 2 3 4 5 6 7 8 9 10; do [ -s $TD/ac85_pid ] && break; sleep 0.1; done
# give the stub time to create its file
for i in 1 2 3 4 5 6 7 8 9 10; do [ -s "$TD/marker-sleep" ] && break; sleep 0.1; done
if [ -s $TD/ac85_pid ]; then kill -TERM $(cat $TD/ac85_pid) 2>/dev/null || true; fi
# wait for the outer background to finish
wait 2>/dev/null; sleep 0.2
RC=$(cat $TD/ac85_rc 2>/dev/null || echo "?")
check "tmp85: TERM exits 143" "[ \"$RC\" = 143 ]"
check "tmp85: TERM per-run dir gone" "td=\$(cut -d: -f2 < '$TD/marker-sleep' 2>/dev/null); [ -n \"\$td\" ] && [ ! -d \"\$td\" ]"
check "tmp85: TERM mktemp file gone" "pf=\$(cut -d: -f1 < '$TD/marker-sleep' 2>/dev/null); [ -n \"\$pf\" ] && [ ! -e \"\$pf\" ]"


echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
