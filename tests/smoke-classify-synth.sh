#!/usr/bin/env bash
# Classifier states, chrome/sed portability, partial agreement math, windows, synth, and adapters.
set -uo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
. "$ROOT/tests/lib/smoke-helpers.sh"

echo "== ★ a CLI's own chrome is not a review =="
# Measured with opencode, the free route the README sends people to first: it
# wraps the model's text in colour escapes and a banner, so a run that returned
# NOTHING still leaves a non-empty file and scored as a reviewer that looked and
# found no defects. Emptiness has to mean empty of content, not of bytes.
D=$(case_dir chrome_only); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster chrome,terse --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "chrome-only run -> FAILED"      "ls '$R'/chrome-*.md.failed >/dev/null 2>&1"
check "chrome-only is not a review"    "! ls '$R'/chrome-*.md >/dev/null 2>&1"
# ★ The other half. A length floor would catch the banner AND this, and the
# repo already threw away valid "findings=0" reviews that way once.
check "a terse review still counts"    "ls '$R'/terse-*.md >/dev/null 2>&1"
check "counts split them correctly"    "grep -q '1 ok, 0 degraded, 0 inconclusive, 1 failed' <<<\"\$OUT\""

echo "== ★ a clean exit with no review is INCONCLUSIVE, not ok =="
# ★ The fourth state, and the one with the worst consequence when it is missing.
# `ok` meant "has content, no marker, exit 0", which is not "is a review". Three
# artifacts on this machine's 26 review dirs were scored `ok` while being a
# summary, a request for clarification, and a parroted diff -- so cmd_synthesize
# counted three complete reviewers who had reviewed nothing, and their silence
# cleared every file. Narrow test: no findings AND no bottom line. Either one
# alone keeps the run `ok`.
D=$(case_dir inconclusive); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster waffle,parrot,good,terse --synth echoer --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "waffle -> .md.inconclusive"     "ls '$R'/waffle-*.md.inconclusive >/dev/null 2>&1"
check "and NOT a clean review"         "! ls '$R'/waffle-*.md >/dev/null 2>&1"
# ★ Kept apart from failed on purpose. Both are excluded and neither is scored,
# but the report has to send the reader to the ROSTER, not to the adapter.
check "and NOT filed as failed"        "! ls '$R'/waffle-*.md.failed >/dev/null 2>&1"
# ★ The edge-anchoring, which is the whole reason has_verdict is not a plain
# grep: parrot's body quotes cadre's own "ship it" / "no defects found" text.
check "quoted verdict is not a verdict" "ls '$R'/parrot-*.md.inconclusive >/dev/null 2>&1"
# Neither half of the rule fires alone.
check "terse findings=0 stays ok"      "ls '$R'/terse-*.md >/dev/null 2>&1"
check "a real review stays ok"         "ls '$R'/good-*.md >/dev/null 2>&1"
check "counts name it separately"      "grep -q '2 ok, 0 degraded, 2 inconclusive, 0 failed' <<<\"\$OUT\""
check "report says INCONCLUSIVE"       "grep -q 'INCONCLUSIVE' '$R/report.md'"
check "report says not a review"       "grep -q 'is not a review' '$R/report.md'"
# ★ The reader's tempting misread, spelled out where the counts are: these
# artifacts are LONG. Length is not coverage.
check "warns length is not coverage"   "grep -q 'Length is not coverage' '$R/report.md'"
check "and that it clears nothing"     "grep -q 'clears nothing' '$R/report.md'"
# ★ Excerpted like a failure, NOT printed whole like a partial. A partial is a
# review; this is chrome, and pasting it whole buries the reviews that are real.
check "body is excerpted, not inlined" "! grep -q 'more resilient and user-friendly' '$R/report.md'"
# ★ THE POINT. cmd_synthesize picks up .md and .md.partial and drops the rest
# into dead[], which is already told to keep those members out of every
# agreement tag -- so the false green closes with no prompt change at all.
# echoer echoes the prompt back, so synthesis.md IS what the synthesizer was
# told -- the same idiom the partial-delimiter tests below use.
P="$R/synthesis.md"
check "excluded from the synthesis"    "! grep -qE '^===== REVIEWER: (waffle|parrot) =====' '$P'"
check "declared unusable instead"      "grep -q 'NO USABLE REVIEW' '$P'"
check "both named as unusable"         "grep -E 'NO USABLE REVIEW' '$P' | grep -q waffle && grep -E 'NO USABLE REVIEW' '$P' | grep -q parrot"
check "panel size still stated"        "grep -q 'panel was 4 reviewers' '$P'"
check "and only 2 completed"           "grep -q 'of whom 2\$' '$P'"
# ★ ctx=synth is exempt. A synthesis of a clean panel names no findings and
# gives no verdict of its own -- it reports each reviewer's -- so applying the
# rule there would bin good merges.
# ★★ These two assertions were VACUOUS in the first version of this test and a
# mutation run is what showed it: the synth was `echoer`, whose output is the
# echoed prompt, and the prompt itself carries finding-shaped lines -- so they
# passed with the `ctx = run` guard deleted. A test for an exemption has to use
# input the rule would otherwise CATCH. `waffle` is that input, by construction:
# it is the stub built above to have no findings and no verdict. Delete the
# `ctx = run` guard in classify_run and the next two checks must fail.
DS=$(case_dir synth_exempt); SS="$DS/src"
git -C "$SS" checkout -qb feature; echo x >> "$SS/app.js"; git -C "$SS" commit -qam f
run_cadre "$DS" review --roster good,terse --synth waffle --base main "$SS" >/dev/null
RS="$DS/state/reviews/$(ls "$DS/state/reviews" | head -1)"
check "a no-verdict synth survives"    "[ -s '$RS/synthesis.md' ]"
check "and is not binned as unusable"  "[ ! -e '$RS/synthesis.md.failed' ]"
# The per-run record has to carry the state too: it is the benchmark row a
# roster decision gets made on.
check "slots.tsv records the state"    "grep -qP '\tinconclusive\t' '$R/slots.tsv'"

echo "== ★ a sandbox error with a self-written verdict is not a review (#28) =="
D=$(case_dir env_blocked); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster blocked,permquote,good --synth echoer --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
check "blocked seat -> .md.failed"       "ls '$R'/blocked-*.md.failed >/dev/null 2>&1"
check "and NOT a clean review"           "! ls '$R'/blocked-*.md >/dev/null 2>&1"
# ★ failed, not inconclusive: the fix is on the box, not in the roster.
check "and NOT inconclusive"             "! ls '$R'/blocked-*.md.inconclusive >/dev/null 2>&1"
check "its verdict line did not rescue it" "grep -q 'Overall verdict' '$R'/blocked-*.md.failed"
check "counts file it as failed"         "grep -q '2 ok, 0 degraded, 0 inconclusive, 1 failed' <<<\"\$OUT\""
check "excluded from the synthesis"      "! grep -qE '^===== REVIEWER: blocked =====' '$R/synthesis.md'"
# The control: same vocabulary, one stated finding, stays a review.
check "short review quoting the error stays ok" "ls '$R'/permquote-*.md >/dev/null 2>&1"
check "unit: env_blocked matches the artifact" "env_blocked '$R'/blocked-*.md.failed"
echo 'Error: 429 too many requests.' > "$D/rl.txt"
# ★ Third person is a review OF sandbox code, not a stopped reviewer.
printf 'Reviewed the patch. The new diagnostic correctly reports permission denied when the sandbox cannot access the repository. Overall verdict: ship it.\n' > "$D/third.txt"
check "unit: third-person mention is not env_blocked" "! env_blocked '$D/third.txt'"
# Length guard: the same apology padded past 2KB is not this shape.
{ cat "$R"/blocked-*.md.failed; head -c 2100 /dev/zero | tr '\0' 'x'; } > "$D/long.txt"
check "unit: over 2KB is not env_blocked"  "! env_blocked '$D/long.txt'"
check "unit: a 429 is not env_blocked"   "! env_blocked '$D/rl.txt'"

