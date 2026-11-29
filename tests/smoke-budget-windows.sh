#!/usr/bin/env bash
# Budget vs rate limit vs provider windows, benchmark inconclusive, scoped runs, and positional runs.
set -uo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
. "$ROOT/tests/lib/smoke-helpers.sh"

echo "== ★ a budget refusal is not a rate limit, and the sweep must not grind on =="
# The overnight sweep this section exists for: claude answered "You've hit your
# monthly spend limit" in about a second, and the harness attempted eleven more
# passes over fifty minutes writing 102-byte .failed files. Then run-pass.sh
# exited 0 (it always did), run_gauntlet's `|| return 1` therefore never fired,
# and the driver wrote COMPLETED over a sweep with 3 of 30 reviews. Every link in
# that chain gets a test.
QB="$SANDBOX/budget.txt"
QE="quota_exhausted '$QB'"
printf "You've hit your monthly spend limit · raise it at claude.ai/settings/usage\n" > "$QB"
check "budget: spend limit caught"    "$QE"
check "budget: and it is NOT a rate limit" "! rate_limited '$QB'"
printf '429 Your account org-abc <ak-1> is suspended due to insufficient balance, please recharge your account\n' > "$QB"
check "budget: empty account caught"  "$QE"
# ★ This one matches BOTH. It is the kimi failure, and it burned three backoff
# retries against an account with no balance. Budget has to be asked FIRST.
check "budget: outranks the 429"      "rate_limited '$QB'"
printf 'Error: 429 too many requests, retry-after 30\n' > "$QB"
check "budget: a real 429 is not one" "! $QE"
# ★ A PERIODIC quota, caught on a live probe of copilot while the sweep this
# section was written for was running. It matched rate_limited() -- both via
# `quota (exceeded|exhausted)` and `exceeded your [a-z ]{0,20}quota` -- and so
# earned three backoff retries against a MONTHLY cap, the same kimi failure
# quota_exhausted exists to end, on a second provider. Worse, lib/grade.sh
# already recorded this exact sentence from an earlier session: the matcher was
# written without grepping the repo for the refusals it had already measured.
printf 'You have exceeded your monthly quota (Request ID: AF6C:DC7FE:A333A6)\n' > "$QB"
check "budget: monthly quota caught"  "$QE"
printf 'Request quota exceeded for this billing period.\n' > "$QB"
check "budget: billing period caught" "$QE"
# ★★ THE ONE THAT KEEPS THE TWO FUNCTIONS SEPARATE. agents.d/kiro.sh records
# "Kiro rate limit reached: Request quota exceeded" -- a THROUGHPUT refusal that a
# backoff really does clear. The discriminator is the PERIOD word, not the word
# "quota", so a bare "quota exceeded" must stay on the retry path. Widening the
# budget matcher to catch copilot must not steal this one.
printf 'Kiro rate limit reached: Request quota exceeded\n' > "$QB"
check "budget: bare quota stays a 429" "! $QE"
check "budget: and still retries"      "rate_limited '$QB'"
printf 'blocking: the billing details page leaks a token when payment required.\n' > "$QB"
check "budget: a finding about billing" "$QE"   # matches, but see below
# ...which is exactly why callers ask only about a run classify_run already
# called `failed`. A review is not a failed run, so the words never get asked
# about. Same guard rate_limited has carried since it shipped, same reason.
head -c 2100 /dev/zero | tr '\0' 'x' > "$QB"; printf 'spend limit\n' >> "$QB"
check "budget: too big to be a refusal" "! $QE"

