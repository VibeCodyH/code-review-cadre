#!/usr/bin/env bash
# Key validation, judge incoherence, quote collisions, open track, miner, prerun, and onboard.
set -uo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
. "$ROOT/tests/lib/smoke-helpers.sh"

echo "== ★ a key whose item lost its heading must not register =="
# Measured: a still-running make-pass held its redirect open and clobbered a key
# mid-write. K1's heading was destroyed. The old checks were file-global ("a K
# appears somewhere, a severity word appears somewhere") and both passed, because
# the Scoring rules section still mentions K1 in prose. doctor said "ok, 2 key
# items" and three graded runs scored a BLOCKING item with no severity at all,
# so the slot verdict came off the wrong denominator.
D=$(case_dir key_validate)
mkdir -p "$D/state/keys" "$D/state/passes.d"
cat > "$D/state/keys/broken.md" <<'K'
# Answer key for deadbeef (a thing)

## The key

### K2 - SHOULD-FIX - this heading survived

body text

## Scoring rules

- K1 is a HIT only if the review claims the thing.
K
printf 'broken|deadbeef|%s|HEAD~1|keys/broken.md\n' "$D/src" > "$D/state/passes.d/broken.meta"
OUT=$(run_cadre "$D" add-pass broken)
check "add-pass refuses the mangled key"  "grep -q 'not gradeable' <<<\"\$OUT\""
check "it names the orphaned item"        "grep -q 'K1 is referenced' <<<\"\$OUT\""
check "nothing was registered"            "! grep -q '^broken|' '$D/state/passes.conf' 2>/dev/null"

cat > "$D/state/keys/broken.md" <<'K'
# Answer key for deadbeef (a thing)

## The key

### K1 - the heading lost its severity word

body text
K
OUT=$(run_cadre "$D" add-pass broken)
check "a severity-less heading is refused" "grep -q 'no BLOCKING/SHOULD-FIX/NIT' <<<\"\$OUT\""

echo "== ★ a judge that did not read the review must not be scored =="
# Measured on a private pass: a reviewer stated SEVEN findings, its own first
# heading reading "1. blocking - autosave shows Saved without a successful
# save", and the judge returned verdict "no defects found" with extras []. Its
# two key items really were misses, so the run scored plausibly while `extras`
# -- the only record of a reviewer finding a real defect the key never asked
# about -- was silently zeroed. Over the 45 runs graded before this existed it
# fires exactly once, and never on a run that credited a key item.
J=$(mktemp -d -p "$SANDBOX")
# The two shapes reviewers actually emit, one per file.
cat > "$J/grok.md" <<'R'
### 1. blocking - autosave shows Saved without a successful save
### 2. should-fix - status changes ignore current state
### 3. nit - badge keys on the wrong string
R
cat > "$J/codex.md" <<'R'
1. **blocking** - [wizard.tsx:179](x): the UI reports a save that failed.
2. **should-fix** - [repo.ts:449](x): versions collide after a delete.
R
cat > "$J/one.md" <<'R'
### 1. blocking - the only thing this review says
R
mkjson() { printf '%s' "$1" > "$J/g.json"; }

mkjson '{"items":{"K1":"MISS","K2":"MISS"},"extras":[],"unusable":false}'
check "silent zeroing is caught"        "judge_incoherent '$J/g.json' '$J/grok.md'"
check "and in the other review shape"   "judge_incoherent '$J/g.json' '$J/codex.md'"
# The check must also NOT fire, or it is a blanket ban on empty extras. Every
# other empty-extras run in the corpus looked like one of these three.
check "one stated finding is not enough" "! judge_incoherent '$J/g.json' '$J/one.md'"
mkjson '{"items":{"K1":"HIT","K2":"MISS"},"extras":[],"unusable":false}'
check "a credited key item clears it"   "! judge_incoherent '$J/g.json' '$J/grok.md'"
mkjson '{"items":{"K1":"DEFER","K2":"MISS"},"extras":[],"unusable":false}'
check "a DEFER means it read the review" "! judge_incoherent '$J/g.json' '$J/grok.md'"
mkjson '{"items":{"K1":"MISS","K2":"MISS"},"extras":["something else"],"unusable":false}'
check "a listed extra clears it"        "! judge_incoherent '$J/g.json' '$J/grok.md'"
# A review with no findings and a judge that found none agree. That is a clean
# no-defects run, not an incoherent one.
: > "$J/empty.md"; echo "Nothing to flag." >> "$J/empty.md"
mkjson '{"items":{"K1":"MISS"},"extras":[],"unusable":false}'
check "an honest no-defects run passes" "! judge_incoherent '$J/g.json' '$J/empty.md'"
check "counts numbered-bold findings"   "[ \$(review_findings '$J/codex.md') -ge 2 ]"

echo "== ★ one finding cannot be credited to two key items =="
# Greedy 1:1, stolen from mountainowl/bubo. Scoring is per key item, so N copies
# of one finding already credit an item once -- the open direction is ONE vague
# sentence credited against SEVERAL items. `quotes` is the reviewer's verbatim
# sentence behind each credit, so the same sentence under two items IS the
# collision, with no schema change.
qc() { printf '%s' "$1" > "$J/qc.json"; quote_collisions "$J/qc.json" | tr '\n' ' '; }

check "same sentence under two items collides" \
  "[ \"\$(qc '{\"items\":{\"K1\":\"HIT\",\"K2\":\"MISS\",\"K3\":\"HIT\"},\"quotes\":{\"K1\":\"the handler swallows it\",\"K2\":\"\",\"K3\":\"the handler swallows it\"}}')\" = 'K1 K3 ' ]"
check "distinct sentences do not collide" \
  "[ -z \"\$(qc '{\"items\":{\"K1\":\"HIT\",\"K2\":\"HIT\"},\"quotes\":{\"K1\":\"one thing\",\"K2\":\"a different thing\"}}')\" ]"
# ★ The whitespace normalisation is the point: a judge copying verbatim out of a
# wrapped review reproduces the same sentence with different line breaks, and an
# exact-string compare would miss the collision it exists to catch.
check "wrapping differences still collide" \
  "[ \"\$(qc '{\"items\":{\"K1\":\"HIT\",\"K2\":\"HIT\"},\"quotes\":{\"K1\":\"the handler   swallows\\nit\",\"K2\":\"the handler swallows it\"}}')\" = 'K1 K2 ' ]"