echo "== ★ coderabbit's bracket severities are findings =="
# ★ Measured across three real panels: coderabbit reviews declaring findings=3,
# findings=13 and findings=3 all counted ZERO here, because review_findings only
# allowed asterisks before the severity and coderabbit emits `- [major] file`.
# judge_incoherent() needs >= 2 to fire, so that check -- the one that catches a
# judge crediting nothing against a review full of findings -- was switched off
# for an entire reviewer family.
CRF=$(mktemp)
printf 'findings=3\n- [major] a.ts\n  do the thing\n- [major] b.ts\n  and the other\n- [minor] c.ts\n  style\n' > "$CRF"
check "bracket severities counted"     "[ \$(review_findings '$CRF') -ge 2 ]"
# The shapes that already worked must keep working: loosening this regex is only
# safe in one direction.
CRO=$(mktemp)
printf '1. **blocking** - [a.ts:4](x)\n### 2. should-fix - b.ts\n' > "$CRO"
check "and the old shapes still count" "[ \$(review_findings '$CRO') -ge 2 ]"
rm -f "$CRO"
# ★ Same bug, same family, one more delimiter: gemini-3.1-pro heads its sections
# with a BACKTICKED severity. Measured 2026-08-02 -- eight straight passes came
# back "returned text but no review" while the artifacts on disk named real
# defects with file and line, because a backtick was not in the leading-markup
# class and no verdict followed, which is precisely classify_run's inconclusive
# test. A format habit was being scored as an inability to review.
CRB=$(mktemp)
printf '### `should-fix`\n#### 1. Mismatched lookup\n* **File:** a.tsx:24\n### `nit`\n#### 1. Stray file\n' > "$CRB"
check "backticked severities counted"  "[ \$(review_findings '$CRB') -ge 2 ]"
# Loosening this regex is only ever safe in the ADD direction, and the corpus is
# the proof: no review already on disk changes its count.
check "and prose still counts zero" \
  "[ \$(printf 'This is a nitpick about naming, not blocking.\\n' > '$CRB'; review_findings '$CRB') -eq 0 ]"
# ★★ The LABELED FIELD, which is how that seat writes most of its severities and
# which cost 7 of 8 reviews in one sweep. Both colon placements occur in the
# corpus -- inside the asterisks and after them -- so both are pinned.
printf '* **Severity**: `should-fix`\n* **Rating:** `blocking` (real bug)\n* **Consequence**: `nit`\n' > "$CRB"
check "labeled-field severities count" "[ \$(review_findings '$CRB') -ge 3 ]"
# ★ THE ONE THAT KEEPS THE ANCHOR HONEST. The label may be ONE short bolded run
# and nothing else, so a severity word loose in prose stays invisible no matter
# how it is dressed. "**Summary:** no major issues found" is the nastiest of
# these -- a bolded label, a colon, and `major` in the very next breath.
printf '**Summary:** no major issues found\n' > "$CRB"
check "a bolded summary is not one"    "[ \$(review_findings '$CRB') -eq 0 ]"
printf 'not a nit, but worth noting\n**Note**: nothing critical here.\n' > "$CRB"
check "and loose prose stays zero"     "[ \$(review_findings '$CRB') -eq 0 ]"
# ★ The same seat also bolds the whole numbered heading, so the bold opens AHEAD
# of the digit and the number group cannot match. This was the last of the eight
# reviews still scoring zero after the labeled-field fix rescued the other seven.
printf '#### **1. `should-fix` — filter drops IDs\n#### **2. `nit` — header names only the first row\n' > "$CRB"
check "bold-wrapped headings count"    "[ \$(review_findings '$CRB') -ge 2 ]"
printf '**Overall:** no critical problems\n*not a nit* but worth noting\n' > "$CRB"
check "and dressed-up prose stays zero" "[ \$(review_findings '$CRB') -eq 0 ]"
# ★ Severity at the END of the title. These five lines are verbatim from the two
# gemini-4-hydrogen reviews binned "returned text but no review" on 2026-11-12:
# 6KB and 13KB, ten such titles between them, zero findings counted.
printf '%s\n' '1. **Chained `.pipe()` calls fail (`should-fix`)**' \
  '2. **`.pipe({signal})` kills the destination process instead of only unpiping (`should-fix`)**' \
  '### Missing test coverage for changed paths (`should-fix`)' \
  '### 1. Data Loss / Silent State Corruption (`blocking`)' \
  '### 3. Security (`should-fix`)' > "$CRB"
check "trailing-severity titles count" "[ \$(review_findings '$CRB') -eq 5 ]"
# The backticks and the title are both required: a parenthesised word at the end
# of a sentence, a bullet or an unticked title is description, not a severity.
printf '%s\n' '### Summary (no major issues)' '2. **The retry is synchronous (blocking)**' \
  'The call here is synchronous (`blocking`).' '- handler does a sync read (`blocking`)' > "$CRB"
check "and trailing prose stays zero"  "[ \$(review_findings '$CRB') -eq 0 ]"
# The extractor reads the severity the author gave, not a severity WORD that
# happens to open the title. Both alternatives match this line.
printf '%s\n' '### 3. Critical path skips the lock (`nit`)' > "$CRB"
check "a title's own severity wins"    "[ \"\$(engine_severity_lines '$CRB' | cut -f2)\" = nit ]"
rm -f "$CRB"
# findings=N is coderabbit's bottom line: it takes no prompt, so it never gets
# asked for the prose verdict every other reviewer ends with.
check "findings=N is a verdict"        "has_verdict '$CRF'"
CRZ=$(mktemp); printf 'findings=0\n' > "$CRZ"
check "so a clean coderabbit run is ok" "has_verdict '$CRZ'"
# ★ Chrome on the SAME line as the bottom line, both edges. The escape-stripping
# in has_verdict is not decoration: without it these anchored patterns never see
# past the escape bytes, and a valid review is filed as a non-review. opencode
# emits exactly this shape, and the last time this function read raw bytes the
# bug was platform-specific and silent.
CRE=$(mktemp); printf '\033[0mfindings=0\033[0m\n' > "$CRE"
check "escaped findings= still counts"  "has_verdict '$CRE'"
CRV=$(mktemp); printf 'a\nb\n\033[0m**Verdict: ship it**\033[0m\n' > "$CRV"
check "escaped prose verdict counts"    "has_verdict '$CRV'"
# ★ A reviewer that LEADS with its verdict instead of ending with one. The brief
# asks for it last and every measured clean review complies, but binning this
# would be destroying a real review, which is the expensive direction.
CRL=$(mktemp)
printf 'Verdict: ship it\n\nNothing to flag. The diff only touches comments.\nNo behaviour changes.\n' > "$CRL"
check "a LEADING verdict counts too"    "has_verdict '$CRL'"
# ...and the reason only the line-anchored pattern is allowed at the head: this
# opens by quoting a diff that contains the words, and must NOT count.
CRQ=$(mktemp)
{ echo 'Here is the change you asked about:'
  echo '+  echo "End with a one-line overall verdict: blocking, or ship it."'
  echo '+check "no defects found" "grep -q x y"'
  for i in $(seq 16); do echo "+  context line $i"; done; } > "$CRQ"