# ★★ A USAGE WINDOW: the third refusal, and the two above prescribed the wrong
# action for it. Found by enumerating what this tool has ACTUALLY been handed
# (`cat ~/.local/state/cadre/*/*.failed | sort | uniq -c`) after a sweep died at
# 26 of 30 reviews -- four minutes before the window it was waiting on reopened.
# Both strings below are verbatim from that corpus, and NEITHER matched either
# existing classifier, so the run failed in two seconds with zero retries.
WC="provider_window_closed '$QB'"
RL="rate_limited '$QB'"
printf "You've hit your session limit · resets 7:10pm (America/New_York)\n" > "$QB"
check "window: session limit caught"   "$WC"
check "window: was NOT a rate limit"   "! $RL"
check "window: was NOT a budget"       "! $QE"
printf "You've hit your weekly limit · resets 5am (America/New_York)\n" > "$QB"
check "window: weekly limit caught"    "$WC"
check "window: weekly is not a budget" "! $QE"
# ★ #61: the reset a window STATES becomes a skip until it lifts. Each phrasing
# in the corpus parses to a real time; anything else is one hour, never a day.
WR="window_reset_epoch '$QB'"
NOW=$(date +%s)
printf 'API error 429: Subscription quota exhausted. Your usage window resets at 2099-01-01T00:00:00Z. (rate_limit_error)\n' > "$QB"
check "window reset: ISO parses to the second"  "[ \$($WR) -eq 4070908800 ]"
printf 'Individual quota reached. Please upgrade your subscription. Resets in 4h22m55s.\n' > "$QB"
check "window reset: relative h/m/s adds up"    "t=\$($WR); [ \$((t - $NOW)) -ge 15770 ] && [ \$((t - $NOW)) -le 15780 ]"
printf "You've hit your session limit · resets 5am (UTC)\n" > "$QB"
check "window reset: clock time lands on 05:00 UTC" "t=\$($WR); [ \$((t % 86400)) -eq 18000 ]"
check "window reset: clock time is in the future"   "t=\$($WR); [ \$t -gt $NOW ] && [ \$((t - $NOW)) -le 86400 ]"
printf 'Usage window closed. Resets in 08m09s.\n' > "$QB"
check "window reset: zero-padded minutes are decimal, not octal" "t=\$($WR); [ \$((t - $NOW)) -ge 485 ] && [ \$((t - $NOW)) -le 493 ]"
printf '[2026-09-05T12:00:00Z] Subscription quota exhausted. Your usage window resets at 2099-01-01T00:00:00Z.\n' > "$QB"
check "window reset: the timestamp beside RESET wins over a log stamp" "[ \$($WR) -eq 4070908800 ]"
printf 'Usage window resets 5am (Etc/GMT+5)\n' > "$QB"
check "window reset: a zone with digits is honoured (05:00 GMT+5 = 10:00 UTC)" "t=\$($WR); [ \$((t % 86400)) -eq 36000 ]"
printf 'Your usage window is closed. Try again later.\n' > "$QB"
check "window reset: unparseable is ONE hour"   "t=\$($WR); [ \$((t - $NOW)) -ge 3595 ] && [ \$((t - $NOW)) -le 3605 ]"
printf 'usage window resets at 2001-01-01T00:00:00Z\n' > "$QB"
check "window reset: a reset in the past is one hour, not a bench" "t=\$($WR); [ \$((t - $NOW)) -ge 3595 ] && [ \$((t - $NOW)) -le 3605 ]"
# The store round-trips, and forgets itself the moment the reset passes.
WH="$SANDBOX/winhome"; rm -rf "$WH"
WS="bash -c \"export CADRE_HOME='$WH'; source '$ROOT/tests/lib/py-helpers.sh';"
printf 'usage window resets at 2099-01-01T00:00:00Z\n' > "$QB"
check "window store: record prints the ISO reset" "[ \"\$($WS window_record muse:free '$QB'\")\" = 2099-01-01T00:00:00Z ]"
check "window store: closed_until sees it"        "[ \"\$($WS window_closed_until muse:free\")\" = 4070908800 ]"
check "window store: keyed per SPEC, not agent"   "! $WS window_closed_until muse\""
printf '1\n' > "$WH/windows/$(slug muse:free)"
check "window store: an expired record fails"     "! $WS window_closed_until muse:free\""
check "window store: and is forgotten"            "! ls '$WH'/windows/muse* >/dev/null 2>&1"
# ★ THE ONE THAT KEEPS THIS FUNCTION HONEST, and the discriminator is not the
# period word this time -- "monthly spend limit" is a longer period than
# "weekly limit" and yet the opposite kind of refusal. It states WHERE TO PAY, not
# WHEN IT LIFTS, because only money lifts it. A stated reset is the whole test.
printf "You've hit your monthly spend limit · raise it at claude.ai/settings/usage\n" > "$QB"
check "window: a spend cap is NOT one" "! $WC"
check "window: it stays a budget"      "$QE"
# ★ And a THROUGHPUT ceiling with a short reset must stay on the retry path,
# where 60/120/240 backoff already clears it. Aborting a sweep over a
# one-minute wait would be the same overcorrection in the other direction.
printf 'Error: 429 rate limit exceeded, resets in 60s\n' > "$QB"
check "window: a 60s reset is not one" "! $WC"
check "window: it still retries"       "$RL"
printf 'Kiro rate limit reached: Request quota exceeded\n' > "$QB"
check "window: kiro stays a rate limit" "! $WC"
# ★ agy on a bundled consumer plan, verbatim from a sweep that died 2026-08-02.
# It matched NONE of the three: no "usage limit" (it says "your limits"), no
# period word for the budget matcher, and it is not a throughput refusal. So a
# 4-hour clock was filed as a failed measurement and 11 passes went NOT
# ATTEMPTED. The "upgrade your subscription" pitch is a red herring -- it states
# a reset, so waiting clears it, and that is the only test that matters here.
# One word from kiro's throughput refusal above: reached, not exceeded.
printf 'Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 4h22m55s.\n' > "$QB"
check "window: agy bundled quota caught" "$WC"
check "window: agy is NOT a budget"      "! $QE"
check "window: agy is NOT a rate limit"  "! $RL"
# ★ muse free tier, verbatim from the private review bot 2026-09-05. It carries
# a 429 AND "quota exhausted", so rate_limited claims it -- and did, three
# retries at 60/120s per review against a window that reopens in two days.
# The reset is stated to the second; the window matcher has to take it first.
printf 'agent loop failed: model failed: API error 429 [request_id=b6e40701]: Subscription quota exhausted. Your usage window resets at 2026-09-07T00:00:00Z. (rate_limit_error)\n' > "$QB"
check "window: muse quota window caught" "$WC"
check "window: muse is NOT a budget"     "! $QE"
# ★★ THE SHADOWING TEST. quota_exhausted's pattern list contains `usage limit`,
# which is a WINDOW phrasing sitting in the BUDGET matcher, added speculatively in
# 96b9697 rather than from any observed string. Both functions claim this one, so
# the ORDER decides, and the wrong order gives it the treatment this whole section
# disproves: agent dropped for the sweep, exit 4, "fix the cause". Pinned here so
# the order stays deliberate instead of incidental.
printf "You've hit your usage limit · resets 3pm (America/New_York)\n" > "$QB"
check "window: claims 'usage limit'"   "$WC"
check "window: budget also claims it"  "$QE"
check "window: ...so window is asked FIRST" \
  "grep -n 'provider_window_closed\|quota_exhausted' '$ROOT/lib/cadre/benchmark/pass_runner.py' | grep -m1 -q 'provider_window_closed'"
