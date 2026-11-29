#!/usr/bin/env bash
# Dataset, provenance hashes, run records, seat health, settle ledger, lineage, xN rolls, and panel matrix.
set -uo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
. "$ROOT/tests/lib/smoke-helpers.sh"

echo "== ★ the run dataset =="
# ★ The record has to be written BEFORE the scratch files it is built from are
# deleted. It was not, for fourteen panels: status and timing lived only in
# .status-*/.log-*, both removed when the panel finished, so the moment a run
# ended the only surviving record of which reviewer failed and how long each
# took was the terminal scrollback. Those timings are gone and cannot be
# recovered -- the artifacts carry neither.
D=$(case_dir dataset); S="$D/src"
git -C "$S" checkout -qb feature
echo committed >> "$S/app.js"; git -C "$S" commit -qam feat
OUT=$(run_cadre "$D" review --roster good,dead --synth none \
        --base main --label ds1 "$S")
R="$D/state/reviews/ds1"
check "slots.tsv is written"        "[ -s '$R/slots.tsv' ]"
check "it survives the cleanup"     "[ ! -e '$R/.status-good' ]"
check "one row per roster seat"     "[ \$(wc -l < '$R/slots.tsv') -eq 2 ]"
check "a good seat is ok"           "grep -qP '\tgood\t.*\tok\t' '$R/slots.tsv'"
check "a dead seat is failed"       "grep -qP '\tdead\t.*\tfailed\t' '$R/slots.tsv'"
check "timing and prompt captured"  "grep -qP '\tok\t[0-9]+\t[0-9]+\t[1-9][0-9]*\t2\t' '$R/slots.tsv'"
# ★ CHANGED with #2, deliberately. A failed seat used to carry EMPTY secs, and
# not because anything decided it should: the old reconstruction grepped the
# console log for "in Ns", the failure line says "after Ns", the pattern missed,
# and the field came out blank. The seat WAS timed. `cadre receipts` sums this
# column as wall-time spend per family, and a seat that burned the clock and
# then failed cost exactly that much -- dropping it understated real spend.
# The empty-is-not-zero rule still holds where it is true; the seat that was
# never timed at all is asserted below.
check "failed seat keeps its prompt"  "grep -qP '\tfailed\t[0-9]+\t[0-9]*\t[1-9][0-9]*\t2\t' '$R/slots.tsv'"
check "failed seat's time is measured, not blank" \
  "grep -qP '\tfailed\t[0-9]+\t[0-9]+\t[1-9][0-9]*\t2\t' '$R/slots.tsv'"
check "report has receipt table"    "grep -qF '| seat | model | status | secs | prompt KB | review KB | est. tokens |' '$R/report.md'"
check "receipt caveat is explicit" "grep -qF '> Estimated as bytes/4 of what the harness sent and received. Hidden reasoning tokens are invisible from outside the CLI and are NOT in this number: a seat that thinks long and answers short costs more than its row shows. This is a relative-spend signal, not a bill.' '$R/report.md'"
# ★ A seat that produced NO artifact must still appear. Deriving rows from
# filenames instead of the roster would silently drop exactly the failure worth
# counting -- the panel would report three seats and the dataset two.
check "no seat vanishes"            "[ \$(cut -f2 '$R/slots.tsv' | sort -u | wc -l) -eq 2 ]"
# ★ ...and the report must not vanish one either. slots.tsv had this assertion
# and the Receipts table had none, so when the two briefly iterated different
# things -- the roster vs the record -- nothing caught it. One row per seat plus
# the totals line.
check "no seat vanishes from Receipts too" \
  "[ \$(sed -n '/^| seat |/,/^$/p' '$R/report.md' | grep -c '^| ') -eq 4 ]"
check "Receipts names the same seats as slots.tsv" \
  "grep -q '^| .good. |' '$R/report.md' && grep -q '^| .dead. |' '$R/report.md'"

# ---- input provenance on every row (#37) -------------------------------------
# ★ `prompt_bytes` is a SIZE. Two prompts that differ and happen to be the same
# length are one row in the record, and CADRE_PROMPT_FILE replaces the brief
# wholesale -- so the single input with the largest effect on a review was the
# one the record described least. Three content hashes close it: the rendered
# prompt, the adapter that ran, and the harness that dispatched.
check "row carries a prompt hash"   "grep -qP '\tok\t[0-9]+\t[0-9]+\t[1-9][0-9]*\t2\t[0-9a-f]{12}\t' '$R/slots.tsv'"
check "row carries an adapter hash" "[ \$(cut -f10 '$R/slots.tsv' | grep -cE '^[0-9a-f]{12}\$') -eq 2 ]"
check "row carries a harness hash"  "[ \$(cut -f11 '$R/slots.tsv' | grep -cE '^[0-9a-f]{12}\$') -eq 2 ]"
# One panel dispatches one prompt from one harness, so those two columns have to
# agree across seats. If they ever do not, the panel is not the comparison it
# says it is, and that is the whole reason the fields exist.
check "one prompt hash for the panel"  "[ \$(cut -f9  '$R/slots.tsv' | sort -u | wc -l) -eq 1 ]"
check "one harness hash for the panel" "[ \$(cut -f11 '$R/slots.tsv' | sort -u | wc -l) -eq 1 ]"
# ★ ...and the adapter column must NOT agree. Two different adapter files
# produced these two rows; a hash that collapses them is hashing something else,
# which is the failure a size-based field already had.
check "adapter hash is per adapter"    "[ \$(cut -f10 '$R/slots.tsv' | sort -u | wc -l) -eq 2 ]"
check "manifest names the harness too" "grep -qE '^harness:   [0-9a-f]{12}\$' '$R/manifest.txt'"
check "the record carries the hashes"  "grep -qE '\"harness_sha\":\"[0-9a-f]{12}\"' '$R/runs.jsonl'"
check "and the schema version"         "grep -q '\"v\":2' '$R/runs.jsonl'"

# ---- record writer/reader units (#2) ----------------------------------------
# ★ Hand-rolled JSON, so the escaping is the risk. Every one of these is a way a
# single malformed line silently becomes a wrong FIELD rather than a parse
# error -- which is worse than the prose-grepping it replaced, because a wrong
# field looks measured.
# ---- content_sha unit (#37) --------------------------------------------------
CS=$(mktemp -d -p "$SANDBOX")
printf 'alpha' > "$CS/a"; printf 'beta' > "$CS/b"
check "sha: same bytes, same hash"   "[ \"\$(content_sha '$CS/a')\" = \"\$(content_sha '$CS/a')\" ]"
check "sha: different bytes differ"  "[ \"\$(content_sha '$CS/a')\" != \"\$(content_sha '$CS/b')\" ]"
check "sha: it is 12 hex chars"      "printf '%s' \"\$(content_sha '$CS/a')\" | grep -qE '^[0-9a-f]{12}\$'"
# ★ Order is part of the identity, which is why harness_sha sorts its file list:
# find's order is filesystem-dependent, so an unsorted input would hash the same
# tree differently on two machines and manufacture a harness split.
check "sha: order changes the hash"  "[ \"\$(content_sha '$CS/a' '$CS/b')\" != \"\$(content_sha '$CS/b' '$CS/a')\" ]"
# ★ EMPTY, never a hash of whichever inputs happened to exist. A partial-set
# hash compares EQUAL to another run that lost the same file for an unrelated
# reason, so it reads as agreement where there is none.
check "sha: a missing input is EMPTY" "[ -z \"\$(content_sha '$CS/a' '$CS/nope')\" ]"
check "sha: no input at all is EMPTY" "[ -z \"\$(content_sha)\" ]"
# ★ The worst shape this function can produce is not a missing value, it is a
# CONFIDENT one. The first cut piped `cat -- "$@"` into sha256sum: cat printed
# "Permission denied" to stderr, the pipe exited 0, and the digest of NOTHING
# came back -- e3b0c44298fc, which is STABLE, so two runs that both failed to
# read an input compared EQUAL. Every happy-path check above passed while that
# held; a second-opinion reviewer found it.
printf 'secret' > "$CS/locked"; chmod 000 "$CS/locked"
check "sha: an unreadable input is EMPTY" "[ -z \"\$(content_sha '$CS/locked' 2>/dev/null)\" ]"
check "sha: never the digest of nothing"  "! content_sha '$CS/locked' 2>/dev/null | grep -q e3b0c44298fc"
check "sha: a directory is EMPTY"         "[ -z \"\$(content_sha '$CS' 2>/dev/null)\" ]"
chmod 644 "$CS/locked"
# ★ Concatenating raw bytes has no field boundary, so '#a' + 'x=1' and '#' +
# 'ax=1' are both '#ax=1' and hash IDENTICALLY -- two adapter sets that source
# to different code, reported as one input. Hashing the per-file digests gives
# every file a fixed-width block that cannot run into its neighbour.
printf '#a' > "$CS/c1"; printf 'x=1' > "$CS/c2"; printf '#' > "$CS/c3"; printf 'ax=1' > "$CS/c4"
check "sha: file boundaries are kept" \
  "[ \"\$(content_sha '$CS/c1' '$CS/c2')\" != \"\$(content_sha '$CS/c3' '$CS/c4')\" ]"

# ---- what the harness hash covers (#37) --------------------------------------
# ★ bin/agentcall is what spawns the CLI and decides whether the brief arrives
# on stdin or in argv. Left out of the set, an agentcall edit changes what every
# seat receives while prompt_sha, adapter_sha and harness_sha all hold still.
check "harness: agentcall is hashed"     "printf '%s\n' \"\${HARNESS_FILES[@]}\" | grep -qx 'bin/agentcall'"
# ★ ...and bin/cadre is deliberately NOT. It is the driver -- argument parsing,
# the report, receipts -- and folding it in would invalidate every stored
# comparison on any CLI edit. A field whose whole job is to be believed when it
# fires must not fire on that.
check "harness: bin/cadre is left out"   "! printf '%s\n' \"\${HARNESS_FILES[@]}\" | grep -qx 'bin/cadre'"
check "harness: every named file exists" "for f in \"\${HARNESS_FILES[@]}\"; do [ -f '$ROOT'/\$f ] || exit 1; done"