check "quoted diff at the head is not"  "! has_verdict '$CRQ'"
# ★ Portability, from a cross-model review of this commit: `\b` is a GNU grep
# extension and BSD grep (macOS) reads `verdict\b` as literal `verdictb`, so a
# `\b` here would silently stop matching every prose verdict on one whole
# platform. This is the assertion that fails if someone reintroduces it.
check "verdict matched without \\b"     "has_verdict '$CRV'"
check "no \\b in the verdict patterns"  "! grep -q 'verdict.b)' '$ROOT/lib/cadre/core/classify.py'"
# ★ A sign-off block appended after the verdict must not push it out of the
# window. A wrapper adding a footer is exactly the shape ADDING-AN-AGENT.md warns
# adapters against, and a tight tail would have missed it.
CRS=$(mktemp)
{ echo "No defects worth filing."; echo "Verdict: ship it"; echo
  for i in $(seq 9); do echo "  generated by some-cli v1.2, see docs line $i"; done; } > "$CRS"
check "a verdict behind a footer counts" "has_verdict '$CRS'"
rm -f "$CRF" "$CRZ" "$CRE" "$CRV" "$CRL" "$CRQ" "$CRS"

echo "== ★ the EXPENSIVE direction: real clean reviews must stay ok =="
# ★★ This block is the one that matters most, and it did not exist until two
# cross-model reviews pointed out that the suite locked the three non-reviews and
# the coderabbit edges while leaving the destructive side to a stub that had been
# edited to say "Verdict: ship it". `inconclusive` means no findings AND no
# verdict, so every closer missing from has_verdict is a REAL review dropped from
# the synthesis. These are ordinary sign-offs, not exotic ones.
CD=$(mktemp -d -p "$SANDBOX")
i=0
while IFS= read -r closer; do
  i=$((i + 1))
  printf 'I read the whole diff. It only renames a local and adds a comment.\n\n%s\n' "$closer" > "$CD/c$i"
  check "clean closer stays ok: $closer" "has_verdict '$CD/c$i'"
done <<'CLOSERS'
No issues found.
No issues found
LGTM
LGTM, nice cleanup.
Looks good to me.
Approved.
Nothing to flag.
Nothing to report.
All good.
All clear.
Safe to merge.
Ready to merge.
I recommend merging this.
No defects found.
No problems here.
No concerns.
**Verdict:** ship it
## Verdict
- **Verdict:** should-fix
Overall verdict: blocking
Conclusion: do not merge.
Recommendation: hold this one.
CLOSERS
# ★ Top-heavy layout: the bottom line leads and the analysis follows for pages.
# tail alone would never see it, which is why the head window exists and why it
# is six lines rather than three.
TH=$(mktemp)
{ echo "# Review of the change"; echo; echo "## Verdict"; echo; echo "Ship it."; echo
  for i in $(seq 40); do echo "Then a paragraph of analysis, line $i, no severities."; done; } > "$TH"
check "top-heavy verdict stays ok"      "has_verdict '$TH'"
# ★ Loose declaration forms. Only the flush-left `findings=N` was tested before.
DF=$(mktemp)
for form in 'findings=0' '**findings=0**' 'Findings: 0' 'findings = 12' '`findings=3`'; do
  printf '%s\nsome body text\n' "$form" > "$DF"
  check "declaration form: $form"       "has_verdict '$DF'"
done
rm -f "$TH" "$DF"
# ★ pipefail regression. Two independent reviews claimed `grep -q` SIGPIPEs the
# upstream `sed` and poisons the pipeline under `set -o pipefail`, filing real
# reviews as non-reviews. It does not, because head/tail bound the stream to a
# dozen short lines -- but the claim is reasonable enough to keep a test for, so
# that if someone removes the bound the failure is loud instead of intermittent.
BIG=$(mktemp)
{ echo "Verdict: ship it"; for i in $(seq 5000); do echo "filler line $i"; done
  echo "No issues found."; } > "$BIG"
check "big artifact, match at edge"     "has_verdict '$BIG'"
rm -f "$BIG"

echo "== ★ chrome-stripping must not eat the review itself =="
# Found by a codex-led panel on cadre's own diff: `/^> build /d` was written to
# drop opencode's banner and also deleted a reviewer's markdown blockquote that
# happened to start with the word build. Silent loss of review content is worse
# than the chrome it was removing.
ESC=$(printf '\033')
STRIP="sed -e 's/${ESC}\[[0-9;?]*[a-zA-Z]//g' -e '1,5{' -e '/^> build · /d' -e '}'"
BQ='> build the release pipeline silently fails'
check "a '> build ...' quote survives" "[ \"\$(printf '%s\n' '$BQ' | $STRIP)\" = '$BQ' ]"
check "the real banner still goes"     "[ -z \"\$(printf '> build · m\n' | $STRIP | tr -d '[:space:]')\" ]"
# ★ Anchored to the first lines too: the banner cannot appear deep in a review,
# but a quoted example of one can.
check "a late banner-lookalike stays"  "[ -n \"\$(printf 'a\nb\nc\nd\ne\nf\n> build · m\n' | $STRIP | grep '^> build')\" ]"

echo "== ★ no GNU-only sed escapes =="
# Found by a panel reviewer: `\x1b` is a GNU sed extension. BSD sed (macOS)
# reads it as a literal `x1b`, matches nothing, and every strip built on it
# silently no-ops -- so the chrome-only run above is filed as a clean review
# again, on a whole platform, with no error raised. A silent no-op is the worst
# available failure, so this bans the construct rather than trusting a comment.
# Comment lines are exempt: the comments explaining this ban say `\x1b`, and the
# first version of this check failed on them.
check "no \\x1b in shipped code" \
  "! grep -rn 'x1b' $ROOT/bin $ROOT/lib $ROOT/agents.d | grep -qvE ':[[:space:]]*#'"

echo "== ★ the prompt must name the delimiters the harness actually emits =="
# A remediation commit renamed the partial delimiter in bin/cadre and left
# lib/prompts/synthesize.md teaching the old string, so the static rule no
# longer bound to anything in the body. The suite asserted the emitted string
# and the prompt's text separately, and neither noticed they had stopped
# matching. Assert the SAME literal against both, so a rename must touch both.
#
# ★ Searched across bin/ and lib/ rather than at bin/cadre, because the thing
# being asserted is the PAIRING and the emitting file is allowed to move. It
# already has: cmd_synthesize now lives in lib/engine/synthesize.sh, and pinning
# the path failed these two checks on a pure relocation while the prompt and the
# harness still agreed perfectly -- a false alarm that teaches the next person to
# edit the test instead of reading it. Recursive is also what the \x1b ban above
# does, for the same reason.
P_PARTIAL='===== REVIEWER (PARTIAL, THIS REVIEWER STOPPED EARLY):'
P_CAPPED='===== REVIEWER (COMPLETE, BUT CADRE SENT ONLY ITS FIRST'
check "harness emits the partial delimiter" "grep -rqF '$P_PARTIAL' $ROOT/bin $ROOT/lib"
check "prompt teaches the partial delimiter" "grep -qF '$P_PARTIAL' $ROOT/lib/prompts/synthesize.md"
check "harness emits the capped delimiter"  "grep -rqF '$P_CAPPED' $ROOT/bin $ROOT/lib"
check "prompt teaches the capped delimiter" "grep -qF '$P_CAPPED' $ROOT/lib/prompts/synthesize.md"