# And with no reset stated it stays a budget, which is the case that pattern was
# speculatively added for -- narrowing the shadowing must not delete it.
printf "You've hit your usage limit, upgrade your plan to continue\n" > "$QB"
check "window: bare usage limit is not" "! $WC"
check "window: bare one stays a budget" "$QE"
# Same length guard, same reason: a review OF a session-limiter says all of this.
head -c 2100 /dev/zero | tr '\0' 'x' > "$QB"
printf "hit your session limit, resets at midnight\n" >> "$QB"
check "window: too big to be a refusal" "! $WC"

# ★★ A MODEL-TIER window (#48), verbatim from benchmarking the claudecr seat.
# It is the first window in the corpus that states NO reset -- the reset is real
# and sits in the provider's usage API, the message names a REMEDY instead -- so
# the stated-reset test every case above turns on refuses it. It matched none of
# the three classifiers, so a spent tier was filed as a failed measurement of the
# candidate: it cost the last pass of `high` and all 12 of `xhigh`.
printf "You've reached your Fable 5 limit. Switch to another model to continue.\n" > "$QB"
check "window: model tier caught"        "$WC"
check "window: tier is NOT a budget"     "! $QE"
check "window: tier is NOT a rate limit" "! $RL"
# ★ BOTH halves are required, and each alone is a shape that must not trip it.
# A spend cap names a payment page and never another model, which is why the
# remedy can stand in for the reset at all.
printf "You've reached your monthly spend limit. Raise it at claude.ai/settings/usage\n" > "$QB"
check "window: tier half alone is not"   "! $WC"
check "window: that one stays a budget"  "$QE"
printf 'The retry advice says to switch to another model, which is wrong here.\n' > "$QB"
check "window: remedy half alone is not" "! $WC"
# ★★ AND THE REMEDY HAS TO BE ISSUED, NOT MENTIONED. Both halves alone were not
# enough: these two are this repo's own review prose, and both matched a first
# draft of the pattern. The second one is the dangerous shape -- no findings, no
# verdict -- so it would have passed classify_run's guards and STOPPED A SWEEP
# over a review. A refusal instructs; prose refers.
printf 'blocking: the retry path reached your rate limit ceiling and should switch to another model provider\n' > "$QB"
check "window: prose naming both is not"  "! $WC"
printf 'The docs say you have reached your quota limit; the fix is to switch to another model.\n' > "$QB"
check "window: mid-sentence remedy is not" "! $WC"
# ★ ...and a CLI that wraps its line still counts: the remedy starts the line.
printf "You've reached your Fable 5 limit.\nSwitch to another model to continue.\n" > "$QB"
check "window: wrapped tier still caught"  "$WC"
# ★★ AND THE TIER BRANCH YIELDS TO THE OTHER TWO, which is the opposite of the
# rule the stated-reset branch follows. A stated reset PROVES waiting clears it,
# so it is worth taking "usage limit - resets 3pm" out of the budget matcher's
# hands. A remedy proves nothing of the kind, and a multi-model router can
# phrase either of the others this way. Window is asked FIRST in both dispatch
# paths, so without this a throughput ceiling loses its retries and a spend cap
# is reported as a clock that will clear itself -- the operator then waits out a
# window that only money opens. Found by the codex review of this change.
printf "You've reached your rate limit. Switch to another model to continue.\n" > "$QB"
check "window: yields to a rate limit"   "! $WC"
check "window: and it still retries"     "$RL"
printf "You've reached your monthly spend limit. Switch to another model to continue.\n" > "$QB"
check "window: yields to a spend cap"    "! $WC"
check "window: and it stays a budget"    "$QE"