# ---- the adapter namespace, not just the adapter file (#37) ------------------
# ★ agentcall sources EVERY *.sh in both dirs into ONE namespace, so a foreign
# `zzz.sh` defining run_<agent>() replaces the shipped function while
# <agent>.sh is byte-identical: a different reviewer behind an unchanged hash.
# The per-adapter check further up passed the entire time this was live.
AD=$(mktemp -d -p "$SANDBOX"); mkdir -p "$AD/agents.d"
printf 'run_probe() { echo shipped; }\n' > "$AD/agents.d/probe.sh"
ASHA_BASE=$(CADRE_ROOT="$ROOT" CADRE_AGENTS_D="$AD/agents.d" adapter_sha probe)
printf 'run_probe() { echo hijacked; }\n' > "$AD/agents.d/zzz.sh"
ASHA_HIJ=$(CADRE_ROOT="$ROOT" CADRE_AGENTS_D="$AD/agents.d" adapter_sha probe)
check "adapter hash sees a foreign override" "[ -n '$ASHA_BASE' ] && [ '$ASHA_BASE' != '$ASHA_HIJ' ]"
# ★ ...and stays put for an adapter that cannot touch this seat. Hashing the
# whole directory would close the hole above and break this, which is why
# membership is "mentions _<agent>(" rather than "is in agents.d".
printf 'run_other() { echo unrelated; }\n' > "$AD/agents.d/zzz.sh"
ASHA_OTHER=$(CADRE_ROOT="$ROOT" CADRE_AGENTS_D="$AD/agents.d" adapter_sha probe)
check "and ignores an unrelated adapter"     "[ '$ASHA_BASE' = '$ASHA_OTHER' ]"

RJ=$(mktemp -d -p "$SANDBOX"); RL="$RJ/runs.jsonl"
record_event "$RL" event=complete seat='codex:gpt-5.5' "secs#=12" "rc#=0"
check "rec: seat with a colon survives" \
  "[ \"\$(record_rows '$RL' complete seat)\" = 'codex:gpt-5.5' ]"
check "rec: numeric field is bare"    "grep -q '\"secs\":12' '$RL'"
check "rec: string field is quoted"   "grep -q '\"seat\":\"codex:gpt-5.5\"' '$RL'"

# ★ EMPTY NUMBER is null; EMPTY STRING stays "". This is the distinction that
# made it JSONL, and collapsing the two is the bug the format was chosen to
# prevent -- an unmeasured second and a measured zero are not the same fact.
: > "$RL"; record_event "$RL" event=complete seat=x "secs#=" note=
check "rec: unmeasured number is null" "grep -q '\"secs\":null' '$RL'"
check "rec: empty string stays a string" "grep -q '\"note\":\"\"' '$RL'"
check "rec: reader gives EMPTY for null" \
  "[ -z \"\$(record_rows '$RL' complete secs)\" ]"
check "rec: reader never prints the word null" \
  "! record_rows '$RL' complete secs | grep -q null"

# ★ A quote or a backslash in a value must not end the string early or escape
# the closing quote. Backslash has to be escaped BEFORE the quote, or the escape
# this adds is itself re-escaped.
: > "$RL"; record_event "$RL" event=complete seat='a"b\c' "secs#=3"
check "rec: quote and backslash escaped" 'grep -q "\\\\\"b\\\\\\\\c" '"'$RL'"
check "rec: and read back verbatim" \
  "[ \"\$(record_rows '$RL' complete seat)\" = 'a\"b\\c' ]"
check "rec: a later field still parses" \
  "[ \"\$(record_rows '$RL' complete secs)\" = 3 ]"

# ★ One event is one LINE. A newline inside a value would split the record into
# two malformed ones, so control characters are dropped rather than encoded.
: > "$RL"; record_event "$RL" event=complete seat="$(printf 'a\nb')" "secs#=1"
check "rec: newline cannot split a record" "[ \$(wc -l < '$RL') -eq 1 ]"
check "rec: the value is still readable"   "[ \"\$(record_rows '$RL' complete seat)\" = ab ]"

# The reader filters by event and returns fields in the order asked, so a
# renderer's column order is its own business.
: > "$RL"
record_event "$RL" event=dispatch seat=one
record_event "$RL" event=complete seat=two "secs#=9"
check "rec: filters by event"       "[ \"\$(record_rows '$RL' dispatch seat)\" = one ]"
check "rec: keys come back in order" \
  "[ \"\$(record_rows '$RL' complete secs seat)\" = \"\$(printf '9\ttwo')\" ]"
check "rec: a missing key is EMPTY, not an error" \
  "[ \"\$(record_rows '$RL' dispatch nosuchkey)\" = '' ]"
check "rec: an absent log is not an error" \
  "record_rows '$RJ/nope.jsonl' complete seat; [ \$? -eq 0 ]"

# ---- the per-run record (#2) ------------------------------------------------
# ★ The record is the SOURCE now; slots.tsv and the Receipts table are two
# renderings of it. These check the source exists, survives, and carries the
# fields as fields -- the state above was recovered by grepping prose.
check "record is written"           "[ -s '$R/runs.jsonl' ]"
# ★ The cleanup line wipes .log-*, .status-* and .len-*. The record's NAME is
# what keeps it out of that glob, so this asserts the name as much as the file.
check "record survives the cleanup" "[ -s '$R/runs.jsonl' ] && [ ! -e '$R/.log-good' ]"
check "record has one dispatch per seat" \
  "[ \$(grep -c '\"event\":\"dispatch\"' '$R/runs.jsonl') -eq 2 ]"
check "record has one completion per seat" \
  "[ \$(grep -c '\"event\":\"complete\"' '$R/runs.jsonl') -eq 2 ]"
check "dispatch precedes completion" \
  "[ \$(grep -n '\"event\":\"dispatch\"' '$R/runs.jsonl' | head -1 | cut -d: -f1) -lt \$(grep -n '\"event\":\"complete\"' '$R/runs.jsonl' | tail -1 | cut -d: -f1) ]"
# State is a FIELD. This is the line that would have had to be a marker grep.
check "state is a field, not a grep"  "grep -q '\"state\":\"ok\"' '$R/runs.jsonl'"
check "and the failure is one too"    "grep -q '\"state\":\"failed\"' '$R/runs.jsonl'"
# ★ Numbers are JSON numbers, not strings. A quoted \"secs\":\"12\" would still
# render fine in slots.tsv and quietly break any consumer that does arithmetic.
check "secs is a number"            "grep -qE '\"secs\":[0-9]+' '$R/runs.jsonl'"
check "bytes is a number"           "grep -qE '\"bytes\":[0-9]+' '$R/runs.jsonl'"
# The reader round-trips: what slots.tsv shows is what the record holds.
RECSTATE=$(record_rows "$R/runs.jsonl" complete seat state | awk -F'\t' '$1=="good"{print $2}')
check "reader returns the good state" "[ '$RECSTATE' = ok ]"
check "renderer agrees with the record" \
  "grep -qP '\tgood\t.*\t$RECSTATE\t' '$R/slots.tsv'"

# ★ THE test for an append-only record, and the one that fails by construction
# against a record assembled at the end: kill a panel mid-flight and the log
# still names every seat it dispatched. Fourteen panels' timings were lost to
# scratch files deleted at panel end, and this is the shape that stops the
# fifteenth from joining them. Two slow seats under --jobs 2 so both are in
# flight when the clock cuts them off.
DK=$(case_dir killpanel); SK="$DK/src"
git -C "$SK" checkout -qb feature
echo committed >> "$SK/app.js"; git -C "$SK" commit -qam feat
timeout 6 env CADRE_HOME="$DK/state" CADRE_WORK="$DK/work" CADRE_AGENTS_D="$DK/agents.d" \
  PATH="$DK/bin:$PATH" "$ROOT/bin/cadre" review --roster slow,slow2 --jobs 2 \
  --synth none --base main --label kp "$SK" >/dev/null 2>&1 || true
RK="$DK/state/reviews/kp"
check "killed panel still left a record"  "[ -s '$RK/runs.jsonl' ]"
check "it names every seat dispatched"    "[ \$(grep -c '\"event\":\"dispatch\"' '$RK/runs.jsonl') -eq 2 ]"
# ★ The other half, and the one that makes the first half mean something: no
# seat claims a completion it never reached. A record that guessed at the
# missing rows would be worse than no record.
check "no seat claims a completion"       "! grep -q '\"event\":\"complete\"' '$RK/runs.jsonl'"
# The panel never got to its own cleanup, so the proof is that the record does
# not depend on that cleanup having run.
check "and slots.tsv was never written"   "[ ! -s '$RK/slots.tsv' ]"

# The aggregator reads both shapes: rows recorded live, and older panels
# rebuilt from artifacts. A reconstructed row has no timing, and that field
# must stay EMPTY -- a zero would average like a real measurement.
rm -f "$R/slots.tsv"
OUT=$(run_cadre "$D" dataset "$D/dataset" 2>&1)
check "aggregate walks the reviews" "[ -s '$D/dataset/slots.tsv' ]"
check "it reconstructs the panel"   "grep -q reconstructed '$D/dataset/slots.tsv'"
check "unknown measures stay empty" "grep -qP '\t[0-9]+\t\t\t\t\t\t\t\treconstructed\$' '$D/dataset/slots.tsv'"
# ★ Explicitly: NOT zeroes. A reconstructed row has neither measurement, and
# writing 0 would average like a real value and drag every mean toward the floor.
check "never a fabricated sec zero" "! grep -qP '\t0\t\treconstructed\$' '$D/dataset/slots.tsv'"
check "never a prompt-byte zero"     "! grep -qP '\t\t0\treconstructed\$' '$D/dataset/slots.tsv'"
check "panels.tsv carries a diff_id" "grep -qP 'ds1\t[0-9a-f]{8}\.\.[0-9a-f]{8}' '$D/dataset/panels.tsv'"
check "and counts the seats"        "grep -qP 'ds1\t\S+\t2\t1\t0\t0\t1\t' '$D/dataset/panels.tsv'"

