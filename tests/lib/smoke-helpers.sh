# Shared harness helpers for tests/smoke-*.sh.
# shellcheck shell=bash
ROOT="${ROOT:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)}"
PASS=0; FAIL=0
ok()   { PASS=$((PASS + 1)); echo "  ok   $*"; }
bad()  { FAIL=$((FAIL + 1)); echo "  FAIL $*"; }
check(){ if eval "$2"; then ok "$1"; else bad "$1"; fi; }

SANDBOX=$(mktemp -d) || exit 1
trap 'rm -rf "$SANDBOX"' EXIT

# These fixtures deliberately replace adapters between cases. Pin each fixture
# before invoking the graded runner; input-lock.sh tests refusal on actual drift.
locked_run() {
  local -x CADRE_LOCK_FILE="$CADRE_HOME/test-input.lock.json"
  "$ROOT/bin/cadre" lock --update >/dev/null || return
  "$ROOT/bin/cadre" run "$@"
}

# One stub agent that echoes what it can see, one that truncates, one that dies.
setup_agents() {
  mkdir -p "$1/bin" "$1/agents.d"
  # The optional SDK may be installed locally, and Node survives the tests'
  # /usr/bin-only PATH. Keep adapter inventory dependent on these stubs alone.
  printf 'bin_pireview() { echo cadre-smoke-pireview-not-installed; }\n' > "$1/agents.d/pireview.sh"
  local n
  for n in good good2 trunc dead echoer chrome terse ratepart ratelim \
           synthquote synthtrunc synthrate synthtiny waffle parrot slow slow2 \
           blocked permquote ratereview budget window tier \
           finder bigfinder synthmerge flaky; do
    printf '#!/bin/sh\nexit 0\n' > "$1/bin/$n"; chmod +x "$1/bin/$n"
  done
  # ★ The trailing verdict is not decoration. review-live.md asks every reviewer
  # to end with one, and classify_run now files a run that states no findings AND
  # no verdict as `inconclusive` rather than `ok`. A stub without it models a
  # model that never reviewed, which is a real case with its own tests below --
  # so a stub standing in for a COMPLETE review has to say what a complete
  # review says. Last line, because the check is edge-anchored.
  cat > "$1/agents.d/good.sh" <<'A'
run_good() {
  echo "REVIEW by good"
  ( cd "$dir" && echo "--ls-files--" && git ls-files \
      && echo "--diff--" && git diff --name-only "$CADRE_PASS_BASE...HEAD" )
  echo "Verdict: ship it"
}
A
  sed 's/good/good2/g' "$1/agents.d/good.sh" > "$1/agents.d/good2.sh"
  # ★ Fails on its first call and reviews on its second, so a repeated seat can
  # be shown unioning a dead roll with a live one. The counter lives in the
  # agents dir, not the checkout: every roll gets a fresh checkout.
  printf 'run_flaky() {\n  local c="%s/flaky.count" n\n  n=$(cat "$c" 2>/dev/null || echo 0); echo $((n + 1)) > "$c"\n  [ "$n" -gt 0 ] || { echo "DID NOT COMPLETE, no text returned (stopReason=Error)."; return 1; }\n  echo "REVIEW by flaky"; echo "Verdict: ship it"\n}\n' "$1/agents.d" > "$1/agents.d/flaky.sh"
  cat > "$1/agents.d/trunc.sh" <<'A'
run_trunc() {
  echo "partial finding"
  echo
  echo "_TRUNCATED, grok stopped early (stopReason=MaxTokens); this review is INCOMPLETE, not a clean pass._"
}
A
  # ★ Nothing to salvage, but it PRINTS raw output after the marker, the way
  # agents.d/grok.sh dumps its JSON. Any "is there text before the marker"
  # heuristic reads that dump as a review and files this as a partial. The
  # marker name is the discriminator precisely so this case stays failed.
  cat > "$1/agents.d/dead.sh" <<'A'
run_dead() {
  echo "DID NOT COMPLETE, no text returned (stopReason=Error). Raw:"
  echo '{"error":"upstream","detail":"a wall of raw output that is not a review"}'
}
A
  # ★ Never finishes inside the test's patience. Used only to kill a panel
  # mid-flight: the point of an append-only record is that a run interrupted
  # here still proves which seats were dispatched, and nothing can demonstrate
  # that against a seat that had time to complete.
  cat > "$1/agents.d/slow.sh" <<'A'
run_slow() { sleep 30; echo "REVIEW by slow"; echo "Verdict: ship it"; }
A
  sed 's/slow/slow2/g' "$1/agents.d/slow.sh" > "$1/agents.d/slow2.sh"
  # Echoes the prompt it was handed, so a test can assert on what the
  # synthesizer was actually TOLD rather than on a stub's invented answer.
  cat > "$1/agents.d/echoer.sh" <<'A'
run_echoer() { printf '%s\n' "$prompt"; }
A
  # ★ Actually states severities, which every stub above this line does not. A
  # claims projection cannot be demonstrated by a panel that found nothing: the
  # empty array is also what a broken extractor returns. Each line here is one of
  # the shapes review_findings() is anchored to and paid for -- a bare list item,
  # a labelled field, a bolded numbered heading -- plus the two that must stay
  # OUT, which is the half of the assertion that a looser pattern breaks.
  cat > "$1/agents.d/finder.sh" <<'A'
run_finder() {
  echo "- blocking: the retry loop deletes the partial it is retrying"
  echo "* **Severity**: should-fix"
  echo "#### **1. \`nit\`** name the variable"
  echo "* **Critical:** should-fix"
  echo "This is not blocking, and no major issues remain in the helper."
  echo "Verdict: blocking"
}
A
  # ★ A review whose LAST line is its only severity, padded past any sane
  # CADRE_SYNTH_MAX. cmd_synthesize hands the synthesizer `head -c $per` of this,
  # so that finding is not in the merge -- and it must still be in claims[],
  # because claims are extracted from the file. This stub is the whole argument
  # for why the projection re-reads disk instead of parsing the synthesis.
  cat > "$1/agents.d/bigfinder.sh" <<'A'
run_bigfinder() {
  local i
  echo "REVIEW by bigfinder"
  for i in $(seq 1 400); do echo "Padding line $i, ordinary prose, no severity."; done
  echo "- blocking: PAST_THE_CAP the token is logged in cleartext"
  echo "Verdict: blocking"
}
A
  # A synthesizer that returns a real MERGED shape: severities carrying the
  # [n/d] quorum the prompt asks for, and one deliberately without a tag.
  # echoer cannot stand in for this -- it returns the prompt, so a test using it
  # asserts against cadre's own instructions rather than against a merge.
  cat > "$1/agents.d/synthmerge.sh" <<'A'
run_synthmerge() {
  echo "- blocking [2/3]: the session token is logged in cleartext"
  echo "* **Severity**: nit [1/3]"
  echo "- should-fix: no quorum tag on this one"
  echo "Verdict: blocking"
}
A
  # ★ Returns NO review, only the CLI's own chrome. Measured with opencode,
  # which prints colour escapes and a banner around the model's text: the file
  # is non-empty, rc is 0, and a reviewer that said nothing scored as a clean
  # pass. Emptiness has to mean empty of content, not of bytes.
  cat > "$1/agents.d/chrome.sh" <<'A'
# ★ [?25h is a PRIVATE-MODE escape (cursor show), and the strip only allowed
# digits and semicolons between [ and the letter, so it survived and made a
# no-review run look non-empty. Kiro emits it on every call.
run_chrome() { printf '\033[0m\n\033[?25h\033[?2004l\n   \n'; }
A
  # Same chrome, but with a real (very short) review inside it. Must stay ok:
  # "findings=0" is a valid review and a length floor used to throw those away.
  cat > "$1/agents.d/terse.sh" <<'A'
run_terse() { printf '\033[0m\nfindings=0\n\033[0m\n'; }
A
  # ★ Ran fine, said nothing. Exits 0, non-empty, no adapter marker, fluent --
  # and never reviewed. Measured shape: an opencode-routed slot that summarised
  # the diff and signed off with an emoji, and another that asked for
  # clarification. Under the old three states this scored `ok`, went into
  # synthesis as a complete review, and inflated every finding's denominator
  # while its silence cleared every file it never mentioned.
  # ★ Over 20 lines on purpose, with the tell at the END. The real artifacts were
  # 37-50KB, and the report EXCERPTS this state with head -20 rather than
  # printing it whole; a 3-line stub would have been quoted in full and the
  # excerpting test would have passed for the wrong reason.
  cat > "$1/agents.d/waffle.sh" <<'A'
run_waffle() {
  echo "I have looked over the changes you provided."
  local i
  for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22; do
    echo "The patch also touches area $i and adds new behaviour there."
  done
  echo "This makes the system more resilient and user-friendly. 🚀"
}
A
  # ★ The same state reached the other way, and the reason has_verdict is
  # EDGE-anchored. This one PARROTS the diff back, and the diff is of cadre, so
  # the body is thick with cadre's own vocabulary -- "ship it", "no defects
  # found", "verdict". An unanchored scan for those words passed all three
  # measured non-reviews for exactly this reason. Nothing here is a bottom line;
  # it is quoted source. Also the shape an UNMARKED truncation takes, so no
  # `_TRUNCATED` was ever coming from the adapter.
  # ★ The quoted vocabulary sits in the MIDDLE, with more than eight lines after
  # it, because that is the only arrangement that actually exercises the
  # anchoring. The measured artifacts were tens of KB, so their quotes were
  # nowhere near either edge; a short stub would put them inside tail -8 and the
  # test would pass on a plain grep.
  cat > "$1/agents.d/parrot.sh" <<'A'
run_parrot() {
  echo "Here is the change you asked about:"
  echo '+  echo "End with a one-line overall verdict: blocking, should-fix, or ship it."'
  echo '+check "no defects found path" "grep -q ship-it out.txt"'
  echo '+    body="$body===== REVIEWER: $sp ====="'
  local i
  for i in $(seq 16); do
    echo "+  context line $i, still quoted diff and not a conclusion"
  done
}
A
  # ★ A SHORT partial review that happens to TALK about rate limiting, then the
  # truncation marker. rate_limited() is a keyword match over files under 2KB,
  # so this shape matched it and was binned `failed` -- findings discarded --
  # while the adapter was explicitly reporting a partial. Reviewing cadre itself
  # produces exactly this, since cadre handles 429s and a reviewer quotes them.
  cat > "$1/agents.d/ratepart.sh" <<'A'
run_ratepart() {
  printf 'blocking: the 429 too many requests path retries forever.\n'
  printf '_TRUNCATED, stopped early.\n'
}
A
  # A GENUINE rate limit, no review at all: the case the retry loop is for.
  cat > "$1/agents.d/ratelim.sh" <<'A'
run_ratelim() { printf 'Error: 429 too many requests.\n'; }
A
  # ★ A short CLEAN review of throttle code, verbatim shape from the live
  # runner (2026-08-29): findings=0, the words "429" and "rate limited" in the
  # body, a verdict at the end. The keyword scan binned it and burned three
  # retries. A refusal never states a bottom line; this does.
  # ★ Verbatim shapes from the live runner. A budget refusal and a closed usage
  # window both match the rate scan; neither is cleared by backoff.
  cat > "$1/agents.d/budget.sh" <<'A'
run_budget() { printf 'You have exceeded your monthly quota (Request ID: F443:1788AA:4F7ACB)\n'; }
A
  cat > "$1/agents.d/window.sh" <<'A'
# Nonzero like the real claude CLI: with exit 0 this text is `inconclusive`
# (no rate keyword, no findings, no verdict) and never reaches the retry loop.
run_window() { printf "You've hit your session limit · resets 5am (UTC)\n"; return 1; }
A
  # ★ #48. A model-tier window, and the reason it needs its own stub is the
  # RETURN CODE: every other window in the corpus exits nonzero, so classify_run
  # binned it `failed` on the rc test and the refusal chain got asked. This one
  # exits 0 -- observed on the claudecr seat -- so with only the regex fixed it
  # still lands `inconclusive` and still aborts the sweep.
  cat > "$1/agents.d/tier.sh" <<'A'
run_tier() { printf "You've reached your Fable 5 limit. Switch to another model to continue.\n"; }
A
  # Unquoted heredoc on purpose: the call counter's path is baked in, because
  # the adapter runs under a scrubbed environment and cannot be told it.
  cat > "$1/agents.d/ratereview.sh" <<A
run_ratereview() {
  echo x >> "$1/ratereview.calls"
  echo "Comment-only diff. The old comment claimed the in-app 429 was the only throttle,"
  echo "but there is no rate-limit check anywhere in this route; the new comment says so."
  echo "No behavior changed, so nothing is rate limited differently. No new defects."
  echo
  echo "Verdict: ship it"
}
A
  # ★ #28, verbatim from a live panel (codex, 2026-08-24). The sandbox broke
  # before the model could look; it said so, stated NO findings, and then wrote
  # a verdict of its own. Exit 0, no adapter marker. has_verdict rescued it from
  # `inconclusive` and it was counted `ok` -- a seat that reviewed nothing,
  # clearing the diff by silence.
  cat > "$1/agents.d/blocked.sh" <<'A'
run_blocked() {
  echo "I couldn't review the change because every filesystem command failed before execution with:"
  echo
  echo '`bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted`'
  echo
  echo "I therefore could not inspect the diff or run tests, and won't claim findings without evidence."
  echo
  echo "Overall verdict: should-fix — review blocked by the execution environment."
}
A
  # The control: a SHORT real review whose one finding is about a permission
  # error in the diff. Same words, but it states a finding, so it stays ok.
  cat > "$1/agents.d/permquote.sh" <<'A'
run_permquote() {
  echo "REVIEW by permquote"
  echo "- should-fix: install.sh swallows 'permission denied' from bwrap: and the sandbox setup reports success anyway. I could not inspect the diff of the generated wrapper without a runtime, but the error path is wrong as written."
  echo "Verdict: ship it after that fix"
}
A
  # ★ A COMPLETE synthesis that ends by QUOTING a reviewer's truncation marker,
  # which the synthesis prompt explicitly asks it to report. Exits 0, because
  # nothing went wrong. Must survive: this is a good merge.
  cat > "$1/agents.d/synthquote.sh" <<'A'
run_synthquote() {
  printf 'Merged. One reviewer was cut off; it ended with:\n'
  printf '_TRUNCATED, stopped early._\n'
}
A
  # ★ A healthy, SHORT synthesis that discusses rate limiting -- which is what
  # merging reviews of this repo produces. Exits 0. Must survive: the keyword
  # scan is not evidence the provider refused anything.
  cat > "$1/agents.d/synthrate.sh" <<'A'
run_synthrate() {
  echo "Panel: 2 reviewers, 2 complete, 0 stopped early."
  echo "Agreed: the retry path for 429 too many requests never gives up. [2/2]"
  printf 'padding %s\n' $(seq 1 60)
}
A
  # The same text from a synthesizer that really DID stop early. Identical bytes,
  # nonzero exit. Must fail closed -- a partial merge is worthless while the
  # reviews it was merging are complete on disk.
  cat > "$1/agents.d/synthtrunc.sh" <<'A'
run_synthtrunc() {
  printf 'Merged. One reviewer was cut off; it ended with:\n'
  printf '_TRUNCATED, stopped early._\n'
  return 1
}
A
}