# ★★ THE HALF THE REGEX DOES NOT FIX. Both dispatch paths ask
# provider_window_closed() only about a run classify_run already called `failed`,
# and every window above arrives with a NONZERO exit, so the rc test did that
# binning for free. The tier limit exits 0 -- no findings, no verdict, no rate
# keyword -- so it landed `inconclusive`, the refusal chain was never consulted,
# and the sweep aborted with exit 4. Pinned at rc 0 on purpose.
CJ="[ \"\$(classify_run '$QB' 0)\" = failed ]"
printf "You've reached your Fable 5 limit. Switch to another model to continue.\n" > "$QB"
check "window: tier at rc 0 is failed"   "$CJ"
printf "You've hit your session limit · resets 7:10pm (America/New_York)\n" > "$QB"
check "window: a stated reset too"       "$CJ"
# ★ ...and a real review is not caught by it. Same shape as the 2026-08-29
# measurement that put explicit_verdict on the rate scan: a short clean review
# that quotes a usage window and signs off. This check is the one that would
# otherwise STOP a whole sweep over a review.
{ printf 'The banner text says "You have hit your session limit, resets 7:10pm"\n'
  printf 'and nothing else in this diff changed. No new defects.\n\n'
  printf 'Verdict: ship it\n'; } > "$QB"
check "window: a review quoting one is not" "! $CJ"
# ★ ...and the BROAD bottom line counts here, where the rate scan demands the
# narrow one. A wrong `failed` on the rate path costs one run; a wrong `failed`
# on this path stops the whole sweep at exit 6 and the re-run does it again, so
# this guard protects a real review as hard as it can. None of these three would
# survive explicit_verdict.
for bl in 'Looks good to me.' 'LGTM' 'Recommendation: merge as is.'; do
  { printf 'A short note on the session limit banner, which resets 7:10pm.\n\n'
    printf '%s\n' "$bl"; } > "$QB"
  check "window: '$bl' saves the review" "! $CJ"
done