# Recorded skipped rows survive as rows, but cannot pad panels.tsv's seats.
mkdir -p "$D/state/reviews/ds-skip"
printf 'ds-skip\tgood\tstub-good\tok\t100\t1\t100\nds-skip\tgood2\tstub-good2\tskipped\t0\t\t0\n' > "$D/state/reviews/ds-skip/slots.tsv"
printf 'base-tree: aaaaaaaa11111111\nreviewed-tree: bbbbbbbb22222222\n' > "$D/state/reviews/ds-skip/manifest.txt"
OUT=$(run_cadre "$D" dataset "$D/dataset" 2>&1)
check "aggregate keeps skipped slot row" "grep -qP 'ds-skip\tgood2\t.*\tskipped\t0\t\t0\t\t\t\t\t\trecorded\$' '$D/dataset/slots.tsv'"
check "aggregate excludes skip from seats" "grep -qP 'ds-skip\t\S+\t1\t1\t0\t0\t0\t' '$D/dataset/panels.tsv'"

RF="$D/receipt-fixtures"
mkdir -p "$RF/live" "$RF/old"
printf 'r1\tcodex:a\topenai\tok\t1024\t7\t2048\nr1\tcodex:b\topenai\tfailed\t512\t3\t1024\nr1\tcodex:c\topenai\tskipped\t0\t\t0\nr2\tclaude\tanthropic\tdegraded\t256\t2\t256\n' > "$RF/live/slots.tsv"
OUT=$(run_cadre "$D" receipts "$RF/live")
check "receipts prints a family row" "awk '\$1 == \"openai\" { found=1 } END { exit !found }' <<<\"\$OUT\""
check "receipt totals add up"        "awk '\$1 == \"openai\" && \$2 == 1 && \$3 == 3 && \$4 == 1 && \$5 == 0 && \$6 == 0 && \$7 == 1 && \$8 == 1 && \$9 == 10 && \$10 == 3.0 && \$11 == 1.5 && \$12 == 1152 { found=1 } END { exit !found }' <<<\"\$OUT\""
check "receipt skip is not failed"   "awk '\$1 == \"openai\" && \$7 == 1 && \$8 == 1 { found=1 } END { exit !found }' <<<\"\$OUT\""
check "families sort by est tokens"  "[ \"\$(sed -n '2p' <<<\"\$OUT\" | awk '{print \$1}')\" = openai ]"
printf 'oldrun\tlegacy\tlegacy\tok\t400\t5\n' > "$RF/old/slots.tsv"
OUT=$(run_cadre "$D" receipts "$RF/old" 2>&1); RC=$?
check "old receipts do not crash"    "[ '$RC' -eq 0 ]"
check "old prompt spend is named"    "grep -q '1 rows predate prompt-byte capture; their prompt spend is not counted.' <<<\"\$OUT\""

# ★ #20: ONE family, TWO slots.tsv schemas. `secs` changed meaning for a failed
# seat -- it used to be blank, it is now the measured seconds -- and neither
# value is wrong, so the per-schema totals are not wrong either. A single total
# over both is the thing nobody can interpret. Nothing is dropped: the rows are
# listed separately, which is both the refusal to average and the notice.
mkdir -p "$RF/mixed"
printf 'r1\tcodex:a\topenai\tok\t1024\t7\t2048\n' > "$RF/mixed/slots.tsv"
printf 'r2\tcodex:a\topenai\tok\t1024\t9\t2048\t2\tdeadbeefcafe\taaaaaaaaaaaa\tbbbbbbbbbbbb\n' >> "$RF/mixed/slots.tsv"
OUT=$(run_cadre "$D" receipts "$RF/mixed")
check "mixed: one row per schema"    "[ \$(awk '\$1 == \"openai\"' <<<\"\$OUT\" | wc -l) -eq 2 ]"
check "mixed: nothing is dropped"    "[ \$(awk '\$1 == \"openai\" { n += \$3 } END { print n+0 }' <<<\"\$OUT\") -eq 2 ]"
# The number this whole issue exists to prevent: 7 + 9 printed as one SECS cell.
check "mixed: the two secs never merge" "! awk '\$1 == \"openai\" && \$9 == 16 { f=1 } END { exit !f }' <<<\"\$OUT\""
check "mixed: an old row says unknown"  "awk '\$1 == \"openai\" && \$13 == \"?\" { f=1 } END { exit !f }' <<<\"\$OUT\""
check "mixed: a new row names its schema" "awk '\$1 == \"openai\" && \$13 == 2 { f=1 } END { exit !f }' <<<\"\$OUT\""
check "mixed: the boundary is said out loud" "grep -q 'Those rows are NOT comparable' <<<\"\$OUT\""
check "mixed: pre-#19 panels still read"     "awk '\$1 == \"openai\" && \$13 == \"?\" && \$9 == 7 { f=1 } END { exit !f }' <<<\"\$OUT\""
check "mixed: an unhashed row is counted"    "grep -q 'Harness: 1 row(s) name none' <<<\"\$OUT\""

# ★ #37: a comparison spanning two harnesses is not like-for-like, and the
# AGREEMENT case prints too. An absent warning is indistinguishable from a check
# that never ran, and this line is the only place harness identity surfaces.
mkdir -p "$RF/harness"
printf 'r1\tc\topenai\tok\t10\t1\t10\t2\tpppppppppppp\taaaaaaaaaaaa\t111111111111\n' > "$RF/harness/slots.tsv"
printf 'r2\tc\topenai\tok\t10\t1\t10\t2\tpppppppppppp\taaaaaaaaaaaa\t222222222222\n' >> "$RF/harness/slots.tsv"
OUT=$(run_cadre "$D" receipts "$RF/harness")
check "harness: a split is called out" "grep -q 'span 2 versions' <<<\"\$OUT\""
check "harness: both are named"        "grep -q '111111111111, 222222222222' <<<\"\$OUT\""
printf 'r3\tc\topenai\tok\t10\t1\t10\t2\tpppppppppppp\taaaaaaaaaaaa\t111111111111\n' > "$RF/harness/slots.tsv"
OUT=$(run_cadre "$D" receipts "$RF/harness")
check "harness: agreement is stated"   "grep -q 'every row ran against 111111111111' <<<\"\$OUT\""

# ★ receipts takes ANY directory, and a stale `cadre dataset` output dir is a
# directory. The dataset written by the old lib/aggregate.sh puts `source` in
# column 8 -- exactly where the schema version now lives -- so `recorded` and
# `reconstructed` came back as two schema NAMES and split every family in the
# table. Column 8 is a version only when it reads as one.
mkdir -p "$RF/olddataset"
printf 'panel\tslot\tfamily\tstatus\tbytes\tsecs\tprompt_bytes\tsource\n' > "$RF/olddataset/slots.tsv"
printf 'p1\tc\topenai\tok\t100\t2\t200\trecorded\n' >> "$RF/olddataset/slots.tsv"
printf 'p2\tc\topenai\tok\t100\t\t\treconstructed\n' >> "$RF/olddataset/slots.tsv"
OUT=$(run_cadre "$D" receipts "$RF/olddataset")
check "olddata: one row, not one per source"  "[ \$(awk '\$1 == \"openai\"' <<<\"\$OUT\" | wc -l) -eq 1 ]"
check "olddata: the schema reads unknown"     "awk '\$1 == \"openai\" && \$13 == \"?\" { f=1 } END { exit !f }' <<<\"\$OUT\""
check "olddata: a source word is never a schema" "! awk '\$13 == \"recorded\" || \$13 == \"reconstructed\" { f=1 } END { exit !f }' <<<\"\$OUT\""
check "olddata: both rows still counted"      "awk '\$1 == \"openai\" && \$3 == 2 { f=1 } END { exit !f }' <<<\"\$OUT\""

echo "== ★ seat health ledger =="
# ★ #76. `cadre receipts` reads the record forward, into spend by family. This
# reads it BACK, as a verdict on one seat across the panels it sat in, which is
# a question nothing in cadre could answer before.
#
# Every case below is a way the rate can lie. The two that matter most:
# a SKIPPED panel is not a failure (the seat never ran), and fewer than three
# panels is not a clean bill (one bad panel out of two is 50% and means nothing).
SD=$(case_dir seats)
ev() {  # ev <file> <panel-or-pass> <seat> <state> <secs> <ts> [event] [run]
  local f="$1" unit="$2" seat="$3" st="$4" secs="$5" ts="$6" evn="${7:-complete}" run="${8:-}"
  mkdir -p "$(dirname "$f")"
  if [ -n "$run" ]; then
    printf '{"event":"%s","pass":"%s","run":%s,"seat":"%s","family":"acme","slug":"%s","state":"%s","secs":%s,"ts":%s}\n' \
      "$evn" "$unit" "$run" "$seat" "$seat" "$st" "${secs:-null}" "$ts" >> "$f"
  else
    printf '{"event":"%s","panel":"%s","seat":"%s","family":"acme","slug":"%s","state":"%s","secs":%s,"ts":%s}\n' \
      "$evn" "$unit" "$seat" "$seat" "$st" "${secs:-null}" "$ts" >> "$f"
  fi
}
SR="$SD/state/reviews"

# flaky: 2 ok of 3. steady: 3 ok of 3, fast. Both get a real verdict at n=3.
for i in 1 2 3; do
  ev "$SR/p$i/runs.jsonl" "p$i" steady ok 10 "$((1000 + i))"
done
ev "$SR/p1/runs.jsonl" p1 flaky ok     10 1001
ev "$SR/p2/runs.jsonl" p2 flaky failed 4  1002
ev "$SR/p3/runs.jsonl" p3 flaky ok     10 1003
OUT=$(run_cadre "$SD" seats "$SR")
check "seats: a healthy seat reads ok"   "awk '\$1 == \"steady\" && \$3 == 3 && \$12 == \"ok\" { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: 2 of 3 is UNRELIABLE"      "awk '\$1 == \"flaky\" && \$12 == \"UNRELIABLE\" { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: the failure is not hidden" "awk '\$1 == \"flaky\" && \$7 == 1 && \$4 == 2 { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: worst seat sorts first"    "[ \"\$(awk 'NR == 2 { print \$1 }' <<<\"\$OUT\")\" = flaky ]"
check "seats: the thresholds are stated" "grep -q 'ok on under 80% of the panels it ran in' <<<\"\$OUT\""