echo "== ★ a retry must not destroy the partial it is retrying =="
# Also from the codex panel, and a regression introduced the same day: the
# benchmark path deleted the previous .partial BEFORE the replacement attempt,
# so a retry that produced nothing took the only copy of real findings with it.
#
# ⚠ STRUCTURAL, not behavioural. Reaching this at runtime needs a registered
# pass with a corrected answer key, which is a model-built fixture and does not
# belong in a suite that runs in seconds. So this asserts the shape of the code
# instead, which is weaker than a real run: it would not catch a third place
# that deletes the file. It exists to stop this exact line coming back.
PRE=$(grep -E 'Path\(f"\{f\}\.(failed|inconclusive|partial)"\)\.unlink' "$ROOT/lib/cadre/benchmark/pass_runner.py" | head -n 2)
check "pre-attempt unlink spares .partial" "! grep -q 'partial' <<<\"\$PRE\""
check "pre-attempt unlink still clears .failed" "grep -q 'failed' <<<\"\$PRE\""
check "success clears the stale .partial" \
  "grep -A3 'if state == \"ok\":' '$ROOT/lib/cadre/benchmark/pass_runner.py' | grep -q 'partial'"

echo "== ★ a partial reviewer must not corrupt the agreement math =="
# The synthesizer is told the counts. If a partial review arrives under the same
# delimiter as a complete one, tagging a finding [1/3] reads as two dissents when
# really it is one reviewer and two absences. `echoer` replays the prompt it was
# handed, so these assert on what the synthesizer was TOLD, not on a stub's answer.
D=$(case_dir synth_partial); S="$D/src"
git -C "$S" checkout -qb feature; echo x >> "$S/app.js"; git -C "$S" commit -qam f
OUT=$(run_cadre "$D" review --roster good,good2,trunc,dead --synth echoer --base main "$S")
R="$D/state/reviews/$(ls "$D/state/reviews" | head -1)"
P="$R/synthesis.md"
check "synthesis ran with a partial"   "[ -s '$P' ]"
check "partial gets its OWN delimiter" "grep -q 'PARTIAL, THIS REVIEWER STOPPED EARLY): trunc' '$P'"
check "complete reviews stay plain"    "grep -qE '^===== REVIEWER: good =====' '$P'"
check "partial text still delivered"   "grep -q 'partial finding' '$P'"
check "unraised = neither side"          "grep -q 'counts in NEITHER' '$P'"
check "and never a Disagreement"         "grep -q 'under Disagreements' '$P'"
check "dead reviewer still declared"   "grep -q 'NO USABLE REVIEW: dead' '$P'"
check "panel size stated for dead"     "grep -q 'panel was 4 reviewers' '$P'"
check "dead kept OUT of the tags"      "grep -q 'out of every agreement tag' '$P'"
check "raised-by-partial counts BOTH"  "grep -q 'numerator and the' '$P'"
check "one counting rule, no conflict" "! grep -q 'not out of' '$P'"
check "run line counts the partial"    "grep -q '3 review(s) (2 full, 1 partial)' <<<\"\$OUT\""

# ★ Over the byte cap, `head -c` MAKES a review partial: it goes silent about
# everything past the cut for the same reason a truncated one does. Re-labelled,
# or the rule above skips the very reviews this code truncated.
OUT=$(CADRE_SYNTH_MAX=100 run_cadre "$D" review --roster good,good2 --synth echoer \
        --base main --label capped "$S")
P="$D/state/reviews/capped/synthesis.md"
check "cap truncation is announced"    "grep -q 'over CADRE_SYNTH_MAX' <<<\"\$OUT\""
check "a cut review says CADRE cut it"  "grep -q 'BUT CADRE SENT ONLY ITS FIRST' '$P'"
check "and is NOT called stopped-early" "! grep -q 'STOPPED EARLY): good' '$P'"
check "and the silence rule travels"   "grep -q 'counts in NEITHER' '$P'"
# ★ Every survivor capped is the case that exposed the two meanings of $n: the
# console counted only reviews sent whole, so it announced "synthesizing 0
# review(s)" and then synthesized two. Found by a grok-led panel.
check "never announces 0 while merging" "! grep -q 'synthesizing 0 review' <<<\"\$OUT\""
check "capped counted in the run line"  "grep -q '2 review(s) (0 full, 2 sent short)' <<<\"\$OUT\""

# ★ The same count in prose, where it is handed to the MODEL rather than the
# reader: a capped reviewer did return a complete review, cadre just sent part
# of it. Needs a dead reviewer present, since that is the block carrying the
# sentence, and a capped one, since $n and the completed count only diverge
# when something was cut.
OUT=$(CADRE_SYNTH_MAX=100 run_cadre "$D" review --roster good,good2,dead --synth echoer \
        --base main --label capdead "$S")
P="$D/state/reviews/capdead/synthesis.md"
check "capped counted as completed"    "grep -q 'of whom 2' '$P'"
check "and the dead one is not"        "grep -q 'panel was 3 reviewers' '$P'"

# ★ The adapter's own verdict outranks anything cadre infers from the text. A
# short partial that merely DISCUSSES rate limiting matched rate_limited() and
# was binned `failed`, findings and all, because that keyword check ran before
# the truncation marker. Found by a grok-led panel, on a diff where reviewing
# cadre's own 429 handling is what produces the shape.
OUT=$(run_cadre "$D" review --roster ratepart,good --synth none \
        --base main --label ratepart "$S")
R="$D/state/reviews/ratepart"
check "rate-limit TALK is not a failure" "! ls '$R'/ratepart-*.md.failed >/dev/null 2>&1"
check "it is degraded, findings kept"    "grep -q 'retries forever' '$R'/ratepart-*.md.partial"

# ★ A REAL rate limit must still give up loudly -- and say so in the documented
# contract shape at the TOP of the file, not appended under whatever the adapter
# printed. The note used to go at the end, which is exactly where it displaced a
# tail-anchored marker.
OUT=$(CADRE_RETRIES=1 run_cadre "$D" review --roster ratelim,good --synth none \
        --base main --label ratelim "$S")
R="$D/state/reviews/ratelim"
check "a real rate limit still fails"   "ls '$R'/ratelim-*.md.failed >/dev/null 2>&1"
check "give-up note leads the file"     "head -1 '$R'/ratelim-*.md.failed | grep -q '^DID NOT COMPLETE, rate limited'"
check "and the error text is kept"      "grep -q '429 too many requests' '$R'/ratelim-*.md.failed"
# ★ The verdict is the discriminator. Same words, zero findings, a bottom line:
# a review, filed ok, and NOT retried -- the retries are the expensive half.
OUT=$(CADRE_RETRIES=3 CADRE_RETRY_WAIT=1 run_cadre "$D" review --roster ratereview --synth none \
      --base main --label ratereview "$S")