# A candidate that is out of budget: refuses, and counts how often it was asked.
budget_case() {  # budget_case <dir>
  local d="$1" sha
  mkdir -p "$d/home/p1" "$d/home/p2"
  setup_agents "$d"
  new_repo "$d/checkout"
  sha=$(git -C "$d/checkout" rev-parse HEAD)
  printf '#### K1 blocking - the write is dropped\ntext\n' > "$d/home/k.md"
  { printf 'p1|%s|%s|%s|%s\n' "$sha" "$d/checkout" "$sha" "$d/home/k.md"
    printf 'p2|%s|%s|%s|%s\n' "$sha" "$d/checkout" "$sha" "$d/home/k.md"
  } > "$d/home/passes.conf"
  printf '#!/bin/sh\nexit 0\n' > "$d/bin/broke"; chmod +x "$d/bin/broke"
  cat > "$d/agents.d/broke.sh" <<A
run_broke() {
  echo call >> "$d/calls"
  echo "You've hit your monthly spend limit · raise it at claude.ai/settings/usage"
  return 1
}
A
}
D=$(mktemp -d -p "$SANDBOX"); budget_case "$D"
OUT=$(CADRE_HOME="$D/home" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      CADRE_JUDGE=good PATH="$D/bin:$PATH" locked_run broke 2 2>&1); RC=$?
check "budget: asked exactly ONCE"    "[ \$(wc -l < '$D/calls') -eq 1 ]"
check "budget: says out of budget"    "grep -q 'OUT OF BUDGET, not a rate limit' <<<\"\$OUT\""
check "budget: aborts the sweep"      "grep -q 'ABORTING the sweep here' <<<\"\$OUT\""
check "budget: names the pass it quit on" "grep -q \"aborted on 'p1'\" <<<\"\$OUT\""
check "budget: p2 marked NOT ATTEMPTED"   "grep -q 'p2: NOT ATTEMPTED' <<<\"\$OUT\""
check "budget: verdict NOTHING MEASURED"  "grep -q 'Verdict: NOTHING MEASURED' <<<\"\$OUT\""
# ★ And here the reviews genuinely do NOT exist, so it is 4 and the sweep should
# stop. The pair of assertions is the point: same "nothing scored", opposite
# correct response, and only the exit code carries it to a driver.
check "budget: no review was produced"   "grep -q 'p1: no usable review, run-pass.sh exited 4' <<<\"\$OUT\""
# ★ THE ONE THAT WOULD HAVE CAUGHT IT. Everything above prints to stdout, and
# the driver that recorded COMPLETED sent stdout to /dev/null. Only the exit code
# reaches a shell loop that is not reading.
check "budget: exit 4, not 0"         "[ '$RC' -eq 4 ]"

# ★ The same sweep-level machinery for a closed WINDOW, which must reach a driver
# as a DIFFERENT code. 4 tells a driver the cause is a defect to go fix; 6 tells
# it to wait out the reset and re-invoke, at which point every review already on
# disk is reused. On 2026-07-28 that difference was 4 reviews versus 30.
D=$(mktemp -d -p "$SANDBOX"); budget_case "$D"
cat > "$D/agents.d/broke.sh" <<A
run_broke() {
  echo call >> "$D/calls"
  echo "You've hit your session limit · resets 7:10pm (America/New_York)"
  return 1
}
A
OUT=$(CADRE_HOME="$D/home" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      CADRE_JUDGE=good PATH="$D/bin:$PATH" locked_run broke 2 2>&1); RC=$?
check "window: asked exactly ONCE"    "[ \$(wc -l < '$D/calls') -eq 1 ]"
check "window: says window CLOSED"    "grep -q 'usage window is CLOSED' <<<\"\$OUT\""
check "window: not called a budget"   "! grep -q 'OUT OF BUDGET' <<<\"\$OUT\""
check "window: aborts the sweep"      "grep -q 'ABORTING the sweep here' <<<\"\$OUT\""
check "window: p2 marked NOT ATTEMPTED" "grep -q 'p2: NOT ATTEMPTED' <<<\"\$OUT\""
# ★ The verdict must not read "failed measurement / fix the cause": there is
# nothing to fix, and by the time an operator read that message on 2026-07-28 the
# cause had already cleared itself.
check "window: verdict names the window" "grep -q 'Verdict: NOT MEASURED -- PROVIDER WINDOW CLOSED' <<<\"\$OUT\""
check "window: NOT 'NOTHING MEASURED'"   "! grep -q 'Verdict: NOTHING MEASURED' <<<\"\$OUT\""
check "window: does not say fix it"      "! grep -q 'Fix the cause and re-run' <<<\"\$OUT\""
check "window: says resume when it reopens" "grep -q 'Resume when that window reopens' <<<\"\$OUT\""
# The reset time is the one fact a driver needs to schedule its own resumption,
# so it is quoted verbatim rather than parsed into a sleep in lib/.
check "window: quotes the reset time"    "grep -q 'resets 7:10pm' <<<\"\$OUT\""
# ★ THE ONE THAT REACHES A DRIVER THAT IS NOT READING STDOUT.
check "window: exit 6, not 4"            "[ '$RC' -eq 6 ]"