# ★ THE one that must never regress. A gated seat or one whose usage window was
# closed (#61) never ran. Counting an absence against it is the same
# silence-read-as-dissent error the synthesis denominators exist to prevent:
# 3 ok + 2 skipped is 100%, not 60%, and it is not UNRELIABLE.
SK="$SD/skipstate/reviews"
for i in 1 2 3; do ev "$SK/p$i/runs.jsonl" "p$i" gated ok 10 "$((2000 + i))"; done
ev "$SK/p4/runs.jsonl" p4 gated skipped "" 2004
ev "$SK/p5/runs.jsonl" p5 gated skipped "" 2005
OUT=$(run_cadre "$SD" seats --all "$SK")
check "seats: skip is not in the numerator"   "awk '\$1 == \"gated\" && \$9 == \"100%\" { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: skip is not in the denominator" "awk '\$1 == \"gated\" && \$3 == 5 && \$4 == 3 && \$8 == 2 { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: a skipped seat is not UNRELIABLE" "! awk '\$12 == \"UNRELIABLE\" { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: the exclusion is said out loud" "grep -q 'skipped panel(s) are in SKIP and in no rate' <<<\"\$OUT\""
# Every panel skipped it: NEVER RAN, which is not the same fact as 0% and must
# not read as one.
ev "$SK/p1/runs.jsonl" p1 shelved skipped "" 2001
ev "$SK/p2/runs.jsonl" p2 shelved skipped "" 2002
ev "$SK/p3/runs.jsonl" p3 shelved skipped "" 2003
OUT=$(run_cadre "$SD" seats --all "$SK")
check "seats: never-ran is its own state" "awk '\$1 == \"shelved\" && \$0 ~ /NEVER RAN/ { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: never-ran has no rate"      "awk '\$1 == \"shelved\" && \$9 == \"-\" { f=1 } END { exit !f }' <<<\"\$OUT\""

# ★ Under three panels there is no verdict, and the health column must SAY so.
# A blank there would be read as health -- the same false-green shape as a
# reviewer that produced nothing being counted as a clean review.
TN="$SD/thin/reviews"
ev "$TN/p1/runs.jsonl" p1 newbie failed 3 3001
ev "$TN/p2/runs.jsonl" p2 newbie failed 3 3002
OUT=$(run_cadre "$SD" seats "$TN")
check "seats: 2 panels is not a verdict"  "awk '\$1 == \"newbie\" && \$0 ~ /NOT ENOUGH DATA, 2 panels/ { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: 0% alone is not UNRELIABLE" "! awk '\$12 == \"UNRELIABLE\" { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: the no-verdict case prints" "grep -q 'nothing here is a verdict' <<<\"\$OUT\""

# TOO SLOW is about the panels it SUCCEEDED in: a fast failure must not pull the
# mean down and clear a slow seat, and an unmeasured secs must stay out of it
# rather than enter as a zero.
SL="$SD/slow/reviews"
ev "$SL/p1/runs.jsonl" p1 plodder ok     300 4001
ev "$SL/p2/runs.jsonl" p2 plodder ok     300 4002
ev "$SL/p3/runs.jsonl" p3 plodder ok     300 4003
ev "$SL/p4/runs.jsonl" p4 plodder failed 1   4004
ev "$SL/p1/runs.jsonl" p1 untimed ok     ""  4001
ev "$SL/p2/runs.jsonl" p2 untimed ok     ""  4002
ev "$SL/p3/runs.jsonl" p3 untimed ok     ""  4003
OUT=$(run_cadre "$SD" seats --all "$SL")
check "seats: a slow seat is TOO SLOW"     "awk '\$1 == \"plodder\" && \$0 ~ /TOO SLOW/ { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: the mean skips the failure"  "awk '\$1 == \"plodder\" && \$10 == 300 { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: unmeasured secs is not zero" "awk '\$1 == \"untimed\" && \$10 == \"?\" { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: an untimed seat is not slow" "! awk '\$1 == \"untimed\" && \$0 ~ /TOO SLOW/ { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: slow reads the cause line"   "grep -q 'read the cause before swapping' <<<\"\$OUT\""

# ★ A ROLL (#47) is a part of a seat, not a seat. It emits roll_complete for
# exactly that reason, and counting rolls here would let a seat repeated x3
# outvote one that ran once.
RL="$SD/rolls/reviews"
ev "$RL/p1/runs.jsonl" p1 repeater ok         10 5001
ev "$RL/p1/runs.jsonl" p1 repeater failed     10 5001 roll_complete
ev "$RL/p1/runs.jsonl" p1 repeater failed     10 5001 roll_complete
OUT=$(run_cadre "$SD" seats --all "$RL")
check "seats: rolls are not panels" "awk '\$1 == \"repeater\" && \$3 == 1 && \$4 == 1 { f=1 } END { exit !f }' <<<\"\$OUT\""

# A graded pass names itself `pass` + `run` and carries no `panel`. Run 2 is a
# second observation of the seat, not a second row about the first.
PS="$SD/passes/wow-x"
ev "$PS/runs.jsonl" wow-x candidate ok     10 6001 complete 1
ev "$PS/runs.jsonl" wow-x candidate failed 10 6002 complete 2
OUT=$(run_cadre "$SD" seats --all "$SD/passes")
check "seats: pass runs are separate panels" "awk '\$1 == \"candidate\" && \$3 == 2 && \$4 == 1 && \$7 == 1 { f=1 } END { exit !f }' <<<\"\$OUT\""

# --force re-measures a label and appends a SECOND completion for the same seat
# in the same panel. That is one panel seen twice; the later row stands.
DU="$SD/dupe/reviews"
ev "$DU/p1/runs.jsonl" p1 remeasured failed 5  7001
ev "$DU/p1/runs.jsonl" p1 remeasured ok     11 7002
OUT=$(run_cadre "$SD" seats --all "$DU")
check "seats: a re-measured panel is one panel" "awk '\$1 == \"remeasured\" && \$3 == 1 { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: the later row stands"             "awk '\$1 == \"remeasured\" && \$4 == 1 && \$7 == 0 { f=1 } END { exit !f }' <<<\"\$OUT\""

# --last reads the RECENT window, ordered by ts. A seat that was broken and is
# fixed must be able to stop reading UNRELIABLE.
WN="$SD/window/reviews"
ev "$WN/p1/runs.jsonl" p1 recovered failed 5 8001
ev "$WN/p2/runs.jsonl" p2 recovered failed 5 8002
ev "$WN/p3/runs.jsonl" p3 recovered ok     5 8003
ev "$WN/p4/runs.jsonl" p4 recovered ok     5 8004
ev "$WN/p5/runs.jsonl" p5 recovered ok     5 8005
OUT=$(run_cadre "$SD" seats --all "$WN")
check "seats: the whole record still reads UNRELIABLE" "awk '\$1 == \"recovered\" && \$0 ~ /UNRELIABLE/ { f=1 } END { exit !f }' <<<\"\$OUT\""
OUT=$(run_cadre "$SD" seats --last 3 "$WN")
check "seats: --last drops the old panels"  "awk '\$1 == \"recovered\" && \$3 == 3 && \$9 == \"100%\" { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: --last names its window"      "grep -q \"each seat's 3 most recent panels\" <<<\"\$OUT\""
check "seats: --all names its window"       "run_cadre '$SD' seats --all '$WN' | grep -q 'every panel on disk, per seat'"

# ★ An unrecognised state is counted AGAINST the seat and NAMED. Binning it
# silently is how a state added upstream would read as a healthy seat for
# however long nobody noticed. The mutation this test survives: delete the
# `unknown[...]` line and the footer disappears.
UK="$SD/unknown/reviews"
ev "$UK/p1/runs.jsonl" p1 future ok       10 9001
ev "$UK/p2/runs.jsonl" p2 future ok       10 9002
ev "$UK/p3/runs.jsonl" p3 future quarantined 10 9003
OUT=$(run_cadre "$SD" seats --all "$UK")
check "seats: an unknown state is named"    "grep -q 'Unrecognised state(s) counted against the seat: quarantined' <<<\"\$OUT\""
check "seats: an unknown state costs the seat" "awk '\$1 == \"future\" && \$7 == 1 && \$9 == \"67%\" { f=1 } END { exit !f }' <<<\"\$OUT\""

# Operator errors are refusals, not empty tables.
OUT=$(run_cadre "$SD" seats "$SD/nope" 2>&1); RC=$?
check "seats: a missing dir is refused"  "[ '$RC' -ne 0 ] && grep -q 'not a directory' <<<\"\$OUT\""
mkdir -p "$SD/bare"
OUT=$(run_cadre "$SD" seats "$SD/bare" 2>&1); RC=$?
check "seats: no record is refused"      "[ '$RC' -ne 0 ] && grep -q 'no runs.jsonl found' <<<\"\$OUT\""
OUT=$(run_cadre "$SD" seats --last 0 "$WN" 2>&1); RC=$?
check "seats: --last 0 is refused"       "[ '$RC' -ne 0 ]"

# ---- the three a Codex review reproduced, 2026-09-18 ------------------------
#
# ★ A directory whose name contains a literal backslash-t. `awk -v x=VALUE`
# interprets escapes in VALUE, so prefixing rows with the log PATH injected a real
# tab, shifted every field, and dropped the whole file -- an EMPTY table, exit 0,
# beside a seat that demonstrably ran. The log is keyed by an index now.
BS="$SD/rev\test/reviews"
ev "$BS/p1/runs.jsonl" p1 escaped ok 10 9101
OUT=$(run_cadre "$SD" seats --all "$BS")
check "seats: a backslash in the path keeps the row" "awk '\$1 == \"escaped\" && \$3 == 1 && \$4 == 1 { f=1 } END { exit !f }' <<<\"\$OUT\""