# ★ MUTATION-CHECKED: this is the test that dies if the empty-quote filter is
# deleted. Both items are CREDITED, so the HIT/DEFER select does not exclude
# them -- only `select(.q != "")` keeps two unquoted credits from grouping
# together. grade.sh reports an unquoted credit already; it must not also be
# scored as double-counting.
check "two unquoted credits do not collide" \
  "[ -z \"\$(qc '{\"items\":{\"K1\":\"HIT\",\"K2\":\"HIT\"},\"quotes\":{\"K1\":\"\",\"K2\":\"\"}}')\" ]"
check "a missing quotes map is not a collision" \
  "[ -z \"\$(qc '{\"items\":{\"K1\":\"HIT\",\"K2\":\"HIT\"}}')\" ]"
# A MISS is not a credit, so a stray quote on one cannot consume a finding.
check "an uncredited item is not eligible" \
  "[ -z \"\$(qc '{\"items\":{\"K1\":\"HIT\",\"K2\":\"MISS\"},\"quotes\":{\"K1\":\"same words\",\"K2\":\"same words\"}}')\" ]"
# A DEFER located the item and weighed it, so it consumes a finding exactly as a
# HIT does -- and a collided DEFER must stop reaching the disqualification path.
check "a DEFER collides with a HIT" \
  "[ \"\$(qc '{\"items\":{\"K1\":\"HIT\",\"K2\":\"DEFER\"},\"quotes\":{\"K1\":\"same words\",\"K2\":\"same words\"}}')\" = 'K1 K2 ' ]"
# ★ The collision branch must not reuse the judge-split sentence. Judges can
# agree perfectly and still both double-credit, so "the judges read this item
# differently" would be a false statement about the report's own finding.
check "collision has its own reason text" \
  "grep -q 'credited to a sentence that also credits another item' '$ROOT/lib/cadre/benchmark/grade.py'"
check "and does not reuse the split wording" \
  "[ \$(grep -c 'judges read this item differently' '$ROOT/lib/cadre/benchmark/grade.py') -eq 1 ]"

echo "== ★ the open track counts findings, and never derives one ratio =="
# The keyed score measures agreement with the one fix an author happened to ship.
# Measured on a real 1,842-line commit: a reviewer scored 0/2 on the key while
# stating five real defects, one of which the author later shipped a repair for.
# So the key is a FLOOR and this track measures the rest of the review.
A=$(mktemp -d -p "$SANDBOX")
mkadj() { printf '%s' "$1" > "$A/a.json"; }
cnt() { jq -r "[.findings[]? | select($1)] | length" "$A/a.json"; }

mkadj '{"findings":[
 {"claim":"drops a write","verdict":"REAL","scope":"change","severity":"blocking"},
 {"claim":"stale badge","verdict":"REAL","scope":"change","severity":"nit"},
 {"claim":"repo has no tests","verdict":"REAL","scope":"repo","severity":"should-fix"},
 {"claim":"guard is missing","verdict":"FALSE","scope":null,"severity":null},
 {"claim":"could be cleaner","verdict":"UNFALSIFIABLE","scope":null,"severity":null}],
 "unusable":false}'
check "real-and-specific counted"    "[ \$(cnt '.verdict==\"REAL\" and .scope==\"change\"') -eq 2 ]"
# ★ A repo-wide finding must NOT land in the headline count. "there are no tests"
# is true, and every candidate can say it without reading the diff, so counting it
# as value inflates every agent equally and compresses the metric -- the same way
# a ceiling pass does.
check "repo-wide split out"          "[ \$(cnt '.verdict==\"REAL\" and .scope!=\"change\"') -eq 1 ]"
check "false counted"                "[ \$(cnt '.verdict==\"FALSE\"') -eq 1 ]"
check "unfalsifiable counted"        "[ \$(cnt '.verdict==\"UNFALSIFIABLE\"') -eq 1 ]"

# A malformed adjudicator reply must be UNUSABLE, not a silent zero. Three separate
# judge failure modes were measured in one day; a fourth model call gets the same
# distrust. Silence and "found nothing" are different facts.
printf 'I think the first one looks fine, honestly.' > "$A/prose.txt"
extract_json < "$A/prose.txt" > "$A/b.json" 2>/dev/null
check "unparseable reply is not JSON" "! jq -e '.findings' '$A/b.json' >/dev/null 2>&1"
mkadj "$ADJ_UNUSABLE"
check "the UNUSABLE shape parses"     "[ \$(jq -r '.unusable' '$A/a.json') = true ]"
check "and carries no findings"       "[ \$(cnt 'true') -eq 0 ]"

# A review with zero findings is a real result, not an error: nothing to adjudicate
# and nothing wrong with the run.
mkadj '{"findings":[],"unusable":false}'
check "no findings is not unusable"   "[ \$(jq -r '.unusable' '$A/a.json') = false ]"

# ★ A verdict nobody can re-check is worth nothing. Measured the hard way: the first
# real adjudication returned 23 real / 0 false and there was NO field to audit it
# with, because the prompt asked for citations and the schema had nowhere to put
# them. Counting evidence-less verdicts silently would have made an unauditable
# number look as solid as an audited one.
mkadj '{"findings":[
 {"claim":"a","verdict":"REAL","scope":"change","severity":"nit","evidence":"src/x.ts:12 does the thing"},
 {"claim":"b","verdict":"REAL","scope":"change","severity":"nit","evidence":""},
 {"claim":"c","verdict":"FALSE","scope":null,"severity":null}],"unusable":false}'
check "evidence-less verdicts counted" "[ \$(jq -r '[.findings[]?|select((.evidence // \"\")==\"\")]|length' '$A/a.json') -eq 2 ]"
check "evidence survives when given"   "jq -e '.findings[0].evidence' '$A/a.json' >/dev/null"

# ★ Two adjudicators over the same review must not collide. Keyed on the candidate
# alone, the second one finds the first one's file, SKIPS its own call, and reports
# the first one's verdicts under its own name -- model B's judgement filed under
# model A. It also silently blocks the only workflow that validates this track:
# run two adjudicators and compare. The adjudicator slug goes in the filename.
check "adj path carries the adjudicator" "grep -q 'by-{asl}.adj.json' '$ROOT/lib/cadre/benchmark/adjudicate.py'"
check "and still carries the candidate"  "grep -q '{csl}-run{n}.by-' '$ROOT/lib/cadre/benchmark/adjudicate.py'"

check "grade path carries the judge"   "grep -q 'by-{js}.grade.json' '$ROOT/lib/cadre/benchmark/grade.py'"
check "report carries the judge"       "grep -q 'report-{sl}-by-{jsl}' '$ROOT/lib/cadre/benchmark/grade.py'"
check "and still carries the candidate" "grep -q '{sl}-run{n}.by-' '$ROOT/lib/cadre/benchmark/grade.py'"
check "judge slug is the full spec"    "grep -q 'jsl = slug(\",\".join(judges))' '$ROOT/lib/cadre/benchmark/grade.py'"