R="$D/state/reviews/ratereview"
check "clean review of throttle code is ok"  "ls '$R'/ratereview-*.md >/dev/null 2>&1"
check "and not filed failed"                 "! ls '$R'/ratereview-*.md.failed >/dev/null 2>&1"
check "and was never retried"                "! grep -q 'rate limited, waiting' <<<\"\$OUT\""
check "and the adapter was called exactly once" "[ \$(wc -l < '$D/ratereview.calls') -eq 1 ]"
# The refusal shapes has_verdict would have let through.
printf 'Request not approved: 429 rate limit exceeded.\n' > "$D/notapproved.txt"
check "unit: 'not approved: 429' is still failed" "[ \"\$(classify_run '$D/notapproved.txt' 0)\" = failed ]"
printf 'Error: rate limit exceeded.\nRecommendation: retry after 60 seconds.\n' > "$D/recommend.txt"
check "unit: 'Recommendation: retry' is still failed" "[ \"\$(classify_run '$D/recommend.txt' 0)\" = failed ]"
# ★ Budget and window refusals: filed failed, NOT retried. The retries were
# 8.7 hours of a single-lane queue on the live runner.
OUT=$(CADRE_RETRIES=3 CADRE_RETRY_WAIT=1 run_cadre "$D" review --roster budget,window,tier,good --synth none \
      --base main --label budget "$S")
R="$D/state/reviews/budget"
check "budget refusal is failed"             "ls '$R'/budget-*.md.failed >/dev/null 2>&1"
check "budget refusal is not retried"        "! grep -q 'rate limited, waiting' <<<\"\$OUT\""
check "budget refusal is named"              "grep -q 'OUT OF BUDGET' <<<\"\$OUT\""
check "budget banner leads the artifact"     "head -1 '$R'/budget-*.md.failed | grep -q 'out of budget, not retried'"
check "window refusal is failed"             "ls '$R'/window-*.md.failed >/dev/null 2>&1"
check "window refusal is named"              "grep -q 'usage window CLOSED' <<<\"\$OUT\""
check "window banner leads the artifact"     "head -1 '$R'/window-*.md.failed | grep -q 'usage window closed, not retried'"
# ★ #48, the same treatment for a window that exits ZERO. Before the fix this
# one was `inconclusive`, so the refusal chain was never asked and the artifact
# was never named a window. It was not retried either way -- the loop breaks on
# anything classify_run does not call `failed` -- so these four pin the naming
# and the filing, not the retry. (The retry is what the benchmark path's exit-6
# test below pins.)
check "tier limit is failed"                 "ls '$R'/tier-*.md.failed >/dev/null 2>&1"
check "tier limit is not retried"            "[ \$(grep -c 'rate limited, waiting' <<<\"\$OUT\") -eq 0 ]"
check "tier banner leads the artifact"       "head -1 '$R'/tier-*.md.failed | grep -q 'usage window closed, not retried'"
check "tier refusal text is kept"            "grep -q 'Switch to another model' '$R'/tier-*.md.failed"
check "the rest of the panel still ran"      "ls '$R'/good-*.md >/dev/null 2>&1"
check "unit: a refusal with no verdict is still failed" "[ \"\$(classify_run '$R'/../ratelim/ratelim-*.md.failed 0)\" = failed ]"

echo "== ★ #61 a closed window is remembered, and the seat skipped until it lifts =="
# The window stub above states "resets 5am (UTC)", a real clock time, so the
# refusal it just gave is now on record under $CADRE_HOME/windows. The next
# review must not dispatch that seat at all: `skipped`, out of the counts,
# named in the report with the reset -- the same shape a capability skip takes.
check "window: the refusal was recorded"     "ls '$D'/state/windows/window-* >/dev/null 2>&1"
check "window: the log says until when"      "grep -q 'seat skipped until 20' <<<\"\$OUT\""
OUT=$(CADRE_RETRIES=3 CADRE_RETRY_WAIT=1 run_cadre "$D" review --roster window,good --synth none \
      --base main --label window2 "$S")
R2="$D/state/reviews/window2"
check "window: second review SKIPS the seat"  "grep -q 'window: SKIPPED, usage window closed until 20' <<<\"\$OUT\""
check "window: nothing was dispatched for it" "! ls '$R2'/window-*.md* >/dev/null 2>&1"
check "window: report names it, with the reset" "grep -q 'SKIPPED, usage window closed until 20.*stated the reset' '$R2/report.md'"
check "window: slots.tsv rows it as skipped"  "awk -F '\t' '\$2 == \"window\" && \$4 == \"skipped\"' '$R2/slots.tsv' | grep -q ."
check "window: counted as skipped, not failed" "grep -q '1 ok, 0 degraded, 0 inconclusive, 0 failed, 1 skipped' <<<\"\$OUT\""
check "window: the rest of the panel ran"     "ls '$R2'/good-*.md >/dev/null 2>&1"
# Once the stated reset passes the seat is asked again. Nothing is benched on
# a record older than its own refusal.
printf '1\n' > "$(ls "$D"/state/windows/window-*)"
OUT=$(CADRE_RETRIES=3 CADRE_RETRY_WAIT=1 run_cadre "$D" review --roster window,good --synth none \
      --base main --label window3 "$S")
check "window: an expired record dispatches again" "grep -q 'usage window CLOSED' <<<\"\$OUT\""
check "window: and was not skipped"            "! grep -q 'window: SKIPPED' <<<\"\$OUT\""

# A quota closure is unavailable coverage, not an intentional scope exclusion.
# Repeating an all-failed panel must not turn it into a successful empty panel.
OUT=$(run_cadre "$D" review --roster window --synth none --base main --label windowonly "$S"); RC=$?
check "window: an entirely cached panel still fails" "[ $RC -eq 1 ]"
check "window: empty panel names the closed windows" "grep -q 'no usable reviews; 1 reviewer(s) skipped because usage windows are closed' <<<\"\$OUT\""
check "window: empty panel keeps its report" "[ -s '$D/state/reviews/windowonly/report.md' ]"
OUT=$(run_cadre "$D" review --roster window,dead --synth none --base main --label windowdead "$S"); RC=$?
check "window: cached seat plus a failed peer still fails" "[ $RC -eq 1 ]"
check "window: failed peer artifact survives" "ls '$D/state/reviews/windowdead'/dead-*.md.failed >/dev/null 2>&1"

# The synthesizer is charged to the same spec. A cached reviewer must not be
# immediately dispatched again as the synthesizer; a synth-only refusal must
# create that same cache and stop after one attempt, including a zero exit.
cat > "$D/agents.d/window.sh" <<A
run_window() {
  echo called >> "$D/window.calls"
  printf 'Subscription quota exhausted. Your usage window resets at 2099-01-01T00:00:00Z.\\n'
}
A
: > "$D/window.calls"
OUT=$(CADRE_RETRIES=3 CADRE_RETRY_WAIT=1 run_cadre "$D" review --roster window,good,good2 --synth window \
      --base main --label windowsynthcached "$S")
R2="$D/state/reviews/windowsynthcached"
check "window synth: cached spec is not dispatched in either role" "[ ! -s '$D/window.calls' ]"
check "window synth: skip is explicit in console and report" "grep -q 'synthesis SKIPPED, usage window closed until' <<<\"\$OUT\" && grep -q 'Synthesis.*SKIPPED, usage window closed until' '$R2/report.md'"
check "window synth: engine records skipped synthesis" "jq -e '.synthesis.status == \"skipped\"' '$R2/findings.json' >/dev/null"
check "window synth: both original reviews remain" "ls '$R2'/good-*.md '$R2'/good2-*.md >/dev/null 2>&1"
rm -f "$D"/state/windows/window-*
OUT=$(CADRE_RETRIES=3 CADRE_RETRY_WAIT=1 run_cadre "$D" review --roster good,good2 --synth window \
      --base main --label windowsynthnew "$S")