# ★ `sort -u` dedupes SPELLINGS, not files. Two spellings of one directory
# counted every panel twice, which is not a cosmetic double: it turned two panels
# of a seat (NOT ENOUGH DATA) into four (a confident UNRELIABLE).
AL="$SD/alias/reviews"
ev "$AL/p1/runs.jsonl" p1 aliased ok     10 9201
ev "$AL/p2/runs.jsonl" p2 aliased failed 10 9202
OUT=$(run_cadre "$SD" seats --all "$AL" "$AL/.")
check "seats: two spellings are one directory" "awk '\$1 == \"aliased\" && \$3 == 2 { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: an alias cannot manufacture a verdict" "! awk '\$12 == \"UNRELIABLE\" { f=1 } END { exit !f }' <<<\"\$OUT\""

# ★ A panel is described by ONE row. p1 failed at 9301 and was re-measured ok at
# 9101; p2 failed at 9200, BETWEEN the two. Under the max rule p1 keeps 9301 off
# its superseded row and outranks p2, so --last 1 reads p1 -- whose state is now
# ok -- and reports 100% for a seat whose most recent panel failed. Under the
# rule that stands, p1 is 9101, p2 is later, and the answer is 0%.
# ★ The first version of this fixture put p2 at 9302, which wins under BOTH
# rules. It passed, and reverting the fix left it passing. Found by mutation,
# not by reading it.
TS="$SD/clock/reviews"
ev "$TS/p1/runs.jsonl" p1 rewound failed 5 9301
ev "$TS/p1/runs.jsonl" p1 rewound ok     5 9101
ev "$TS/p2/runs.jsonl" p2 rewound failed 5 9200
OUT=$(run_cadre "$SD" seats --last 1 "$TS")
check "seats: --last follows the row that stands" "awk '\$1 == \"rewound\" && \$3 == 1 && \$9 == \"0%\" { f=1 } END { exit !f }' <<<\"\$OUT\""

# Panels sharing a timestamp must not reorder between runs. Deterministic is the
# claim; WHICH one wins is not, and nothing should depend on it.
TIE="$SD/tie/reviews"
ev "$TIE/p1/runs.jsonl" p1 tied ok     5 9400
ev "$TIE/p2/runs.jsonl" p2 tied failed 5 9400
O1=$(run_cadre "$SD" seats --last 1 "$TIE"); O2=$(run_cadre "$SD" seats --last 1 "$TIE")
check "seats: a ts tie is stable across runs" "[ \"\$O1\" = \"\$O2\" ]"

# ★ A PARKED run is not a second panel. `cadre review` reclaims a label whose
# holder died and renames the dead directory to `<label>.stale.<epoch>.<pid>`,
# runs.jsonl and all -- so the archive and its replacement are two directories
# describing ONE panel. Discovering both counted it twice, which is the alias
# double again, arriving through a rename instead of a spelling. Verified
# against the real park name built at cmd_review's `$out.stale.$(date +%s).$$`.
PK="$SD/parked/reviews"
ev "$PK/lbl/runs.jsonl" lbl parked ok 10 9501
ev "$PK/lbl.stale.1700000000.4242/runs.jsonl" lbl parked failed 3 9401
OUT=$(run_cadre "$SD" seats --all "$PK")
check "seats: a parked archive is not a panel" "awk '\$1 == \"parked\" && \$3 == 1 && \$4 == 1 { f=1 } END { exit !f }' <<<\"\$OUT\""
check "seats: the live panel is the one read"  "awk '\$1 == \"parked\" && \$9 == \"100%\" { f=1 } END { exit !f }' <<<\"\$OUT\""

echo "== ★ settled-decisions ledger =="
# ★ The loop-breaker. Cadre reviews once, but anything that WRAPS it re-raises
# findings the human already dismissed, because the reviewers have no memory.
D=$(case_dir settle)
mkdir -p "$D/state"
printf '# notes to self, must not be matched against\nL1 | wontfix | timestamps are strings, callers wrap them\nL2 | accepted | missing retry test, tracked in #412\n' > "$D/state/ledger"
printf 'REVIEW\n\n1. blocking - timestamps are strings\n2. should-fix - unchecked exit code in run.sh\n' > "$D/review.md"
# A judge stub: echoes canned JSON so this tests the plumbing, not a model.
cat > "$D/agents.d/judgestub.sh" <<'A'
run_judgestub() {
  echo '{"findings":[{"summary":"timestamps are strings","status":"SETTLED","ledger_id":"L1"},
                     {"summary":"unchecked exit code in run.sh","status":"NEW","ledger_id":null}]}'
}
A
printf '#!/bin/sh\nexit 0\n' > "$D/bin/judgestub"; chmod +x "$D/bin/judgestub"
OUT=$(run_cadre "$D" settle "$D/review.md" --judge judgestub); RC=$?
check "settle reports the NEW one"    "grep -q 'unchecked exit code' <<<\"\$OUT\""
check "settle marks the settled one"  "grep -q '\[L1\]' <<<\"\$OUT\""
check "non-zero while something new"  "[ $RC -ne 0 ]"
check "review file left alone"        "grep -q 'timestamps are strings' '$D/review.md'"

# ★ Models FENCE their JSON, and the extractor used to take the first { to EOF
# -- carrying the closing ``` with it, which jq rejects. A judge that answered
# perfectly was then reported as one that "failed or stopped early", and the
# correct findings appeared inside the error's own diagnostic lines. Measured
# with qwen judging a real panel. Every stub above returns bare JSON, which is
# exactly why the suite was green while live settle was broken: judge stubs are
# tidier than judges.
for shape in fenced tagged prose_after leading_prose blank_before; do
  case $shape in
    fenced)        pre='```';     post='```' ;;
    tagged)        pre='```json'; post='```' ;;
    prose_after)   pre='```json'; post='```
Let me know if you want more detail.' ;;
    leading_prose) pre='Here is the match:
```json'; post='```' ;;
    # ★ #26: prose, a BLANK LINE, then the block. The one shape an awk in
    # paragraph mode splits, leaving the JSON in a record the slicer never reads.
    blank_before)  pre='Here is the match:

```json'; post='```' ;;
  esac
  cat > "$D/agents.d/judgestub.sh" <<A
run_judgestub() {
  cat <<'J'
$pre
{"findings":[{"summary":"timestamps are strings","status":"SETTLED","ledger_id":"L1"},
             {"summary":"unchecked exit code in run.sh","status":"NEW","ledger_id":null}]}
$post
J
}
A
  OUT=$(run_cadre "$D" settle "$D/review.md" --judge judgestub 2>&1); RC=$?
  check "$shape JSON parses"          "! grep -q 'nothing was matched' <<<\"\$OUT\""
  check "$shape finds the NEW one"    "grep -q 'unchecked exit code' <<<\"\$OUT\""
  check "$shape keeps the SETTLED one" "grep -q '\[L1\]' <<<\"\$OUT\""
done
# A brace inside a string must not end the object early -- summaries quote code.
cat > "$D/agents.d/judgestub.sh" <<'A'
run_judgestub() {
  cat <<'J'
```json
{"findings":[{"summary":"the guard { returns early } here","status":"NEW","ledger_id":null}]}
```
J
}
A
OUT=$(run_cadre "$D" settle "$D/review.md" --judge judgestub 2>&1)
check "braces inside strings survive" "grep -q 'returns early' <<<\"\$OUT\""

# ★★ #26. Both copies of this slicer used to slurp by setting awk's record
# separator to a NUL, which is a gawk extension: in awk source "\0" is a
# NUL-terminated string, so an awk that reads it as C does sees the EMPTY string
# -- and an empty RS is awk PARAGRAPH mode, splitting on blank lines instead of
# slurping. The JSON then sits in a record the slicer never reads and a judge
# that answered correctly is reported as one that "failed or stopped early".
# In settle that is the bad direction twice over: its exit status is a stopping
# rule, so an empty match reads as "nothing new is left".
# NOT REPRODUCED on a real BSD awk -- this box has only gawk, which slurps under
# --posix and --traditional too. So the hazard is MEASURED by forcing paragraph
# mode explicitly rather than asserted from the docs, and the fix is the removal
# of the dependency, not a confirmed platform bug.
# ★ The first check below is EVIDENCE, not a regression guard: it exercises the
# old shape under forced paragraph mode and passes with this commit reverted, on
# purpose. The guards are the three source pins at the end of the block.
cat > "$D/oldslice.awk" <<'A'
BEGIN{RS=""}
{ i=index($0,"{"); if(!i) exit 1; s=substr($0,i)
  for(k=length(s);k>0;k--) if(substr(s,k,1)=="}") { printf "%s", substr(s,1,k); exit }
  exit 1 }
A
printf 'Here is the match:\n\n{"findings":[]}\n' > "$D/para.txt"
check "paragraph mode really loses it"  "[ -z \"\$(awk -f '$D/oldslice.awk' '$D/para.txt')\" ]"
check "the shipped slicer keeps it"     "extract_json_slice < '$D/para.txt' | grep -q findings"
# ★ And ONE copy, so the two cannot drift apart again -- which is how the first
# of them was fixed for the trailing fence and the other was not.
check "no RS left for an awk to misread" "! grep -rqE 'BEGIN\{ *RS' '$ROOT/lib' '$ROOT/bin'"
check "grade.py calls the shared slicer" "grep -q 'extract_json_slice' '$ROOT/lib/cadre/benchmark/grade.py'"
check "settle.py calls the shared slicer" "grep -q 'extract_json_slice' '$ROOT/lib/cadre/engine/settle.py'"
# Still has to REFUSE a fenced block that is not complete JSON.
cat > "$D/agents.d/judgestub.sh" <<'A'
run_judgestub() {
  cat <<'J'
```json
{"findings":[{"summary":"cut off
```
J
}
A
OUT=$(run_cadre "$D" settle "$D/review.md" --judge judgestub 2>&1); RC=$?
check "fenced but broken still fails" "grep -q 'nothing was matched' <<<\"\$OUT\""
check "and still does not exit 0"     "[ $RC -ne 0 ]"