QRAW="$SANDBOX/quota-raw"
printf 'You have exceeded your monthly quota (Request ID: A7C0:222700:5AC15B7)\n' > "$QRAW"
RL="rate_limited '$QRAW'"
check "copilot quota notice reads as limited" "$RL"
printf 'error: failed to run prompt: provider.rate_limit: 429 Your account org-f0b is suspended due to insufficient balance, please recharge your account\n' > "$QRAW"
check "kimi suspension reads as limited"      "$RL"
printf '{"items":{"K1":"HIT"},"extras":[]}\n' > "$QRAW"
check "a real grade does NOT read as limited" "! $RL"
check "grade reports outage, not bad JSON"    "grep -q 'RATE-LIMITED or OUT OF QUOTA' '$ROOT/lib/cadre/benchmark/grade.py'"

check "judge prompt demands quotes"    "grep -q 'quotes' '$ROOT/lib/prompts/judge.md'"

check "rescore grades to a side file"  "grep -q 'gf_new = Path(f\"{gf}.new\")' '$ROOT/lib/cadre/benchmark/grade.py'"
check "and swaps only on success"      "grep -q 'os.replace(gf_new, gf)' '$ROOT/lib/cadre/benchmark/grade.py'"
check "and no longer deletes upfront"  "! grep -q 'gf.unlink()' '$ROOT/lib/cadre/benchmark/grade.py'"

# ★ agy was pinned GRADING-ONLY on two limits that were BOTH misdiagnosed, and the
# pins here outlived the findings. Re-probed 2026-08-02: the "refuses security
# analysis" limit tracks SCOPE, not subject -- the same security wording aimed at a
# bounded target runs fine -- and the "auto-denies its own tool permissions" limit
# was a missing WORKSPACE. `cd` does not set one; --add-dir does, and with it the
# CLI reads a checkout headlessly. So it is now a REVIEWER seat fronting three
# vendor lineages. What must stay pinned is the transport, because the failure mode
# it replaces is silent: see below.
# ★★ ro must DENY, not merely pre-approve. `--allowedTools` allowlists without
# denying anything else, so the claude adapter's "read-only" mode was decorative:
# a candidate held `advisor` (a second, stronger model), `Agent`, and Bash/Edit/
# Write, used the advisor, and said so in its review. That voided every claude
# number in the corpus. grok had the same hole -- --always-approve in every mode.
# codex was the only adapter with a real sandbox. Pinned so ro cannot go hollow again.
check "claude ro denies by name"     "grep -q 'disallowedTools' '$ROOT/agents.d/claude.sh'"
check "claude ro drops operator MCP" "grep -q 'strict-mcp-config' '$ROOT/agents.d/claude.sh'"
# The advisor is NOT in the CLI's tool registry, so --disallowedTools cannot reach
# it; only blanking `advisorModel` does. Verified by probe: null still yields YES.
check "claude ro kills the advisor"  "grep -q 'advisorModel' '$ROOT/agents.d/claude.sh'"
check "claude denies the Agent tool" \
  "awk '/^CLAUDE_DENY=/{f=1} f{print; if(!/\\\\$/) exit}' '$ROOT/agents.d/claude.sh' | grep -qw Agent"
# ...and the deny list must NOT name the advisor. The CLI does not know the name,
# so it warns on STDERR, which run_claude merges into the review. That warning
# landed as line 1 of every claude review in a corpus run -- a contaminant no
# other candidate carried. Denying an unknown name is not defence in depth.
check "deny list omits the advisor" \
  "! awk '/^CLAUDE_DENY=/{f=1} f{print; if(!/\\\\\$/) exit}' '$ROOT/agents.d/claude.sh' \
     | grep -qw advisor"
# Scope to the INVOCATION. Two ways to get this wrong, both hit on the way here:
# `--disallowedTools` contains the substring `allowedTools`, and the adapter's
# notes quote `--allowedTools` by name to explain why it is unsafe. The question
# is only ever whether the flag is passed to the CLI.
check "claude no longer allowlists" \
  "! sed -n '/^run_claude/,/^}/p' '$ROOT/agents.d/claude.sh' | grep -q -- '--allowedTools'"
# ★ The regime is EXECUTION-ALLOWED, SECOND-MODELS-DENIED. The review prompt
# sanctions running targeted tests on every pass, and codex has always executed
# under its read-only sandbox, so denying bash to the other two would invert
# parity rather than restore it. What every candidate must lack is a second
# model: claude's advisor + Workflow, grok's subagents. codex exposes neither.
# ★ #62. The deny list must name grok's OWN built-ins. `edit,write` were
# claude's names; with them in force a ro review created files through
# search_replace on the live bot. bash (run_terminal_command) stays allowed.
check "grok ro denies its real write tools" "grep -q \"disallowed-tools 'search_replace,write'\" '$ROOT/agents.d/grok.sh'"
check "grok ro no longer names claude's tools" "! grep -q \"disallowed-tools 'edit,write\" '$ROOT/agents.d/grok.sh'"
check "grok ro still allows bash" \
  "! grep -q 'run_terminal_command' <<<\"\$(grep disallowed-tools '$ROOT/agents.d/grok.sh' | grep -v '^ *#')\""