R2="$D/state/reviews/windowsynthnew"
check "window synth: a fresh refusal gets exactly one call" "[ \$(wc -l < '$D/window.calls') -eq 1 ]"
check "window synth: a zero-exit refusal is failed" "jq -e '.synthesis.status == \"failed\"' '$R2/findings.json' >/dev/null && [ -s '$R2/synthesis.md.failed' ]"
check "window synth: raw refusal survives" "grep -q 'Subscription quota exhausted' '$R2/synthesis.md.failed'"
check "window synth: refusal records its reset" "[ \"\$(cat '$D'/state/windows/window-*)\" = 4070908800 ]"
check "window synth: refusal does not wait or retry" "! grep -q 'synthesis rate limited' <<<\"\$OUT\""
OUT=$(CADRE_RETRIES=3 CADRE_RETRY_WAIT=1 run_cadre "$D" review --roster good,good2 --synth window \
      --base main --label windowsynthnext "$S")
check "window synth: next panel reuses the synth-only refusal" "[ \$(wc -l < '$D/window.calls') -eq 1 ] && grep -q 'synthesis SKIPPED, usage window closed until' <<<\"\$OUT\""
rm -f "$D"/state/windows/window-*
sed 's/Subscription quota exhausted/API error 429: Subscription quota exhausted/' "$D/agents.d/window.sh" > "$D/agents.d/window.sh.tmp"
mv "$D/agents.d/window.sh.tmp" "$D/agents.d/window.sh"
: > "$D/window.calls"
OUT=$(CADRE_RETRIES=3 CADRE_RETRY_WAIT=1 run_cadre "$D" review --roster good,good2 --synth window \
      --base main --label windowsynth429 "$S")
check "window synth: a 429 with a reset is not retried" "[ \$(wc -l < '$D/window.calls') -eq 1 ] && ! grep -q 'synthesis rate limited' <<<\"\$OUT\""
check "window synth: the 429 refusal is preserved as failed" "grep -q 'API error 429' '$D/state/reviews/windowsynth429/synthesis.md.failed'"

# A healthy merge can discuss the window implementation itself. Its verdict
# keeps that prose out of the refusal cache, just as on the reviewer path.
cp "$D/bin/good" "$D/bin/windowtalk"
cat > "$D/agents.d/windowtalk.sh" <<'A'
run_windowtalk() {
  echo 'The usage window resets at 2099-01-01T00:00:00Z in this fixture.'
  for i in $(seq 1 15); do echo 'The reviewers agree that the implementation preserves their findings.'; done
  echo 'Verdict: ship it'
}
A
OUT=$(run_cadre "$D" review --roster good,good2 --synth windowtalk \
      --base main --label windowsynthtalk "$S")
check "window synth: a merge discussing reset logic remains usable" "[ -s '$D/state/reviews/windowsynthtalk/synthesis.md' ]"
check "window synth: review prose does not create a window record" "! ls '$D'/state/windows/windowtalk-* >/dev/null 2>&1"

echo "== ★ a synthesis QUOTING a marker is not a truncated synthesis =="
# The synthesis prompt asks the model to report which reviewers were cut off, so
# a correct merge can legitimately END by quoting a _TRUNCATED line -- the exact
# window a tail-anchored text check inspects. No window fixes that: the check
# must both catch a real truncated merge and ignore a quoted one, and the bytes
# are identical. So the marker is not read here at all; the EXIT STATUS is.
# These two stubs print the SAME text and differ only in what they return.
OUT=$(run_cadre "$D" review --roster good,good2 --synth synthquote \
        --base main --label sq "$S")
check "quoted marker survives"        "[ -s '$D/state/reviews/sq/synthesis.md' ]"
check "and is not filed as failed"    "[ ! -e '$D/state/reviews/sq/synthesis.md.failed' ]"
# ★ A healthy SHORT merge that discusses rate limiting. Two of the three retry
# loops were taught to stop trusting the keyword scan; this one was left, so a
# merge like this burned three retries of the synthesizer's quota and was then
# filed failed with a healthy panel underneath it. Merging reviews of THIS repo
# is what produces the text.
OUT=$(run_cadre "$D" review --roster good,good2 --synth synthrate \
        --base main --label sr "$S")
check "rate-limit TALK in a merge is ok" "[ -s '$D/state/reviews/sr/synthesis.md' ]"
check "and burns no retries"             "! grep -q 'synthesis rate limited' <<<\"\$OUT\""
OUT=$(run_cadre "$D" review --roster good,good2 --synth synthtrunc \
        --base main --label st "$S")
check "same text, nonzero -> failed"  "[ -s '$D/state/reviews/st/synthesis.md.failed' ]"
check "and no synthesis was saved"    "[ ! -e '$D/state/reviews/st/synthesis.md' ]"
check "the reviews survive it"        "ls '$D/state/reviews/st'/good-*.md >/dev/null 2>&1"
# ★ PINNING a deliberate choice, not describing an accident. Under 500 bytes the
# keyword scan IS believed even at exit 0, because some CLIs answer a refusal on
# stdout and still exit clean -- that is the whole reason rate_limited() exists
# on the review path, and kiro has since been caught reporting a quota failure as
# an unrelated tool-approval error, so "the CLI told the truth about why it
# stopped" is not a safe assumption. The floor is where the two risks cross: a
# real merge clears 500 bytes without trying (synthrate needs 60 padding lines to
# do it), while a refusal is one sentence. Fail closed, and loudly -- the reviews
# are still on disk. Change the number here and you are choosing which way a
# refusal-shaped merge goes; do not "clean this up".
cat > "$D/agents.d/synthtiny.sh" <<'A'
run_synthtiny() { echo "429 too many requests"; }
A
OUT=$(run_cadre "$D" review --roster good,good2 --synth synthtiny \
        --base main --label sy "$S")
check "sub-500 refusal shape -> failed" "[ -s '$D/state/reviews/sy/synthesis.md.failed' ]"
check "no synthesis saved for it"       "[ ! -e '$D/state/reviews/sy/synthesis.md' ]"
check "the reviews still survive"       "ls '$D/state/reviews/sy'/good-*.md >/dev/null 2>&1"

echo "== ★ kiro's parting error blames the wrong thing =="
# Measured live, both seats of a 4-reviewer panel. Kiro died for two DIFFERENT
# real reasons and signed off with the same wrong one, as the final line of a
# 50KB transcript -- so the last thing a human reads is an accusation that the
# adapter forgot a flag it demonstrably passes. Not hypothetical: it cost a
# diagnosis. The annotation has to keep the real cause and kill the false one.
K=$(case_dir kiroerr)
mkdir -p "$K/bin"
cat > "$K/bin/kiro-cli" <<'A'
#!/bin/sh
printf '\033[?25hAll tools are now trusted (--trust-all-tools)\n'
printf 'Findings: nothing blocking in the diff.\n'
printf ' \342\226\270 Credits: 3 Time: 4s\n'
printf '\n \342\232\240\357\270\217  Kiro rate limit reached:\n    Request quota exceeded.\n'
printf 'error: Tool approval required but --no-interactive was specified. Use --trust-all-tools to automatically approve tools.\n'
exit 1
A
chmod +x "$K/bin/kiro-cli"
OUT=$(PATH="$K/bin:$PATH" "$ROOT/bin/agentcall" kiro -d /tmp -m ro 'review' 2>&1)
check "the false cause is gone"      "! grep -q '^error: Tool approval required' <<<\"\$OUT\""
check "and is replaced, not dropped" "grep -q 'never the cause' <<<\"\$OUT\""
check "the REAL cause survives"      "grep -q 'Request quota exceeded' <<<\"\$OUT\""
check "the review text survives"     "grep -q 'nothing blocking in the diff' <<<\"\$OUT\""
check "trust banner still stripped"  "! grep -q 'All tools are now trusted' <<<\"\$OUT\""
check "credits footer still stripped" "! grep -q 'Credits:' <<<\"\$OUT\""
check "private-mode escape stripped" "! grep -q '25h' <<<\"\$OUT\""

