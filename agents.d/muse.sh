# agentcall adapter: muse  (Meta Muse Code CLI)

notes_muse() {
  cat <<'NOTES'
★ Bad flag combos dump help text and EXIT 0, so the adapter greps the output
for a help dump instead of trusting the exit code. Prompt goes in a file via
--prompt-file: -p/--single is argv and hits MAX_ARG_STRLEN on a diff-sized
prompt, the same ceiling grok's adapter documents.
An unqualified muse seat runs muse-wonder-1.0, stated explicitly so the
report never files a run under a model the CLI silently defaulted. Every run
passes --contributor-mode on (Muse Code 1.4.6+), which Meta bills as the
-contributor tier (verified 2026-10-12: the wire model was
muse-wonder-1.0-contributor). Contributor tier trains on inputs; do not seat it on a private corpus without
the repo owner's say-so. 60 RPM. Untrusted workspaces skip AGENTS.md rules
(warns, continues), which is correct for a review checkout.
★ CADRE_MUSE_CONTRIBUTOR=off drops --contributor-mode (standard tier, no
training on inputs). Needed for muse-ember-1.1: on the contributor tier it
answers "does not exist or you lack access", on the standard tier it answers
(probed 2026-12-11, Muse Code 1.4.25). Unset = on, as before.
NOTES
}

run_muse() {
  local out rc=0 m=() ro=()
  m=(--model "${model:-muse-wonder-1.0}")
  [ "${CADRE_MUSE_CONTRIBUTOR:-on}" = off ] || m+=(--contributor-mode on)
  # Sandbox is ON by default; ro additionally drops write and web tools.
  # Shell reads stay allowed: the review prompt sanctions running targeted
  # tests, same line grok's adapter draws.
  [ "$mode" = ro ] && ro=(--disable-write --disable-web-tools)
  if [ -n "$DRY" ]; then
    _run timeout -k 30 "$TIMEOUT" muse exec "${m[@]}" "${ro[@]}" \
      --workspace "$dir" --disable-approval --prompt-file PROMPTFILE
    return 0
  fi
  out=$(mktemp)
  ( cd "$dir" && timeout -k 30 "$TIMEOUT" muse exec "${m[@]}" "${ro[@]}" \
      --workspace "$dir" --disable-approval --prompt-file "$prompt_file" ) > "$out" 2>&1 || rc=$?
  # The help-dump-on-exit-0 trap: a run that "succeeded" into usage text is a
  # run that never happened.
  if head -5 "$out" | grep -qE '^(Usage: muse|muse exec \[)'; then
    echo "DID NOT RUN, CLI dumped help text (bad flag combo). Raw:"
    head -c 2000 "$out"
    rm -f "$out"
    return 1
  fi
  cat "$out"
  rm -f "$out"
  return "$rc"
}