# ★★ #48, the benchmark path for a window that states NO reset and exits ZERO.
# Two separate defects had to be fixed for this to reach exit 6 at all: the
# classifier never matched the string, and classify_run binned it `inconclusive`
# so the refusal chain was never asked. Measured on the claudecr seat: it cost
# the last pass of `high` and all 12 of `xhigh`, reported as exit 4, "fix the
# cause", about a tier that had nothing wrong with it.
D=$(mktemp -d -p "$SANDBOX"); budget_case "$D"
cat > "$D/agents.d/broke.sh" <<A
run_broke() {
  echo call >> "$D/calls"
  echo "You've reached your Fable 5 limit. Switch to another model to continue."
}
A
OUT=$(CADRE_HOME="$D/home" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      CADRE_JUDGE=good PATH="$D/bin:$PATH" locked_run broke 2 2>&1); RC=$?
check "tier: asked exactly ONCE"       "[ \$(wc -l < '$D/calls') -eq 1 ]"
check "tier: says window CLOSED"       "grep -q 'usage window is CLOSED' <<<\"\$OUT\""
check "tier: not called a budget"      "! grep -q 'OUT OF BUDGET' <<<\"\$OUT\""
check "tier: not a failed measurement" "! grep -q 'Fix the cause and re-run' <<<\"\$OUT\""
check "tier: exit 6, not 4"            "[ '$RC' -eq 6 ]"
# ★ And the instruction has to match the refusal it was given. This one names a
# remedy, not a time, so "resume after the reset time quoted above" would send
# the operator looking for a line no provider printed.
check "tier: no reset time promised"   "! grep -q 'Resume after the reset time quoted above' <<<\"\$OUT\""
check "tier: says where the reset is"  "grep -q \"check the provider's usage\" <<<\"\$OUT\""
# ★ ...and that decision reads the REFUSAL, not the line cadre wrote about it.
# That line carries the agent name and a 200-byte excerpt of the text, so an
# agent named `resetter` supplied the word `reset` all by itself and got the
# operator sent looking for a time nobody printed. Found by the codex review.
D=$(mktemp -d -p "$SANDBOX"); budget_case "$D"
printf '#!/bin/sh\nexit 0\n' > "$D/bin/resetter"; chmod +x "$D/bin/resetter"
cat > "$D/agents.d/resetter.sh" <<A
run_resetter() {
  echo "You've reached your Fable 5 limit. Switch to another model to continue."
}
A
OUT=$(CADRE_HOME="$D/home" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      CADRE_JUDGE=good PATH="$D/bin:$PATH" locked_run resetter 1 2>&1); RC=$?
check "tier: agent name is not a reset"  "! grep -q 'Resume after the reset time quoted above' <<<\"\$OUT\""
check "tier: resetter still exits 6"     "[ '$RC' -eq 6 ]"

# ★★ THE PATH THE REAL INCIDENT TOOK, and the one above does NOT cover it. Above,
# the window closes on the FIRST pass, so graded_passes is 0 and the run lands in
# the nothing-was-graded block. On 2026-07-28 eight passes had already graded when
# the window closed, so the code falls straight past that block into the SLOT
# RECOMMENDATION -- and a seat computed from the passes that survived would be a
# report named after more than it measured, twice in one day.
D=$(mktemp -d -p "$SANDBOX"); budget_case "$D"
cat > "$D/agents.d/broke.sh" <<A
run_broke() {
  echo "You've hit your session limit · resets 7:10pm (America/New_York)"
  return 1
}
A
# p1 graded and PERFECT, so the slot logic would happily reach "SEAT:" off it.
SLB=$(slug broke)
printf 'blocking - the write is dropped\n' > "$D/home/p1/$SLB-run1.md"
printf '%s\n' "$HITBOTH" > "$D/home/p1/$SLB-run1.by-$(slug good).grade.json"
OUT=$(CADRE_HOME="$D/home" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      CADRE_JUDGE=good PATH="$D/bin:$PATH" locked_run broke 1 2>&1); RC=$?
check "partial window: p1 still scored"  "grep -q 'K1=HIT' <<<\"\$OUT\""
check "partial window: NO seat off it"   "! grep -q 'Verdict: SEAT' <<<\"\$OUT\""
check "partial window: says INCOMPLETE"  "grep -q 'Verdict: INCOMPLETE, not slottable' <<<\"\$OUT\""
# ★ Right verdict, wrong instruction is the same defect as the wrong verdict:
# "restore the missing keys or checkouts" sends the operator hunting a broken
# registry when a clock stopped the sweep and there is nothing to restore.
check "partial window: not 'restore keys'" "! grep -q 'Restore the missing keys' <<<\"\$OUT\""
check "partial window: says wait + resume" "grep -q 'wait for that window to reopen' <<<\"\$OUT\""
check "partial window: exit 6"           "[ '$RC' -eq 6 ]"