echo "== ★ pi: silent success is the worst failure =="
# Measured on a real panel seat: openai/gpt-oss-120b ended its turn with a
# `thinking` part and no `text` part, so pi printed nothing and exited 0 -- and
# the seat landed as a 0-byte .failed with no cause written in it. classify_run
# caught the emptiness, but a human opening that file learns nothing. The
# adapter has to name what happened. Nonzero too: returning 0 with no output is
# indistinguishable from a reviewer that looked and found no defects.
PD=$(case_dir pisilent)
printf '#!/bin/sh\nexit 0\n' > "$PD/bin/pi"; chmod +x "$PD/bin/pi"
cp "$ROOT/agents.d/pi.sh" "$PD/agents.d/"
OUT=$(CADRE_AGENTS_D="$PD/agents.d" PATH="$PD/bin:$PATH" \
      "$ROOT/bin/agentcall" pi -d /tmp -m ro -M openrouter/openai/gpt-oss-120b 'review' 2>&1); RC=$?
check "silent pi is not a clean pass" "[ $RC -ne 0 ]"
check "and says it did not complete"  "grep -q '^DID NOT COMPLETE' <<<\"\$OUT\""
check "it names the reasoning cause"  "grep -q 'reasoning and no text part' <<<\"\$OUT\""
check "and names the model"           "grep -q 'openrouter/openai/gpt-oss-120b' <<<\"\$OUT\""
# A model that DOES emit text must pass through untouched, exit code included.
printf '#!/bin/sh\necho "REVIEW: one finding."\nexit 0\n' > "$PD/bin/pi"
OUT=$(CADRE_AGENTS_D="$PD/agents.d" PATH="$PD/bin:$PATH" \
      "$ROOT/bin/agentcall" pi -d /tmp -m ro 'review' 2>&1); RC=$?
check "a talking pi passes through"   "grep -q 'REVIEW: one finding' <<<\"\$OUT\""
check "and keeps its exit code"       "[ $RC -eq 0 ]"
# ★ The prompt reaches pi from a FILE, never a pipe, and rc is why. Piping it
# under `set -o pipefail` (bin/agentcall:16) meant a pi that exits without
# draining stdin left printf holding SIGPIPE, and pipefail returned 141 as the
# pipeline's status -- so the assertion above came down to which process the
# scheduler finished first. It passed here and on CI's push event while failing
# on the pull_request event for the SAME sha. This stub refuses a FIFO, so the
# regression is deterministic instead of a race.
printf '#!/bin/sh\nif [ -p /dev/stdin ]; then echo "STDIN IS A PIPE"; exit 9; fi\necho "REVIEW: one finding."\nexit 0\n' > "$PD/bin/pi"
OUT=$(CADRE_AGENTS_D="$PD/agents.d" PATH="$PD/bin:$PATH" \
      "$ROOT/bin/agentcall" pi -d /tmp -m ro 'review' 2>&1); RC=$?
check "the prompt arrives on a file, not a pipe" "[ $RC -eq 0 ]"
check "and the review still comes back"          "grep -q 'REVIEW: one finding' <<<\"\$OUT\""
# A REAL failure keeps its nonzero status rather than being masked as empty.
printf '#!/bin/sh\necho "400: model not found"\nexit 1\n' > "$PD/bin/pi"
OUT=$(CADRE_AGENTS_D="$PD/agents.d" PATH="$PD/bin:$PATH" \
      "$ROOT/bin/agentcall" pi -d /tmp -m ro 'review' 2>&1); RC=$?
check "a real error stays nonzero"    "[ $RC -ne 0 ]"
check "and keeps the provider text"   "grep -q '400: model not found' <<<\"\$OUT\""
# ★ issue #33: run_pi's stdin pipe carries the prompt PLUS the format contract,
# and the contract must carry the two hooks the classifier actually reads -- a
# bold severity label and a closing Verdict: line. pi_output_contract alone, in
# a subshell: no run_pi, no pi binary, no network.
contract=$( . "$ROOT/agents.d/pi.sh" >/dev/null 2>&1; pi_output_contract )
check "pi adapter appends output contract (issue #33)" \
  "grep -q 'Verdict:' <<<\"\$contract\" && grep -qF -- '**blocking**' <<<\"\$contract\""