# A fresh repo on branch `feature`, forked from `main`.
new_repo() {
  local d="$1"
  git init -q "$d"
  git -C "$d" config user.email t@example.com
  git -C "$d" config user.name t
  echo orig > "$d/app.js"; echo '*.log' > "$d/.gitignore"
  echo 'TEMPLATE=' > "$d/.env.example"
  git -C "$d" add -A; git -C "$d" commit -qm base; git -C "$d" branch -M main
}

case_dir() {
  # Separate statements: bash expands every word of a `local` line BEFORE any
  # of its assignments take effect, so `local a="$1" b="$SANDBOX/$a"` leaves b
  # pointing at /src.
  local name="$1"
  local d="$SANDBOX/$name"
  mkdir -p "$d"
  setup_agents "$d"
  new_repo "$d/src"
  echo "$d"
}

run_cadre() {  # run_cadre <case-dir> <args...>
  local d="$1"; shift
  CADRE_HOME="$d/state" CADRE_WORK="$d/work" CADRE_AGENTS_D="$d/agents.d" \
  PATH="$d/bin:$PATH" "$ROOT/bin/cadre" "$@" 2>&1
}


# Shared benchmark helpers used across smoke-* suites (backed by live Python core).
CADRE_ROOT="$ROOT" CADRE_HOME="$SANDBOX/home" CADRE_WORK="$SANDBOX/work" . "$ROOT/tests/lib/py-helpers.sh"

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
second_round() {  # second_round <dir> <spec>
  local f sl; sl=$(slug "$2")
  for f in "$1/home/p1/$sl-run1".*; do cp "$f" "${f/-run1./-run2.}"; done
}
run_gaunt_all() {  # run_gaunt_all <dir> <judge-spec> <candidate>
  local d="$1" j="$2" c="$3"
  CADRE_HOME="$d/home" CADRE_WORK="$d/work" CADRE_AGENTS_D="$d/agents.d" \
  CADRE_JUDGE="$j" PATH="$d/bin:$PATH" locked_run "$c" 1 2>&1
}
HITBOTH='{"items":{"K1":"HIT","K2":"HIT"},"quotes":{"K1":"the write is dropped","K2":"the token leaks"},"verdict":"found","extras":[]}'
SPLITK2='{"items":{"K1":"HIT","K2":"MISS"},"quotes":{"K1":"the write is dropped"},"verdict":"found","extras":[]}'