check "grok ro kills subagents"      "grep -q -- '--no-subagents' '$ROOT/agents.d/grok.sh'"
# ★ #62. A review the CLI finished but never returned is read back out of the
# pinned session log -- and ONLY when the log says the turn ended and
# completed. The three shapes below are the ones in the corpus: a completed
# text turn (recover), a turn still holding tool_calls (do not), and a turn
# that ended in error (do not).
GS="$SANDBOX/groksessions/%2Ftmp%2Fx"; mkdir -p "$GS/sid-ok" "$GS/sid-mid" "$GS/sid-err" "$GS/sid-noev"
printf '{"type":"user","content":"review"}\n{"type":"assistant","content":"","tool_calls":[{"name":"read_file"}]}\n{"type":"tool_result","content":"x"}\n{"type":"assistant","content":"## Review\\n\\nOne finding.\\n\\nVerdict: ship it"}\n' > "$GS/sid-ok/chat_history.jsonl"
printf '{"type":"phase_changed","phase":"streaming_text"}\n{"type":"turn_ended","outcome":"completed"}\n' > "$GS/sid-ok/events.jsonl"
cp "$GS/sid-ok/events.jsonl" "$GS/sid-mid/events.jsonl"
printf '{"type":"user","content":"review"}\n{"type":"assistant","content":"looking","tool_calls":[{"name":"grep"}]}\n' > "$GS/sid-mid/chat_history.jsonl"
cp "$GS/sid-ok/chat_history.jsonl" "$GS/sid-err/chat_history.jsonl"
printf '{"type":"turn_ended","outcome":"error"}\n' > "$GS/sid-err/events.jsonl"
cp "$GS/sid-ok/chat_history.jsonl" "$GS/sid-noev/chat_history.jsonl"
GR="bash -c \"source '$ROOT/agents.d/grok.sh'; grok_recover '$SANDBOX/groksessions'"
check "grok recover: a completed text turn is the review" "[ \"\$($GR sid-ok\" | tail -1)\" = 'Verdict: ship it' ]"
check "grok recover: found by session id, not newest dir" "grep -q 'One finding' <<< \"\$($GR sid-ok\")\""
check "grok recover: a turn mid tool-call is NOT"          "! $GR sid-mid\" | grep -q ."
check "grok recover: a turn that ended in error is NOT"    "! $GR sid-err\" | grep -q ."
check "grok recover: no events file is NOT"                "! $GR sid-noev\" | grep -q ."
check "grok recover: an unknown id is NOT"                 "! $GR nope\" | grep -q ."
check "grok pins the session it will read"  "grep -q -- '--session-id \"\$sid\"' '$ROOT/agents.d/grok.sh'"
# grok runs the OPERATOR's Claude hooks (settings.json + settings.local.json)
# via its compat path. Measured: a PostToolUse hook fired 28 times inside a
# review. CLAUDE_CONFIG_DIR does not stop it; a HOME without .claude does.
check "grok isolates operator HOME"  "grep -q 'grok_sandbox_home' '$ROOT/agents.d/grok.sh'"
check "and keeps grok auth by link"  "grep -q 'ln -sfn \"\$HOME/.grok\"' '$ROOT/agents.d/grok.sh'"
check "and applies it to both calls" \
  "[ \"\$(grep -c 'HOME=\"\$sbh\"' '$ROOT/agents.d/grok.sh')\" -ge 2 ]"
check "claude ro kills Workflow" \
  "awk '/^CLAUDE_DENY=/{f=1} f{print; if(!/\\\\$/) exit}' '$ROOT/agents.d/claude.sh' | grep -qw Workflow"
check "claude ro still allows Bash" \
  "! awk '/^CLAUDE_DENY=/{f=1} f{print; if(!/\\\\$/) exit}' '$ROOT/agents.d/claude.sh' | grep -qw Bash"
check "grok ro is actually passed"   "[ \"\$(grep -c '\\\${ro\\[@\\]}' '$ROOT/agents.d/grok.sh')\" -ge 2 ]"

check "agy adapter exists"           "[ -f '$ROOT/agents.d/agy.sh' ]"
check "and defines its run function" "grep -q 'run_agy()' '$ROOT/agents.d/agy.sh'"
# ★★ THE pin. `-p` takes the prompt as an argv ARGUMENT, so a bare `agy -p --model X`
# makes "--model" the prompt, eats the flag, and runs the DEFAULT Gemini while the
# result is filed under X. That is a poisoned corpus row that looks like a clean run,
# and it is exactly the corruption the old nomodel_agy() refusal was avoiding rather
# than solving. -p must always receive a non-empty string.
check "agy -p takes a real string"   "grep -q 'agy -p \"\$ptr\"' '$ROOT/agents.d/agy.sh'"
check "and never a bare -p"          "! sed -n '/^run_agy/,/^}/p' '$ROOT/agents.d/agy.sh' | grep -qE '\\-p +--'"
check "and model is passed by array" "grep -q 'm=(--model \"\$model\")' '$ROOT/agents.d/agy.sh'"
# Prompt transport is a FILE. argv dies at ~128KB ("argument list too long") and
# stdin is NOT ingested at all -- a piped codeword comes back as NONE. A panel
# prompt is far past both, so an argv or stdin regression here kills big reviews.
check "and the prompt goes in a file" "grep -q 'PROMPT.md' '$ROOT/agents.d/agy.sh'"
check "and the checkout stays clean"  "grep -q 'add-dir \"\$dir\" --add-dir \"\$pd\"' '$ROOT/agents.d/agy.sh'"
# --add-dir is what sets the workspace; without it the CLI asks which directory you
# mean and reads nothing, which reads downstream as a reviewer that found nothing.
check "and skip-permissions is on"    "grep -q -- '--dangerously-skip-permissions' '$ROOT/agents.d/agy.sh'"
# ★ agy's OWN --print-timeout defaults to 5m0s, inside whatever cadre allows, and
# it gives up on itself without the outer `timeout` ever firing. Measured: a 900s
# TIMEOUT bought nothing when opus returned status=ERROR "timeout waiting for
# response" at 297s, 13k output tokens generated and thrown away, filed as a model
# failure rather than a clock. Unaligned, every long review is capped at 5 minutes.
check "and aligns agy's own timeout" "grep -q -- '--print-timeout \"\${TIMEOUT}s\"' '$ROOT/agents.d/agy.sh'"
check "and parses status not stdout"  "grep -q \"jq -r '.status\" '$ROOT/agents.d/agy.sh'"
check "and names its kind of nothing" "grep -q 'DID NOT COMPLETE' '$ROOT/agents.d/agy.sh'"
check "and exits nonzero on truncation" "grep -q '_TRUNCATED, agy ended' '$ROOT/agents.d/agy.sh'"
# ★ agy FLAKES: the print stream ends status=ERROR with the review already in
# .response, minutes inside both clocks (measured 2026-08-19 and 2026-09-02).
# Under runs=1 that zeroed the pass and `cadre run` aborted the sweep (exit 4).
# The adapter now retries the same model. Driven end-to-end against a fake agy
# so the loop's exclusions are tested as behaviour, not pinned as text.
AF="$SANDBOX/agyfake"; mkdir -p "$AF/bin"
cat > "$AF/bin/agy" <<'FAKE'
#!/bin/sh
# Flaky agy: ERROR until call number $AGYFAKE_OK, SUCCESS from then on. An
# AGYFAKE_SLEEP that outlives the caller's clock stands in for a real hang.
c=$(cat "$AGYFAKE_COUNT" 2>/dev/null || echo 0); c=$((c + 1)); echo "$c" > "$AGYFAKE_COUNT"
[ -n "${AGYFAKE_SLEEP:-}" ] && sleep "$AGYFAKE_SLEEP"
if [ "$c" -lt "${AGYFAKE_OK:-1}" ]; then
  echo "{\"status\":\"ERROR\",\"response\":\"partial review $c\"}"