echo "== ★ claudecr: /code-review per level as a seat (#42) =="
# Stub `claude` on PATH; the adapter's own contract logic is what is under test.
CD=$(case_dir claudecr); cp "$ROOT/agents.d/claudecr.sh" "$ROOT/agents.d/claude.sh" "$CD/agents.d/"
printf '#!/bin/sh\nprintf "%%s\\n" "$@" > "%s/claude.argv"\necho "**blocking**"\necho "src/x.js:3 -- missing await"\necho "Verdict: blocking"\n' "$CD" > "$CD/bin/claude"; chmod +x "$CD/bin/claude"
OUT=$(CADRE_AGENTS_D="$CD/agents.d" PATH="$CD/bin:$PATH" "$ROOT/bin/agentcall" claudecr -d /tmp -m ro -M low 2>&1 </dev/null); RC=$?
check "claudecr: review passes through"          "grep -q 'missing await' <<<\"\$OUT\" && [ $RC -eq 0 ]"
check "claudecr: argv leads with the slash command" "head -2 '$CD/claude.argv' | grep -q '^/code-review low'"
check "claudecr: and appends the format contract"  "grep -q 'Verdict:' '$CD/claude.argv' && grep -qF -- '**blocking**' '$CD/claude.argv'"
check "claudecr: ro carries the claude deny list"  "grep -q -- '--disallowedTools' '$CD/claude.argv' && grep -qw 'Workflow' '$CD/claude.argv'"
# ★ Never a base target: probed, it makes the skill review nothing.
check "claudecr: no base commit in the argv"       "! grep -qE '^[0-9a-f]{40}$' '$CD/claude.argv'"
# A level is required, and a bad one is refused -- both as misconfiguration,
# the operator's fault, never a verdict on the model.
OUT=$(CADRE_AGENTS_D="$CD/agents.d" PATH="$CD/bin:$PATH" "$ROOT/bin/agentcall" claudecr -d /tmp -m ro 2>&1 </dev/null)
check "claudecr: no level -> DID NOT RUN, misconfigured" "grep -q '^DID NOT RUN, misconfigured: claudecr needs a level' <<<\"\$OUT\""
OUT=$(CADRE_AGENTS_D="$CD/agents.d" PATH="$CD/bin:$PATH" "$ROOT/bin/agentcall" claudecr -d /tmp -m ro -M ultra 2>&1 </dev/null)
check "claudecr: ultra is refused"                 "grep -q \"^DID NOT RUN, misconfigured: claudecr level 'ultra'\" <<<\"\$OUT\""
printf 'DID NOT RUN, misconfigured: claudecr level x\n' > "$CD/lvl.txt"
check "claudecr: and files as misconfigured"       "[ \"\$(failure_kind '$CD/lvl.txt' 0)\" = misconfigured ]"
# Silence is not a clean pass.
printf '#!/bin/sh\nexit 0\n' > "$CD/bin/claude"; chmod +x "$CD/bin/claude"
OUT=$(CADRE_AGENTS_D="$CD/agents.d" PATH="$CD/bin:$PATH" "$ROOT/bin/agentcall" claudecr -d /tmp -m ro -M medium 2>&1 </dev/null); RC=$?
check "claudecr: silent run is DID NOT COMPLETE"   "grep -q '^DID NOT COMPLETE, claudecr:medium printed no review' <<<\"\$OUT\" && [ $RC -ne 0 ]"
# Nonzero WITH text keeps both: the text is a review, the status is the CLI's.
printf '#!/bin/sh\necho "**should-fix**"\necho "x.js:1 -- thing"\necho "Verdict: should-fix"\nexit 3\n' > "$CD/bin/claude"
OUT=$(CADRE_AGENTS_D="$CD/agents.d" PATH="$CD/bin:$PATH" "$ROOT/bin/agentcall" claudecr -d /tmp -m ro -M low 2>&1 </dev/null); RC=$?
check "claudecr: nonzero with text keeps both"     "grep -q 'x.js:1' <<<\"\$OUT\" && [ $RC -eq 3 ]"
# A clock kill with text on the way is a partial review, not nothing.
printf '#!/bin/sh\necho "**blocking**"\necho "x.js:1 -- partial"\nexit 124\n' > "$CD/bin/claude"
OUT=$(CADRE_AGENTS_D="$CD/agents.d" PATH="$CD/bin:$PATH" "$ROOT/bin/agentcall" claudecr -d /tmp -m ro -M low 2>&1 </dev/null); RC=$?
check "claudecr: timeout with text -> _TRUNCATED"  "grep -q 'x.js:1 -- partial' <<<\"\$OUT\" && tail -1 <<<\"\$OUT\" | grep -q '^_TRUNCATED' && [ $RC -ne 0 ]"
printf '#!/bin/sh\nexit 124\n' > "$CD/bin/claude"
OUT=$(CADRE_AGENTS_D="$CD/agents.d" PATH="$CD/bin:$PATH" "$ROOT/bin/agentcall" claudecr -d /tmp -m ro -M low 2>&1 </dev/null); RC=$?
check "claudecr: timeout with nothing -> DID NOT COMPLETE" "grep -q '^DID NOT COMPLETE.*timeout with no output' <<<\"\$OUT\" && [ $RC -ne 0 ]"
# ★ ro must not fail open when claude.sh is not loaded. agentcall always
# sources the shipped agents.d first, so the only way to test the guard is to
# source the adapter alone and call run_claudecr with the locals it expects.
printf '#!/bin/sh\necho "should not run"\n' > "$CD/bin/claude"; chmod +x "$CD/bin/claude"
OUT=$(PATH="$CD/bin:$PATH" bash -c 'unset CLAUDE_DENY; . "$1"; dir=/tmp mode=ro model=low prompt="" TIMEOUT=5 DRY=""; run_claudecr' _ "$ROOT/agents.d/claudecr.sh" 2>&1 </dev/null)
check "claudecr: ro without CLAUDE_DENY refuses"   "grep -q 'misconfigured: CLAUDE_DENY is unset' <<<\"\$OUT\" && ! grep -q 'should not run' <<<\"\$OUT\""
# Dry run shows the real argv, contract included.
OUT=$(echo hi | CADRE_AGENTS_D="$CD/agents.d" "$ROOT/bin/agentcall" --print-command claudecr -d /tmp -m ro -M xhigh 2>&1)
check "claudecr: dry run carries the contract"     "grep -q 'code-review' <<<\"\$OUT\" && grep -q 'Verdict' <<<\"\$OUT\""
# ★ The three-commit checkout: the skill must see base..HEAD, not the last
# commit alone. The stub records what HEAD^ was when claude ran.
TR=$(mktemp -d -p "$SANDBOX"); git -C "$TR" init -q; git -C "$TR" -c user.name=c -c user.email=c@x commit -q --allow-empty -m base
TB=$(git -C "$TR" rev-parse HEAD); echo a > "$TR/a"; git -C "$TR" add a; git -C "$TR" -c user.name=c -c user.email=c@x commit -qm tracked
echo u > "$TR/u"; git -C "$TR" add u; git -C "$TR" -c user.name=c -c user.email=c@x commit -qm untracked; TH=$(git -C "$TR" rev-parse HEAD)
printf '#!/bin/sh\ngit rev-parse HEAD^ > "%s/parent.txt"; git diff --name-only HEAD^ HEAD > "%s/files.txt"\necho "**nit**"\necho "a:1 -- x"\necho "Verdict: no defects found"\n' "$CD" "$CD" > "$CD/bin/claude"
OUT=$(CADRE_AGENTS_D="$CD/agents.d" PATH="$CD/bin:$PATH" CADRE_PASS_BASE="$TB" "$ROOT/bin/agentcall" claudecr -d "$TR" -m ro -M low 2>&1 </dev/null)
check "claudecr: squashed view has the base as parent" "[ \"\$(cat '$CD/parent.txt')\" = '$TB' ]"
check "claudecr: and the diff carries BOTH commits"    "grep -qx a '$CD/files.txt' && grep -qx u '$CD/files.txt'"
check "claudecr: and HEAD is restored after"           "[ \"\$(git -C '$TR' rev-parse HEAD)\" = '$TH' ]"
# Declarations: it cannot merge, grade, or take a security brief.
DECL=$( . "$ROOT/agents.d/claudecr.sh" >/dev/null 2>&1; cannot_claudecr )
check "claudecr: declares role:synth + role:judge" "grep -q '^role:synth$' <<<\"\$DECL\" && grep -q '^role:judge$' <<<\"\$DECL\" && grep -q '^prompt:security-audit$' <<<\"\$DECL\""
check "claudecr: is promptless"                    "CADRE_AGENTS_D='$ROOT/agents.d' is_promptless claudecr"
check "claudecr: documented in CLI-REFERENCE"      "grep -q 'claudecr' '$ROOT/docs/CLI-REFERENCE.md'"
# ★ Installed means `claude` is on PATH, not `claudecr`. Without bin_claudecr
# the real end-to-end run dispatched the seat as NOT INSTALLED.
printf '#!/bin/sh\nexit 0\n' > "$CD/bin/claude"; chmod +x "$CD/bin/claude"
# ★ grep -x, not -qx: under this suite's pipefail a -q that exits on the first
# match leaves agentcall writing into a closed pipe, and the pipeline reports
# SIGPIPE (141) for a check that actually matched.
check "claudecr: installed when claude is"         "CADRE_AGENTS_D='$CD/agents.d' PATH='$CD/bin:$PATH' '$ROOT/bin/agentcall' --installed 2>/dev/null | grep -x claudecr >/dev/null"
NOCL=$(mktemp -d -p "$SANDBOX"); mkdir -p "$NOCL/bin"
check "claudecr: not installed without claude"     "! env -i PATH='$NOCL/bin:/usr/bin:/bin' HOME='$HOME' CADRE_AGENTS_D='$CD/agents.d' '$ROOT/bin/agentcall' --installed 2>/dev/null | grep -x claudecr >/dev/null"


echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