# ★ Everything settled means a wrapper can stop. That exit status IS the
# stopping rule, so it has to be exact.
cat > "$D/agents.d/judgestub.sh" <<'A'
run_judgestub() {
  echo '{"findings":[{"summary":"timestamps are strings","status":"SETTLED","ledger_id":"L1"}]}'
}
A
cat > "$D/agents.d/judgestub.sh" <<'A'
run_judgestub() {
  echo '{"findings":[{"summary":"timestamps are strings","status":"SETTLED","ledger_id":"L1"}]}'
}
A
OUT=$(run_cadre "$D" settle "$D/review.md" --judge judgestub); RC=$?
check "exits 0 when nothing is new"   "[ $RC -eq 0 ]"

# ★ A judge that returns junk must FAIL, not read as "all settled". Silence and
# "nothing new" are the same output, and one of them hides a live defect.
cat > "$D/agents.d/judgestub.sh" <<'A'
run_judgestub() { echo "Sorry, I could not process that request."; }
A
OUT=$(run_cadre "$D" settle "$D/review.md" --judge judgestub 2>&1); RC=$?
check "unparseable judge fails loudly" "grep -q 'nothing was matched' <<<\"\$OUT\""
check "and does not exit 0"            "[ $RC -ne 0 ]"

# Comment lines are notes to the human, not ledger entries.
printf '# only a comment\n' > "$D/state/ledger"
OUT=$(run_cadre "$D" settle "$D/review.md" --judge judgestub 2>&1)
check "comment-only ledger refused"   "grep -q 'no entries, only comments' <<<\"\$OUT\""
# No ledger at all is a clear message, not a crash.
rm -f "$D/state/ledger"
OUT=$(run_cadre "$D" settle "$D/review.md" --judge judgestub 2>&1)
check "missing ledger explains itself" "grep -q 'nothing settled yet' <<<\"\$OUT\""
OUT=$(run_cadre "$D" ledger show 2>&1)
check "ledger show without a file"    "grep -q 'no ledger at' <<<\"\$OUT\""

echo "== ★ two seats, one lineage =="
# The property the whole tool rests on, and the easiest to lose by accident:
# adding a CLI feels like adding a reviewer, but a harness fronting gpt-5 or
# claude is the same opinion in a different wrapper. Cursor alone can collide
# with the codex, claude and grok adapters. Warn, never refuse -- running one
# family twice on purpose is a real experiment.
D=$(case_dir family); S="$D/src"
git -C "$S" checkout -qb feature
echo committed >> "$S/app.js"; git -C "$S" commit -qam feat
OUT=$(run_cadre "$D" review --roster good:claude-opus-5,good2:sonnet-4-thinking \
        --synth none --base main --label fam1 "$S")
check "same family is called out"     "grep -q 'one lineage in two seats' <<<\"\$OUT\""
check "it names both seats"           "grep -q 'good:claude-opus-5' <<<\"\$OUT\""
check "and says why it matters"       "grep -q 'overstates the panel' <<<\"\$OUT\""
check "warns, does not refuse"        "grep -q '2 ok' <<<\"\$OUT\""
OUT=$(run_cadre "$D" review --roster good:claude-opus-5,good2:qwen3-coder \
        --synth none --base main --label fam2 "$S")
check "different families stay quiet" "! grep -q 'one lineage in two seats' <<<\"\$OUT\""
# ★ #38: the same fact where it is READ. The console warning above dies with the
# terminal; the report is what gets posted and quoted, so the lineage count and
# the correlated groups live next to the tags they qualify. Every run says the
# count -- "2 reviewers" and "2 lineages" are different claims -- and only a
# collision prints a group.
R="$D/state/reviews/fam1/report.md"
check "report counts lineages, not seats" "grep -q '1 independent lineage(s) across 2 seat(s) dispatched' '$R'"
check "report names the correlated group" "grep -q '^> - anthropic: good:claude-opus-5, good2:sonnet-4-thinking' '$R'"
check "console says the count every run" "grep -q '2 independent lineage(s) across 2 seat(s)' <<<\"\$OUT\""
R="$D/state/reviews/fam2/report.md"
check "distinct families count as two"   "grep -q '2 independent lineage(s) across 2 seat(s) dispatched' '$R'"
check "no group when nothing collides"   "! grep -q 'Correlated seats' '$R'"
# And the synthesizer is TOLD, so an agreed finding between two seats of one
# family can be tagged as one lineage. Tags keep counting seats; echoer replays
# the prompt so this asserts on the input, not on a stub's answer.
OUT=$(run_cadre "$D" review --roster good:claude-opus-5,good2:sonnet-4-thinking,dead \
        --synth echoer --base main --label fam3 "$S")
P="$D/state/reviews/fam3/synthesis.md"
check "synth told which seats share a lineage" "grep -q '^===== SEATS THAT SHARE A MODEL LINEAGE =====' '$P'"
check "synth given the group"        "grep -q '^  anthropic: good:claude-opus-5, good2:sonnet-4-thinking' '$P'"
check "synth given the arithmetic"   "grep -q 'review(s) span 1 independent lineage(s)' '$P'"
check "prompt teaches the lineage delimiter" "grep -qF '===== SEATS THAT SHARE A MODEL LINEAGE =====' $ROOT/lib/prompts/synthesize.md"
OUT=$(run_cadre "$D" review --roster good:claude-opus-5,good2:qwen3-coder \
        --synth echoer --base main --label fam4 "$S")
P="$D/state/reviews/fam4/synthesis.md"
check "no lineage block when none collide" "! grep -q '^===== SEATS THAT SHARE A MODEL LINEAGE =====' '$P'"

echo "== ★ repeat a seat, union its findings (#47) =="
# Measured (dsh vs pi, qwen3.8:27b at temp 0, R=4 per seat): on blocking keys
# the SAME seat twice found more than two different harnesses once, because
# run-to-run variance inside a seat was larger than the difference between
# seats. `good x2` runs the seat twice and unions the reviews into ONE panel
# member: one artifact, one status, one slots.tsv row, one completion event,
# and the synthesizer's denominators count seats, not rolls.
D=$(case_dir rolls); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster 'good x2,good2' --synth echoer --base main --label r1 "$S")
R="$D/state/reviews/r1"
U=$(ls "$R"/good-*.md 2>/dev/null | grep -v '\.r[0-9]*\.md$' | head -1); SL=$(basename "${U:-none.md}" .md)
check "rolls announced on the console"     "grep -q 'good: started, 2 rolls' <<<\"\$OUT\""
check "and the union is reported"          "grep -q 'good: union of 2 rolls, 2 complete -> ok' <<<\"\$OUT\""
check "the union is the seat's artifact"   "grep -q -- '----- roll 1 of 2: ok -----' '$U' && grep -q -- '----- roll 2 of 2: ok -----' '$U'"
check "it says what it is"                 "grep -q 'union of those rolls: one reviewer, counted once' '$U'"
check "both rolls kept beside it"          "[ -s '$R/$SL.r1.md' ] && [ -s '$R/$SL.r2.md' ]"
check "one slots.tsv row for the seat"     "[ \"\$(awk -F '\t' '\$2 == \"good\"' '$R/slots.tsv' | wc -l)\" -eq 1 ]"
check "and it is ok"                       "awk -F '\t' '\$2 == \"good\" && \$4 == \"ok\" { f=1 } END { exit !f }' '$R/slots.tsv'"
check "prompt bytes are the SUM of rolls"  "awk -F '\t' '\$2 == \"good\" { a=\$7 } \$2 == \"good2\" { b=\$7 } END { exit !(b > 0 && a == 2 * b) }' '$R/slots.tsv'"
check "one dispatch and one complete for the seat" \
  "[ \"\$(grep -c '\"event\":\"dispatch\",\"panel\":\"r1\",\"seat\":\"good\"' '$R/runs.jsonl')\" -eq 1 ] && [ \"\$(grep -c '\"event\":\"complete\",\"panel\":\"r1\",\"seat\":\"good\"' '$R/runs.jsonl')\" -eq 1 ]"
check "two roll_dispatch and two roll_complete" \
  "[ \"\$(grep -c '\"event\":\"roll_dispatch\"' '$R/runs.jsonl')\" -eq 2 ] && [ \"\$(grep -c '\"event\":\"roll_complete\"' '$R/runs.jsonl')\" -eq 2 ]"