# A PARTIAL failure must NOT abort. 1 of 2 runs is still a review worth grading,
# and aborting there would throw away real output over a flake -- the opposite
# overcorrection, and just as wrong.
D=$(mktemp -d -p "$SANDBOX"); budget_case "$D"
SLB=$(slug broke)
printf 'blocking - the write is dropped\n' > "$D/home/p1/$SLB-run1.md"
printf '%s\n' "$HITBOTH" > "$D/home/p1/$SLB-run1.by-$(slug good).grade.json"
OUT=$(CADRE_HOME="$D/home" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      CADRE_JUDGE=good PATH="$D/bin:$PATH" locked_run broke 2 p1 2>&1); RC=$?
check "partial: run1 still scored"    "grep -q 'K1=HIT' <<<\"\$OUT\""
check "partial: run2 is UNUSABLE"     "grep -q 'run 2: \*\*UNUSABLE\*\*' <<<\"\$OUT\""
check "partial: did NOT abort"        "! grep -q 'ABORTING' <<<\"\$OUT\""
check "partial: exit 0"               "[ '$RC' -eq 0 ]"

echo "== ★ inconclusive on the BENCHMARK path =="
# ★ Every other test of the fourth state drives `cadre review`. These two drive
# `cadre run`, which is the half a roster decision is actually made on, and the
# `inconclusive)` arm in run-pass.sh plus the reason line in grade.sh had no
# coverage at all until a review pointed that out.
D=$(mktemp -d -p "$SANDBOX"); budget_case "$D"
SLB=$(slug broke)
# Exits 0 with fluent prose, no findings, no verdict: the measured shape.
cat > "$D/agents.d/broke.sh" <<A
run_broke() {
  echo "I have looked over the changes you provided and they seem reasonable."
  echo "Several files are touched and the behaviour is extended throughout."
  return 0
}
A
# ★ run1 is pre-seeded as a real graded review so the pass has something usable
# and grading actually proceeds. With every run inconclusive there are zero usable
# reviews and the sweep bails before it writes any per-run reason line -- correct
# behaviour, and it makes run2 the only place to assert the reason. Same reason
# the partial test above seeds run1.
printf 'blocking - the write is dropped\n' > "$D/home/p1/$SLB-run1.md"
printf '%s\n' "$HITBOTH" > "$D/home/p1/$SLB-run1.by-$(slug good).grade.json"
OUT=$(CADRE_HOME="$D/home" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      CADRE_JUDGE=good PATH="$D/bin:$PATH" locked_run broke 2 p1 2>&1); RC=$?
check "run: filed .md.inconclusive"   "ls '$D/home/p1'/$SLB-run2.md.inconclusive >/dev/null 2>&1"
check "run: NOT a scorable review"    "! ls '$D/home/p1'/$SLB-run2.md >/dev/null 2>&1"
check "run: NOT filed as failed"      "! ls '$D/home/p1'/$SLB-run2.md.failed >/dev/null 2>&1"
check "run: says INCONCLUSIVE"        "grep -q 'INCONCLUSIVE after' <<<\"\$OUT\""
check "run: says not scored"          "grep -q 'not scored' <<<\"\$OUT\""
check "run: run1 still scored"        "grep -q 'K1=HIT' <<<\"\$OUT\""
check "run: did NOT abort"            "! grep -q 'ABORTING' <<<\"\$OUT\""
# ★ The reason line must name the ROSTER problem, not the adapter. "the adapter
# failed" sends the reader to agents.d for a model that will not hold the brief.
check "grade: UNUSABLE names no review" "grep -q 'ran but returned no review' <<<\"\$OUT\""
# ★ Asserts against the .failed wording that EXISTS today. It used to grep for
# "the adapter failed", which #12 deleted -- leaving a check that could never
# fail again and so could never catch the collision it was written for.
check "grade: does NOT use the .failed wording" \
  "! grep -qE 'produced output but no usable review|provider returned NOTHING' <<<\"\$OUT\""