else
  echo '{"status":"SUCCESS","response":"full review"}'
fi
FAKE
chmod +x "$AF/bin/agy"
# run_agy with the adapter's variable contract set the way agentcall sets it.
agyfake() {  # $1 = AGYFAKE_OK, $2 = TIMEOUT, rest = extra env
  rm -f "$AF/n" "$AF/meta"
  # A user's shell startup can reset PATH and select the real CLI. Keep this
  # fixture's home empty as well as its environment so it always runs the fake.
  env -i PATH="$AF/bin:$PATH" HOME="$AF" AGYFAKE_COUNT="$AF/n" AGYFAKE_OK="$1" "${@:3}" \
    bash -c "TIMEOUT=$2; DRY=; dir='$AF'; model=''; prompt='review this'; CADRE_RUN_META='$AF/meta'
             source '$ROOT/agents.d/agy.sh'; run_agy; echo \"rc=\$?\"" > "$AF/out" 2>&1 < /dev/null
  # ★ </dev/null is not decoration. GNU timeout runs its child in a background
  # process group, and with this suite's inherited stdin the fake never ran at
  # all: every case sat out the full clock and filed "DID NOT COMPLETE". The
  # real path is immune (agentcall's stdin is the prompt file, at EOF).
}
# ★ The review is compared WHOLE, not grepped: a stale attempt-1 line surviving
# in $out, or a retry note on stderr, would both be invisible to a positive grep.
agyfake 2 60
check "agy retry: flake then SUCCESS is a clean pass"  "[ \"\$(cat '$AF/out')\" = \$'full review\\nrc=0' ]"
check "agy retry: took exactly two attempts"           "[ \"\$(cat '$AF/n')\" = 2 ]"
check "agy retry: attempts recorded in run meta"       "grep -qx 'attempts=2' '$AF/meta'"
agyfake 1 60
check "agy retry: SUCCESS first time = one call"       "[ \"\$(cat '$AF/n')\" = 1 ] && grep -qx 'attempts=1' '$AF/meta'"
agyfake 9 60
check "agy retry: gives up after CADRE_AGY_RETRIES (3)" "[ \"\$(cat '$AF/n')\" = 3 ]"
check "agy retry: and the LAST partial is kept, marked" "[ \"\$(cat '$AF/out')\" = \$'partial review 3\\n\\n_TRUNCATED, agy ended with status=ERROR (exit 0); this review is INCOMPLETE, not a clean pass._\\nrc=1' ]"
agyfake 9 60 CADRE_AGY_RETRIES=1
check "agy retry: CADRE_AGY_RETRIES=1 disables it"     "[ \"\$(cat '$AF/n')\" = 1 ]"
agyfake 9 60 CADRE_AGY_RETRIES=0
check "agy retry: CADRE_AGY_RETRIES=0 is one call too" "[ \"\$(cat '$AF/n')\" = 1 ]"
# A knob that is not a number falls back to the default and prints NOTHING
# into the review (bash's arithmetic error would otherwise land there).
agyfake 2 60 CADRE_AGY_RETRIES=lots
check "agy retry: a non-numeric knob = default, silent" "[ \"\$(cat '$AF/n')\" = 2 ] && [ \"\$(cat '$AF/out')\" = \$'full review\\nrc=0' ]"
# The outer clock firing is a hang, not a flake: no retry, and the nothing is named.
agyfake 2 1 AGYFAKE_SLEEP=5
check "agy retry: cadre's timeout is NOT retried"      "[ \"\$(cat '$AF/n')\" = 1 ] && grep -q 'DID NOT COMPLETE, agy hit the 1s timeout' '$AF/out'"
# agy's OWN clock firing looks like ERROR inside the outer timeout. An attempt
# that used most of TIMEOUT (here 2.5s of 3, past the 90% line) is not retried
# either, or one slow pass would run three times the budget.
agyfake 9 3 AGYFAKE_SLEEP=2.5
check "agy retry: an attempt that ate the clock is NOT retried" "[ \"\$(cat '$AF/n')\" = 1 ] && grep -q '_TRUNCATED, agy ended with status=ERROR' '$AF/out'"
check "agy retry: loop is env-tunable"                 "grep -q 'CADRE_AGY_RETRIES:-3' '$ROOT/agents.d/agy.sh'"
check "agy retry: pass_runner copies the count onto the record" "grep -q '\"adapter_attempts\":' '$ROOT/lib/cadre/benchmark/pass_runner.py'"
# ⚠️ ro is UNENFORCED here and the adapter must keep saying so. --mode plan does NOT
# block writes (measured: it created the file anyway), and skip-permissions is
# mandatory for it to read at all. Containment is cadre's disposable checkout, not
# the seat. An unenforced mode that stops declaring itself is the claude-advisor bug.
check "and declares ro unenforced"   "grep -q 'ro IS UNENFORCED' '$ROOT/agents.d/agy.sh'"
check "and no longer claims grading-only" "! grep -q 'GRADING ONLY' '$ROOT/agents.d/agy.sh'"
check "and no longer refuses models"      "! grep -q 'nomodel_agy()' '$ROOT/agents.d/agy.sh'"

check "keygen demands a named mechanism"  "grep -q 'NAME the specific mechanism' '$ROOT/lib/prompts/keygen.md'"
check "and rules on the other-guard case" "grep -q 'DIFFERENT mechanism earns credit' '$ROOT/lib/prompts/keygen.md'"
check "and prefers artifacts to ideas"    "grep -q 'names an ARTIFACT' '$ROOT/lib/prompts/keygen.md'"
check "and says a MISS needs no quote" "grep -q 'for a MISS' '$ROOT/lib/prompts/judge.md'"
check "and refuses paraphrase"         "grep -q 'paraphrase' '$ROOT/lib/prompts/judge.md'"
check "and says no sentence means MISS" "grep -q 'cannot find a sentence' '$ROOT/lib/prompts/judge.md'"
check "grade prints the quote"         "grep -q 'quotes' '$ROOT/lib/cadre/benchmark/grade.py'"
check "and marks an unquoted HIT"      "grep -q 'credited with NO quote' '$ROOT/lib/cadre/benchmark/grade.py'"
# The extraction must survive a real payload, a missing quote, and the multi-line
# strings judges actually emit -- a raw newline in the report breaks the run's line.
QJ="$SANDBOX/q.json"
printf '%s' '{"items":{"K1":"HIT"},"quotes":{"K1":"the route\n  honors  neither guard"}}' > "$QJ"
check "quote is whitespace-collapsed" \
  "[ \"\$(jq -r '(.quotes.K1 // \"\") | gsub(\"\\\\s+\"; \" \")' '$QJ')\" = 'the route honors neither guard' ]"