check "roll events carry the roll number"  "grep -q '\"slug\":\"$SL.r2\",\"roll\":2' '$R/runs.jsonl'"
check "manifest records the rolls"         "grep -q '^rolls:     good=2$' '$R/manifest.txt'"
check "roster line stays bare"             "grep -q '^roster:    good good2$' '$R/manifest.txt'"
check "report names the union"             "grep -qF -- '- \`good\` x2 — ok (2/2 rolls complete)' '$R/report.md'"
P="$R/synthesis.md"
check "synthesizer sees ONE reviewer"      "[ \"\$(grep -c '^===== REVIEWER: good =====' '$P')\" -eq 1 ]"
check "and is told it is a union"          "grep -q '^===== SEATS THAT RAN MORE THAN ONCE =====' '$P' && grep -q '^  good: 2 rolls' '$P'"
check "prompt teaches the rolls delimiter" "grep -qF '===== SEATS THAT RAN MORE THAN ONCE =====' $ROOT/lib/prompts/synthesize.md"
check "evidence export accepts roll events" "run_cadre '$D' export-evidence '$R' '$D/evidence-r1' >/dev/null 2>&1 && grep -rq 'roll_complete' '$D/evidence-r1/cells'"
check "and carries each roll's artifact"   "[ -s \"\$(ls -d '$D'/evidence-r1/cells/*/rolls/r2.md 2>/dev/null | head -1)\" ]"
# One dead roll and one live one: the seat is ok, says 1/2, and keeps the
# failed roll's excerpt in the union so the reader knows a roll was lost.
OUT=$(run_cadre "$D" review --roster 'flaky x2,good2' --synth none --base main --label r2 "$S")
R="$D/state/reviews/r2"; U=$(ls "$R"/flaky-*.md 2>/dev/null | grep -v '\.r[0-9]*\.md$' | head -1)
check "best roll sets the seat state"      "awk -F '\t' '\$2 == \"flaky\" && \$4 == \"ok\" { f=1 } END { exit !f }' '$R/slots.tsv'"
check "report counts the rolls that made it" "grep -qF -- '- \`flaky\` x2 — ok (1/2 rolls complete)' '$R/report.md'"
check "the dead roll is named, not quoted" "grep -q -- '----- roll 1 of 2: failed; see .*\.r1\.md\.failed -----' '$U' && grep -q -- '----- roll 2 of 2: ok -----' '$U' && ! grep -q 'DID NOT COMPLETE' '$U'"
# Every roll dead: the seat is failed, and the panel still has good2.
OUT=$(run_cadre "$D" review --roster 'dead x2,good2' --synth none --base main --label r3 "$S")
R="$D/state/reviews/r3"
check "all rolls dead -> seat failed"      "awk -F '\t' '\$2 == \"dead\" && \$4 == \"failed\" { f=1 } END { exit !f }' '$R/slots.tsv'"
check "as a .failed union"                 "ls '$R'/dead-*.md.failed 2>/dev/null | grep -qv '\.r[0-9]'"
check "report says 0/2"                    "grep -qF -- '- \`dead\` x2 — **FAILED** (0/2 rolls complete)' '$R/report.md'"
# An uninstalled seat rolled twice is a fault on this box, not two reviewer
# failures: the marker has to lead the union for misconfigured_line to see it.
OUT=$(run_cadre "$D" review --roster 'ghost x2,good2' --synth none --base main --label r3b "$S")
R="$D/state/reviews/r3b"
check "uninstalled rolled seat is MISCONFIGURED" "grep -qF -- '- \`ghost\` — **MISCONFIGURED**' '$R/report.md'"
check "and its seconds stay unmeasured"    "awk -F '\t' '\$2 == \"ghost\" && \$6 == \"\" { f=1 } END { exit !f }' '$R/slots.tsv'"
# Parallel: rolls fan out under --jobs like any seat and the union waits for all.
OUT=$(run_cadre "$D" review --roster 'good x3,good2' --jobs 2 --synth none --base main --label r4 "$S")
R="$D/state/reviews/r4"; U=$(ls "$R"/good-*.md 2>/dev/null | grep -v '\.r[0-9]*\.md$' | head -1)
check "jobs>1: union has all three rolls"  "grep -q -- '----- roll 3 of 3: ok -----' '$U'"
check "jobs>1: seat is ok once"            "[ \"\$(awk -F '\t' '\$2 == \"good\" && \$4 == \"ok\"' '$R/slots.tsv' | wc -l)\" -eq 1 ]"
# A repeat beside a gate: the gate still decides whether the seat runs at all.
OUT=$(run_cadre "$D" review --roster 'good x2 ?min-lines=999,good2' --synth none --base main --label r5 "$S")
R="$D/state/reviews/r5"
check "gated-off seat does not roll"       "! ls '$R'/good-*.r1.md >/dev/null 2>&1 && grep -q 'SKIPPED by its roster gate' '$R/report.md'"
# Syntax: x1 is the seat itself, the cap is 4, and a repeat beside a bare copy
# is still the same spec listed twice.
OUT=$(run_cadre "$D" review --roster 'good x1' --synth none --base main --label r6 "$S"); RC=$?
check "x1 refused"                         "[ $RC -ne 0 ] && grep -q \"malformed repeat 'x1'\" <<<\"\$OUT\""
OUT=$(run_cadre "$D" review --roster 'good x9' --synth none --base main --label r7 "$S"); RC=$?
check "x9 refused"                         "[ $RC -ne 0 ] && grep -q \"malformed repeat 'x9'\" <<<\"\$OUT\""
OUT=$(run_cadre "$D" review --roster 'good x2,good' --synth none --base main --label r8 "$S"); RC=$?
check "repeat beside a bare copy is listed twice" "[ $RC -ne 0 ] && grep -q 'listed twice' <<<\"\$OUT\""

# ★ A shared QUOTA POOL is a third correlation axis, beside lineage and vendor,
# and it is the one that takes seats out all at once. Measured: a panel ran
# kiro:minimax-m2.5 beside kiro:glm-5 -- two genuinely different lineages, so
# the warning above stayed correctly quiet -- and BOTH died together on kiro's
# account quota. Half a panel, one cause. The check existed and missed it: the
# key was `spec_model | cut -d/ -f1`, which on a slash-less model returns the
# WHOLE model name, so two seats of one CLI hashed apart. Bare-model seats of
# the same agent share a pool by definition; the model belongs in the key only
# when it names a provider.
OUT=$(run_cadre "$D" review --roster good:minimax-m2.5,good:glm-5 --jobs 2 \
        --synth none --base main --label pool1 "$S")
check "same-CLI seats warned"         "grep -q 'draw on the same account' <<<\"\$OUT\""
check "it names the account"          "grep -q '(good)' <<<\"\$OUT\""
check "and says they go dark together" "grep -q 'TOGETHER' <<<\"\$OUT\""
check "different lineages stay quiet"  "! grep -q 'one lineage in two seats' <<<\"\$OUT\""
# A provider prefix is what makes two seats of one CLI actually independent.
OUT=$(run_cadre "$D" review --roster good:openrouter/a-1,good2:together/b-1 --jobs 2 \
        --synth none --base main --label pool2 "$S")
check "different providers stay quiet" "! grep -q 'draw on the same account' <<<\"\$OUT\""
# Same CLI AND same provider prefix is still one pool.
OUT=$(run_cadre "$D" review --roster good:openrouter/a-1,good:openrouter/b-1 --jobs 2 \
        --synth none --base main --label pool3 "$S")
check "same provider prefix warned"   "grep -q 'draw on the same account (good:openrouter)' <<<\"\$OUT\""
# Serial runs do not compete, so saying so would be noise.
OUT=$(run_cadre "$D" review --roster good:minimax-m2.5,good:glm-5 --jobs 1 \
        --synth none --base main --label pool4 "$S")
check "jobs=1 is not warned about"    "! grep -q 'draw on the same account' <<<\"\$OUT\""

echo "== ★ a prompt too big for argv must say so, not die in the shell =="
# Measured live: a 184KB synthesis over a 3-reviewer panel killed an argv-only
# adapter with `timeout: Argument list too long` -- an error naming neither the
# agent nor the cause, landing in the artifact as non-empty text, which is a
# review that found nothing. Linux caps ONE argv entry near 128KB whatever
# ARG_MAX says. Adapters whose CLI has stdin or a prompt file use it instead;
# this guard is for the ones with neither.
D=$(case_dir argvbig)
cat > "$D/agents.d/argvonly.sh" <<'A'
run_argvonly() {
  argv_prompt_ok || return 0
  echo "REVIEW by argvonly"
}
A
printf '#!/bin/sh\nexit 0\n' > "$D/bin/argvonly"; chmod +x "$D/bin/argvonly"
BIG=$(python3 -c "print('x'*120000)" 2>/dev/null || printf 'x%.0s' $(seq 1 120000))
OUT=$(printf '%s' "$BIG" | CADRE_AGENTS_D="$D/agents.d" PATH="$D/bin:$PATH" \
        "$ROOT/bin/agentcall" argvonly -d /tmp -m ro 2>&1)
check "oversize prompt says DID NOT RUN" "grep -q '^DID NOT RUN, prompt is 120000 bytes' <<<\"\$OUT\""
check "it names a way out"               "grep -q 'CADRE_SYNTH_MAX' <<<\"\$OUT\""
check "and it never ran the CLI"         "! grep -q 'REVIEW by argvonly' <<<\"\$OUT\""
OUT=$(printf 'small' | CADRE_AGENTS_D="$D/agents.d" PATH="$D/bin:$PATH" \
        "$ROOT/bin/agentcall" argvonly -d /tmp -m ro 2>&1)
check "a normal prompt is untouched"     "grep -q 'REVIEW by argvonly' <<<\"\$OUT\""

echo "== ★ unset HOME must name the variable, not die in bash =="
# cron, containers and scrubbed CI runners have no HOME. set -u turned that into
# "HOME: unbound variable" pointing into common.sh.
OUT=$(env -i PATH=/usr/bin:/bin "$ROOT/bin/cadre" doctor 2>&1); RC=$?
check "unset HOME names CADRE_HOME"  "grep -q 'HOME is unset' <<<\"\$OUT\""
check "and exits 2, not a bash trap" "[ $RC -eq 2 ]"
check "no raw unbound-variable error" "! grep -q 'unbound variable' <<<\"\$OUT\""
OUT=$(env -i PATH=/usr/bin:/bin "$ROOT/bin/agentcall" --list 2>&1)
check "agentcall guards HOME too"    "grep -q 'HOME is unset' <<<\"\$OUT\""

echo "== ★ the panel matrix must not invent coverage =="
# Three ways the matrix credited a cell it had no right to. All three were found
# by a codex-led audit of this repo and reproduced before they were fixed.
#   - K numbers are LOCAL to one key: every pass starts at K1, so alpha's K1
#     (auth bypass) and beta's K1 (dropped write) shared one cell and a hit on
#     one reported the other as covered.
#   - one candidate graded by two judges wrote into the same cell, so the
#     disagreement that judge-specific filenames exist to preserve vanished.
#   - an INVALID report's surviving HIT rows still closed coverage gaps,
#     contradicting the README, which excludes the whole pass from scoring.
D=$(mktemp -d -p "$SANDBOX"); mkdir -p "$D/home"; : > "$D/home/passes.conf"
printf '# Gauntlet: `stub`\n\n## alpha\n\n- run 1: K1=HIT K2=MISS, v\n\n## beta\n\n- run 1: K1=MISS, v\n' \
  > "$D/home/report-stub-by-judgeA.md"
printf '# Gauntlet: `stub`\n\n## alpha\n\n- run 1: K1=MISS K2=MISS, v\n' \
  > "$D/home/report-stub-by-judgeB.md"
printf '# Gauntlet: `leaky`\n\n## alpha\n\n- run 1: K1=HIT K2=HIT, v\n\n## Verdict: INVALID, answer-key leak suspected\n' \
  > "$D/home/report-leaky-by-judgeA.md"