# ★ .partial is deliberately kept across attempts while .inconclusive is cleared,
# so an earlier attempt's partial -- which HAS findings in it -- can still be on
# disk. Reporting only "no review" buries it, the same way the .failed path was
# already careful not to.
printf 'blocking - a real finding from the earlier attempt\n_TRUNCATED, stopped early.\n' \
  > "$D/home/p1/$SLB-run2.md.partial"
OUT=$(CADRE_HOME="$D/home" CADRE_WORK="$D/work" CADRE_AGENTS_D="$D/agents.d" \
      CADRE_JUDGE=good PATH="$D/bin:$PATH" "$ROOT/bin/cadre" grade broke 2 p1 2>&1)
check "grade: names surviving partial" "grep -q 'an earlier attempt stopped early' <<<\"\$OUT\""
check "grade: still says no review"    "grep -q 'ran but returned no review' <<<\"\$OUT\""

echo "== ★ a scoped run is one pass, and must not overwrite the gauntlet report =="
# THIRD instance of one bug: a report named after less than what identifies it.
# The judge went into the name, then the whole judge list -- and the pass scope
# was still missing, so a driver sweeping twelve passes one at a time wrote all
# twelve to the same path and each truncated the last. The artifact that survived
# the overnight run was 933 bytes describing the final pass.
check "scoped: its own report file"   "ls '$D/home'/report-*-only-p1-*.md >/dev/null 2>&1"
R=$(ls "$D/home"/report-*-only-p1-*.md | head -1)
check "scoped: says it is one pass"   "grep -q 'Scoped with a pass argument' '$R'"
# ★ Scoping to the ONLY registered pass excluded nothing, so warning "this is
# not the benchmark" there would be a false alarm on the smallest real setup.
# The guard asks what was left out, not whether an argument was passed.
D2=$(mktemp -d -p "$SANDBOX"); gauntlet_case "$D2" terse "$HITBOTH" "$HITBOTH"
second_round "$D2" terse
OUT=$(GAUNT_RUNS=2 run_gaunt "$D2" good,good2 terse)
R2=$(ls "$D2/home"/report-*.md | head -1)
check "scoped: one-pass registry seats" "grep -q 'Verdict: SEAT: can review alone' '$R2'"
check "scoped: no false scope warning"  "! grep -q 'SCOPED to one pass' '$R2'"

echo "== ★ <runs> is positional, so a flag in that slot is a silent zero =="
# This tool's own report printed `cadre grade <spec> --rescore`. seq 1 --rescore
# emits nothing, so zero runs were graded and the verdict read 0/0 about a
# candidate whose reviews were all on disk.
OUT=$(CADRE_HOME="$D2/home" CADRE_WORK="$D2/work" CADRE_AGENTS_D="$D2/agents.d" \
      CADRE_JUDGE=good PATH="$D2/bin:$PATH" "$ROOT/bin/cadre" grade terse --rescore 2>&1); RC=$?
check "runs: a flag is refused"       "grep -q 'runs must be a whole number' <<<\"\$OUT\""
check "runs: says there is no flag"   "grep -q 'no --rescore flag' <<<\"\$OUT\""
check "runs: exits nonzero"           "[ '$RC' -ne 0 ]"
OUT=$(CADRE_HOME="$D2/home" CADRE_WORK="$D2/work" CADRE_AGENTS_D="$D2/agents.d" \
      CADRE_JUDGE=good PATH="$D2/bin:$PATH" "$ROOT/bin/cadre" grade terse 0 2>&1)
check "runs: zero is refused too"     "grep -q 'at least 1' <<<\"\$OUT\""
# The report must not hand over a command it just refused.
check "runs: report hint is runnable" "! grep -q 'cadre grade .* --rescore' '$R2'"


echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