printf '%s' '{"items":{"K1":"HIT"}}' > "$QJ"
check "a missing quotes block is empty, not null" \
  "[ -z \"\$(jq -r '(.quotes.K1 // \"\") | gsub(\"\\\\s+\"; \" \")' '$QJ')\" ]"
check "and says it is not about the candidate" "grep -q 'NOT a fact about the candidate' '$ROOT/lib/cadre/benchmark/grade.py'"

# The command must refuse rather than quietly reuse the judge. The judge only ever
# sees review text and a key; ruling on whether code contains a defect needs the repo.
OUT=$(CADRE_HOME="$SANDBOX/adjhome" CADRE_JUDGE=good CADRE_ADJUDICATOR= \
      "$ROOT/bin/cadre" adjudicate somecandidate 2>&1 || true)
check "refuses without an adjudicator" "grep -q 'CADRE_ADJUDICATOR' <<<\"\$OUT\""
check "and says why it is not the judge" "grep -q 'never sees\|never the repository' <<<\"\$OUT\""

echo "== ★ an empty shortlist must say WHICH filter emptied it =="
# Measured on a 1004-commit repo: all 200 fix-shaped commits died on the
# test-change filter, and `cadre setup` printed a bare header followed by
# "Pick a row where...". There were no rows. The tally goes to stderr so the
# TSV on stdout stays parseable.
mk_fix_repo() {  # mk_fix_repo <src-dir> <with-test 0|1>
  local s="$1" t="$2"
  printf 'function a(){return 1}\n' > "$s/lib.js"
  git -C "$s" add -A; git -C "$s" commit -qm "feat: add a"
  printf 'function a(){return 2}\n' > "$s/lib.js"
  if [ "$t" = 1 ]; then mkdir -p "$s/test"; printf 'a()\n' > "$s/test/lib.test.js"; fi
  git -C "$s" add -A; git -C "$s" commit -qm "fix: a returned the wrong value"
}

D=$(case_dir miner_notest); S="$D/src"
mk_fix_repo "$S" 0
OUT=$(run_cadre "$D" setup "$S" 20)
check "the tally names the test filter"   "grep -q 'the fix changed no test file' <<<\"\$OUT\""
check "it says nothing survived"          "grep -q 'NOTHING SURVIVED' <<<\"\$OUT\""
check "it points at make-pass instead"    "grep -q 'cadre make-pass <label> <repo-dir>' <<<\"\$OUT\""
check "it does NOT say to pick a row"     "! grep -qi 'pick a row' <<<\"\$OUT\""

D=$(case_dir miner_withtest); S="$D/src"
mk_fix_repo "$S" 1
OUT=$(run_cadre "$D" setup "$S" 20)
check "a qualifying pair is kept"         "grep -q 'kept 1 of' <<<\"\$OUT\""
check "and the next step is offered"      "grep -q 'Pick a row' <<<\"\$OUT\""
check "the tally stays OUT of the tsv"    "! grep -q 'Dropped:' '$D/state/shortlist-src.tsv'"
check "the tsv has a header and one row"  "[ \$(wc -l < '$D/state/shortlist-src.tsv') -eq 2 ]"

echo "== ★ the preflight must not refuse a repo over a folder name or a config file =="
# Both of these were live and both refused a whole real repo on its first run.
# `-name 'credentials'` with no -type f matched the Next.js route DIRECTORY
# src/app/.../credentials/, and `.npmrc` was matched on filename alone -- so
# `package-lock=false`, the most common .npmrc there is, failed every Node repo.
P=$(mktemp -d)
mkdir -p "$P/src/app/integrations/credentials"
echo 'export default 1' > "$P/src/app/integrations/credentials/page.tsx"
echo 'package-lock=false' > "$P/.npmrc"
OUT=$(secrets_preflight "$P" 2>&1); RC=$?
check "benign .npmrc + credentials/ dir accepted" "[ $RC -eq 0 ]"
check "and it says nothing at all"                "[ -z \"\$OUT\" ]"

printf '//registry.npmjs.org/:_authToken=abc123\n' > "$P/.npmrc"
OUT=$(secrets_preflight "$P" 2>&1); RC=$?
check "an .npmrc carrying a token IS refused"     "[ $RC -eq 3 ]"
check "and it names the file"                     "grep -q '.npmrc' <<<\"\$OUT\""

P2=$(mktemp -d); echo 'API_TOKEN=x' > "$P2/.env"
OUT=$(secrets_preflight "$P2" 2>&1); RC=$?
check "a .env is still refused on the name alone" "[ $RC -eq 3 ]"
rm -rf "$P" "$P2"

echo "== ★ CADRE_HOME inside or EQUAL TO the reviewed repo is refused =="
D=$(case_dir nested_home); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
mkdir -p "$S/.cadre/keys"; echo "K1 the answer" > "$S/.cadre/keys/secret.md"
OUT=$(CADRE_HOME="$S/.cadre" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      PATH="$D/bin:$PATH" "$ROOT/bin/cadre" review --roster good --base main "$S" 2>&1)
check "nested CADRE_HOME refused"     "grep -q 'sits inside it' <<<\"\$OUT\""
# ★ is_inside returns false for identical paths, so exact equality needs its own
# test: CADRE_HOME="$repo" used to sail through and copy state into the checkout.
OUT=$(CADRE_HOME="$S" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      PATH="$D/bin:$PATH" "$ROOT/bin/cadre" review --roster good --base main "$S" 2>&1)
check "CADRE_HOME == repo refused"    "grep -q 'sits inside it' <<<\"\$OUT\""
OUT=$(CADRE_HOME="$D/state" CADRE_WORK="$S" CADRE_AGENTS_D="$D/agents.d" \
      PATH="$D/bin:$PATH" "$ROOT/bin/cadre" review --roster good --base main "$S" 2>&1)
check "CADRE_WORK == repo refused"    "grep -q 'sits inside it' <<<\"\$OUT\""

echo "== ★ sha256 source repo =="
if git init -q --object-format=sha256 "$SANDBOX/fmtprobe" 2>/dev/null; then
  D=$(case_dir sha256); rm -rf "$D/src"
  git init -q --object-format=sha256 "$D/src"; S="$D/src"
  git -C "$S" config user.email t@example.com; git -C "$S" config user.name t
  echo orig > "$S/app.js"; git -C "$S" add -A; git -C "$S" commit -qm base
  git -C "$S" branch -M main; git -C "$S" checkout -qb feature
  echo x >> "$S/app.js"; git -C "$S" commit -qam f; echo dirty >> "$S/app.js"
  OUT=$(run_cadre "$D" review --roster good --base main "$S")
  check "sha256 repo reviews cleanly" "grep -q '1 ok' <<<\"\$OUT\""