OUT=$(CADRE_HOME="$D/home" "$ROOT/bin/cadre" panel 2>&1)
check "panel keeps the passes apart"   "grep -q '^pass alpha' <<<\"\$OUT\" && grep -q '^pass beta' <<<\"\$OUT\""
check "beta K1 is not covered by alpha's" "grep -q 'NOTHING in this lineup catches:.*beta/K1' <<<\"\$OUT\""
check "both judges get a row"          "[ \$(grep -c 'judge: judge' <<<\"\$OUT\") -ge 3 ]"
check "and they keep disagreeing"      "grep -q 'judgeA).*HIT' <<<\"\$OUT\" && grep -q 'judgeB).*MISS' <<<\"\$OUT\""
check "the leaked report is excluded"  "grep -q 'EXCLUDED as suspected key leaks.*leaky' <<<\"\$OUT\""
check "its HITs credit nothing"        "grep -q 'NOTHING in this lineup catches:.*alpha/K2' <<<\"\$OUT\""
check "and it gets no row"             "! grep -q '^leaky' <<<\"\$OUT\""
CADRE_HOME="$D/home" "$ROOT/bin/cadre" panel --save >/dev/null 2>&1
check "roster lists the seat once"     "[ \$(grep -c '^# stub\$' '$D/home/roster') -eq 1 ]"
# Every report INVALID is not an empty panel; it must say what happened.
rm -f "$D/home"/report-stub-*.md "$D/home/roster"
OUT=$(CADRE_HOME="$D/home" "$ROOT/bin/cadre" panel 2>&1); RC=$?
check "all-INVALID refuses to rank"    "[ $RC -ne 0 ] && grep -q 'no scorable reports' <<<\"\$OUT\""

echo "== ★ adapter parity: operator config must not reach a review =="
# claude.sh drops the OPERATOR's MCP servers in ro mode. codex.sh was still
# loading $CODEX_HOME/config.toml -- mcp_servers and model overrides included --
# so a benchmark comparing them compared one model without your MCP servers
# against another with them, which is a property of the machine and not of
# either model.
OUT=$(echo hi | CADRE_AGENTS_D="$ROOT/agents.d" "$ROOT/bin/agentcall" --print-command codex -d /tmp -m ro 2>&1)
check "codex ro drops user config"  "grep -q -- '--ignore-user-config' <<<\"\$OUT\" || ! codex exec --help 2>&1 | grep -q -- '--ignore-user-config'"
OUT=$(echo hi | CADRE_AGENTS_D="$ROOT/agents.d" "$ROOT/bin/agentcall" --print-command codex -d /tmp -m rw 2>&1)
check "and rw is left alone"        "! grep -q -- '--ignore-user-config' <<<\"\$OUT\""
check "claude ro still drops MCP"   "grep -q -- '--strict-mcp-config' '$ROOT/agents.d/claude.sh'"
# ★ The gap that is NOT closed must stay written down. Probed 2026-07-28: under
# -s read-only codex still holds collaboration.spawn_agent and web.run, and the
# obvious feature flags do not remove them. An unrecorded asymmetry is what
# makes a comparison wrong while it still looks right -- the advisor hole voided
# a whole round exactly that way.
check "codex records the open hole" "grep -q 'collaboration.spawn_agent' '$ROOT/agents.d/codex.sh'"
# ★ CLI-REFERENCE documented `claude -p --allowedTools Read,Grep,...` long after
# the adapter abandoned it -- and the adapter's own notes say that approach
# voided a benchmark round, because --allowedTools only PRE-APPROVES and denies
# nothing. Someone reading the doc would have reimplemented the hole. The doc is
# generated from --print-command, so drift is silent unless something checks.
check "docs drop the voided flag"   "! grep -q -- '--allowedTools' '$ROOT/docs/CLI-REFERENCE.md'"
check "docs show what claude denies" "grep -q -- '--disallowedTools' '$ROOT/docs/CLI-REFERENCE.md' && grep -q -- '--strict-mcp-config' '$ROOT/docs/CLI-REFERENCE.md'"
check "docs show codex isolation"   "grep -q -- '--ignore-user-config' '$ROOT/docs/CLI-REFERENCE.md'"
check "docs say the adapter wins"   "grep -q 'the adapter is right and this block is stale' '$ROOT/docs/CLI-REFERENCE.md'"
# The credential check reads CONTENT for four config files, so "filenames, not
# contents" stopped being true. The narrowness it was there to convey is real
# and has to survive the correction: a key in a source file still passes.
check "preflight claim corrected"   "! grep -q 'reads filenames, not contents' '$ROOT/README.md'"
check "but still says what it misses" "grep -q 'A key in a source file passes' '$ROOT/README.md'"
check "and says the sandbox misses it" "grep -q 'governs model-generated SHELL' '$ROOT/agents.d/codex.sh'"
check "and names the failed flags"  "grep -q 'all three no-ops here' '$ROOT/agents.d/codex.sh'"

echo "== ★ coverage from a cell the candidate's own runs disagreed on =="
# The matrix takes the BEST grade across runs, which is right for staffing -- a
# reviewer that finds the bug half the time still finds it -- but collapsing to
# best-ever hid the difference between "caught it twice" and "caught it once and
# missed it once" on the same checkout and prompt. At two runs a flipping cell is
# indistinguishable from a lineage that genuinely covers what the others miss,
# which is the single weakest claim this tool makes.
D=$(mktemp -d -p "$SANDBOX"); mkdir -p "$D/home"; : > "$D/home/passes.conf"
printf '# Gauntlet: `flaky`\n\n## alpha\n\n- run 1: K1=HIT K2=MISS, v\n- run 2: K1=MISS K2=MISS, v\n' \
  > "$D/home/report-flaky-by-j.md"
printf '# Gauntlet: `solid`\n\n## alpha\n\n- run 1: K1=MISS K2=HIT, v\n- run 2: K1=MISS K2=HIT, v\n' \
  > "$D/home/report-solid-by-j.md"
OUT=$(CADRE_HOME="$D/home" "$ROOT/bin/cadre" panel 2>&1)
check "flip: the cell is marked"       "grep -qE 'flaky.*HIT\*' <<<\"\$OUT\""
check "flip: a stable HIT is not"      "grep -qE 'solid.*HIT( |\$)' <<<\"\$OUT\" && ! grep -qE 'solid.*HIT\*' <<<\"\$OUT\""
check "flip: coin-flip coverage named" "grep -q 'OWN runs disagreed: alpha/K1' <<<\"\$OUT\""
check "flip: and only that item"       "! grep -q 'disagreed:.*K2' <<<\"\$OUT\""
check "flip: it still counts as caught" "grep -q 'Every key item is caught' <<<\"\$OUT\""
# With no flips anywhere the warning must stay silent, or it becomes wallpaper.
D=$(mktemp -d -p "$SANDBOX"); mkdir -p "$D/home"; : > "$D/home/passes.conf"
printf '# Gauntlet: `solid`\n\n## alpha\n\n- run 1: K1=HIT, v\n- run 2: K1=HIT, v\n' \
  > "$D/home/report-solid-by-j.md"
OUT=$(CADRE_HOME="$D/home" "$ROOT/bin/cadre" panel 2>&1)
check "flip: silent when stable"       "! grep -q 'OWN runs disagreed' <<<\"\$OUT\" && ! grep -q 'HIT\*' <<<\"\$OUT\""

echo "== ★ a registered pass that never ran must reach the report =="
# It was printed to the scrollback and dropped from the denominator, so the
# saved report could claim it caught every blocking item in every run while
# half the registered passes were never graded.
check "grade records the skip"       "grep -q 'st.skipped_lines.append' '$ROOT/lib/cadre/benchmark/grade.py'"
check "and the report prints it"     "grep -q 'registered pass(es) NOT GRADED' '$ROOT/lib/cadre/benchmark/grade_report.py'"
check "a short denominator cannot slot" "grep -q 'INCOMPLETE, not slottable' '$ROOT/lib/cadre/benchmark/grade_report.py'"
check "leak verdict still outranks it"  "grep -A6 'if st.nskipped > 0' '$ROOT/lib/cadre/benchmark/grade_report.py' | grep -q 'SEAT:'"
check "unquoted DEFER does not disqualify" "grep -q 'st.unquoted_defer += 1' '$ROOT/lib/cadre/benchmark/grade.py'"
check "but it is still surfaced"      "grep -q 'NOT counted as disqualifying' '$ROOT/lib/cadre/benchmark/grade_report.py'"

echo "== ★ an absent review is an unusable run, not a quiet zero =="
check "adjudicate counts it" "grep -q 'UNUSABLE.*no review to adjudicate' '$ROOT/lib/cadre/benchmark/adjudicate.py'"

echo "== ★ CADRE_WORK inside CADRE_HOME is refused everywhere =="
# ../../../keys from a reviewer's own working directory resolved straight into
# the answer keys. run-pass.sh refused it; the live review path did not, so the
# check moved into common.sh where every entry point pays it.
OUT=$(CADRE_HOME="$SANDBOX/wh" CADRE_WORK="$SANDBOX/wh/checkouts" "$ROOT/bin/cadre" doctor 2>&1); RC=$?
check "containment refused"      "[ $RC -eq 2 ]"
check "it says why"              "grep -q 'where the answer keys' <<<\"\$OUT\""
OUT=$(CADRE_HOME="$SANDBOX/wh" CADRE_WORK="$SANDBOX/wk" "$ROOT/bin/cadre" doctor 2>&1)
check "separate trees are fine"  "! grep -q 'where the answer keys' <<<\"\$OUT\""

echo "== ★ a complete short review of rate-limit code is not a refusal =="
# The README claims the length guard prevents this. In code, being SHORT was
# what enabled the keyword match, and a concise real review has no adapter
# marker to rescue it. A refusal never states a severity-tagged finding.
Q=$(mktemp -p "$SANDBOX"); printf 'blocking: the 429 too many requests path retries forever.\n' > "$Q"
CL="CADRE_HOME='$SANDBOX/ch' classify_run '$Q' 0"
check "short real review stays ok" "[ \"\$(eval $CL)\" = ok ]"
printf 'rate limit reached. 429 too many requests.\n' > "$Q"
check "an actual refusal still fails" "[ \"\$(eval $CL)\" = failed ]"


echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