else
  echo "  skip sha256 (this git does not support it)"
fi

echo "== ★ manifest survives a source gc =="
D=$(case_dir gc_manifest); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
echo dirty >> "$S/app.js"; echo new > "$S/extra.js"
OUT=$(run_cadre "$D" review --roster good --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
BT=$(grep '^base-tree:' "$R/manifest.txt" | awk '{print $2}')
RT=$(grep '^reviewed-tree:' "$R/manifest.txt" | awk '{print $2}')
check "manifest records both trees"  "[ -n '$BT' ] && [ -n '$RT' ] && [ '$RT' != unknown ]"
check "base tree survives a gc"      "git -C '$S' reflog expire --expire=now --all >/dev/null 2>&1; git -C '$S' gc --prune=now -q >/dev/null 2>&1; git -C '$S' cat-file -e '$BT^{tree}' 2>/dev/null"

echo "== default base resolution =="
# Every other case passes --base. This is the path a real user hits first.
D=$(case_dir defaultbase); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster good "$S")
check "falls back to main with no origin" "grep -q 'base: main' <<<\"\$OUT\""
check "and completes the run"             "grep -q '1 ok' <<<\"\$OUT\""

echo "== ★ deterministic pre-pass (--prerun) =="
# No --prerun: the placeholder must not survive into a reviewer's brief.
D=$(case_dir prerun_off); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster good --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "no leftover placeholder"      "! grep -q 'TEST_RESULT' '$R/prompt.txt'"
check "no prerun line in manifest"   "! grep -q '^prerun:' '$R/manifest.txt'"

# Passing command: the transcript reaches the prompt and the manifest.
D=$(case_dir prerun_pass); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster good --base main --prerun 'echo all green' "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "prerun transcript written"    "[ -s '$R/prerun.md' ]"
check "exit 0 in the brief"          "grep -q 'exit 0' '$R/prompt.txt'"
check "output in the brief"          "grep -q 'all green' '$R/prompt.txt'"
check "manifest records the command" "grep -q '^prerun: *exit 0 | echo all green' '$R/manifest.txt'"

# ★ Failing command: reviewers must be told the suite is RED. The whole point
# of the pre-pass is the case where the deterministic signal disagrees with a
# panel that would otherwise call the change clean.
D=$(case_dir prerun_fail); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster good --base main --prerun 'echo boom; exit 3' "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "non-zero exit in the brief"   "grep -q 'exit 3' '$R/prompt.txt'"
check "failure output carried"       "grep -q 'boom' '$R/prompt.txt'"
check "run still completed"          "grep -q '1 ok' <<<\"\$OUT\""
check "warned on the console"        "grep -q 'pre-pass exit 3' <<<\"\$OUT\""

# ★ An & in test output. awk's gsub reads & in the replacement as "the matched
# text", so splicing this with gsub would silently corrupt the transcript.
D=$(case_dir prerun_amp); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster good --base main --prerun 'echo "a && b"' "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "ampersand output intact"      "grep -qF 'a && b' '$R/prompt.txt'"

# ★ The pre-pass is arbitrary code next to the answer keys. It gets the same
# environment scrub the reviewers get, or a build script that dumps its env
# writes CADRE_HOME into a transcript handed to the whole panel.
D=$(case_dir prerun_env); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster good --base main \
        --prerun 'echo "HOME_IS:[${CADRE_HOME:-unset}] WORK_IS:[${CADRE_WORK:-unset}]"' "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "CADRE_HOME scrubbed from prerun" "grep -q 'HOME_IS:\[unset\]' '$R/prompt.txt'"
check "CADRE_WORK scrubbed from prerun" "grep -q 'WORK_IS:\[unset\]' '$R/prompt.txt'"

# A multi-line command must not split the manifest into bogus rows.
D=$(case_dir prerun_multiline); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster good --base main --prerun 'echo one
echo two' "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "manifest stays one line per field" "[ \$(wc -l < '$R/manifest.txt') -eq \$(grep -c ':' '$R/manifest.txt') ]"

# ★ A command that cannot run is a refusal, not a finding. Feeding the panel
# "exit 127" as though it were a test result is worse than not measuring.
D=$(case_dir prerun_bad); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster good --base main --prerun 'no-such-command-xyz' "$S")
check "unrunnable prerun refuses"    "grep -q 'could not be executed' <<<\"\$OUT\""
check "and produced no review"       "[ -z \"\$(ls -A '$D/state/reviews' 2>/dev/null)\" ]"

# ★ The pre-pass runs in a THROWAWAY copy. Artifacts it drops must not reach a
# reviewer, or every panel diffs a tree that has been built in.
D=$(case_dir prerun_clean); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster good --base main --prerun 'echo art > build-artifact.txt' "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
G=$(ls "$R"/good-*.md 2>/dev/null | head -1)
check "artifact not in the checkout" "! grep -q 'build-artifact' '$G'"
check "artifact not in source repo"  "[ ! -e '$S/build-artifact.txt' ]"
check "work dir still cleaned"       "[ -z \"\$(ls -A '$D/work')\" ]"

echo "== ★ install-aware adapter listing =="
# An adapter ships for every CLI cadre knows about. Unmarked, the list reads as
# a wall of caveats about tools you do not have.
D=$(case_dir installed)
printf 'run_phantom() { echo x; }\n' > "$D/agents.d/phantom.sh"   # adapter, no binary
LIST=$(CADRE_HOME="$D/state" CADRE_AGENTS_D="$D/agents.d" PATH="$D/bin:$PATH" "$ROOT/bin/agentcall" --list)
INST=$(CADRE_HOME="$D/state" CADRE_AGENTS_D="$D/agents.d" PATH="$D/bin:$PATH" "$ROOT/bin/agentcall" --installed)
check "installed adapter marked"   "grep -q '^✓ good ' <<<\"\$LIST\""
check "absent adapter marked"      "grep -q '^· phantom' <<<\"\$LIST\""
check "--installed lists good"     "grep -qx good <<<\"\$INST\""
check "--installed omits phantom"  "! grep -qx phantom <<<\"\$INST\""
# The mark is its own field: printf pads by BYTES and ✓ is three of them, so
# folding it into the name column shifts installed rows against the rule.
check "columns still line up"      "[ \$(grep -c '^. [a-z0-9]* *(no notes)' <<<\"\$LIST\") -ge 1 ]"

echo "== ★ a judge may be an adapter that is not named after its binary =="
# cursor's adapter runs `agent`, kiro's runs `kiro-cli`. need_judge tested the
# ADAPTER name with command -v, so CADRE_JUDGE=cursor died as "not installed"
# while `agent` sat on the user's PATH -- a failure that names a tool they can
# see. Found by cursor:composer-2.5 reviewing the commit that fixed the same
# bug at two OTHER call sites. There is one copy of the check now.
printf 'bin_renamed() { echo good; }\nrun_renamed() { echo x; }\n' > "$D/agents.d/renamed.sh"
INST=$(CADRE_HOME="$D/state" CADRE_AGENTS_D="$D/agents.d" PATH="$D/bin:$PATH" "$ROOT/bin/agentcall" --installed)
check "--installed follows bin_ override" "grep -qx renamed <<<\"\$INST\""
jrun() {
  CADRE_HOME="$D/state" CADRE_AGENTS_D="$D/agents.d" PATH="$D/bin:$PATH" \
    CADRE_JUDGE="$1" "$ROOT/bin/cadre" grade nosuchagent 2>&1
}
OUT=$(jrun renamed);       check "renamed judge accepted"   "! grep -q 'not installed' <<<\"\$OUT\""
OUT=$(jrun renamed:a/b);   check "and with a model attached" "! grep -q 'not installed' <<<\"\$OUT\""
# The check still has to REJECT, or it is not a check.
OUT=$(jrun phantom);       check "adapter with no binary rejected" "grep -q \"'phantom' is not installed\" <<<\"\$OUT\""
OUT=$(jrun nosuchjudge);   check "unknown judge rejected"    "grep -q 'not installed' <<<\"\$OUT\""

echo "== ★ no roster names what you actually have =="
# 'cadre panel --save' needs graded passes. Sending a first-time user there is
# sending them down the one path that is closed to them.
D=$(case_dir noroster); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --base main "$S" || true)
check "suggests a runnable command" "grep -q 'cadre review --roster' <<<\"\$OUT\""
check "names an installed adapter"  "grep -q 'good' <<<\"\$OUT\""
check "still mentions panel --save" "grep -q 'panel --save' <<<\"\$OUT\""

# With nothing installed there is nothing to suggest, so say that instead.
D=$(case_dir noagents); S="$D/src"
rm -f "$D"/bin/*
OUT=$(CADRE_HOME="$D/state" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      PATH="$D/bin:/usr/bin:/bin" "$ROOT/bin/cadre" review --base main "$S" 2>&1 || true)
check "empty box says so"           "grep -q 'none of cadre.s adapters' <<<\"\$OUT\""

echo "== ★ one-reviewer nudge (data, not a warning) =="
D=$(case_dir nudge)
# Everything except `good`, by exclusion rather than by name: this listed the
# stubs to delete, so adding a stub anywhere else in this file silently gave the
# case two reviewers and the nudge stopped firing.
find "$D/bin" -type f ! -name good -delete
find "$D/agents.d" -type f ! -name good.sh ! -name pireview.sh -delete
OUT=$(env -i PATH="$D/bin:/usr/bin:/bin" CADRE_HOME="$D/state" CADRE_WORK="$D/work" \
        CADRE_AGENTS_D="$D/agents.d" "$ROOT/bin/cadre" doctor 2>&1); RC=$?
check "nudge shown at one reviewer" "grep -q 'one reviewer installed' <<<\"\$OUT\""
# ★ Data, and CADRE'S OWN data. The nudge used to lead with a borrowed
# preprint's coverage percentages, which cadre neither produced nor reproduces --
# citing them is fine, resting the pitch on them is not. Its own scaffolding
# result is a real measurement it owns, and it stays concrete rather than
# becoming a lecture about panels.
check "nudge carries evidence"      "grep -q 'bug the other two missed' <<<\"\$OUT\""
check "nudge owns its sample size"  "grep -q 'not a sample size' <<<\"\$OUT\""
check "borrowed numbers not the pitch" "! grep -q '47% at one' <<<\"\$OUT\" && ! grep -q '56.8' <<<\"\$OUT\""
check "doctor still exits 0"        "[ $RC -eq 0 ]"
# Two installed reviewers is a panel; do not nag.
D=$(case_dir nonudge)
rm -f "$D/bin/trunc" "$D/agents.d/trunc.sh"
OUT=$(env -i PATH="$D/bin:/usr/bin:/bin" CADRE_HOME="$D/state" CADRE_WORK="$D/work" \
        CADRE_AGENTS_D="$D/agents.d" "$ROOT/bin/cadre" doctor 2>&1)
check "no nudge at two reviewers"   "! grep -q 'one reviewer installed' <<<\"\$OUT\""

echo "== ★ onboard prints, and never handles a key =="
D=$(case_dir onboard)
ON=$(CADRE_HOME="$D/state" CADRE_AGENTS_D="$D/agents.d" PATH="$D/bin:/usr/bin:/bin" \
       "$ROOT/bin/cadre" onboard 2>&1)
BR=$(CADRE_HOME="$D/state" CADRE_AGENTS_D="$D/agents.d" PATH="$D/bin:/usr/bin:/bin" \
       "$ROOT/bin/cadre" onboard --brief 2>&1)
check "onboard names what you have"  "grep -q 'You have installed: .*good' <<<\"\$ON\""
check "onboard points at the doc"    "grep -q 'FREE-PANEL.md' <<<\"\$ON\""
# opencode is absent from this PATH, and two of the three routes need it.
check "warns opencode is missing"    "grep -q 'opencode is not installed' <<<\"\$ON\""
# ★ The brief must tell the agent to use a PLACEHOLDER. An onboarding flow that
# has an agent handle the real key is a credential path wearing a helper's coat.
check "brief demands a placeholder"  "grep -qF '{env:PROVIDER_API_KEY}' <<<\"\$BR\""
check "brief forbids asking for it"  "grep -q 'Do NOT ask me for the key' <<<\"\$BR\""
check "brief warns off repo .env"    "grep -q \"repo's .env\" <<<\"\$BR\""
check "onboard rejects bad options"  "! CADRE_HOME='$D/state' '$ROOT/bin/cadre' onboard --nope >/dev/null 2>&1"
# It prints and exits. Writing config or touching a key is the one thing it
# must never do, so no run of it may create anything under the user's config.
check "onboard wrote nothing"        "[ ! -e '$D/state/reviews' ]"


echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
