#!/usr/bin/env bash
# Test-only Bash wrapper around tests/lib/py_bridge.py so black-box and fixture
# suites invoke the LIVE Python 3 `lib/cadre/` package without legacy `lib/*.sh`.
_PY_BRIDGE_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
_PY_BRIDGE="$_PY_BRIDGE_DIR/py_bridge.py"

_py() { python3 -B "$_PY_BRIDGE" "$@"; }

UNUSABLE='{"items":{},"extras":[],"unusable":true}'
ADJ_UNUSABLE='{"findings":[],"unusable":true}'
mapfile -t HARNESS_FILES < <(_py harness_files)

slug()                   { _py slug "$@"; }
content_sha()            { _py content_sha "$@"; }
harness_sha()            { _py harness_sha "$@"; }
adapter_sha()            { _py adapter_sha "$@"; }
is_promptless()          { _py is_promptless "$@"; }
classify_run()           { _py classify_run "$@"; }
content_empty()          { _py content_empty "$@"; }
failure_kind()           { _py failure_kind "$@"; }
failure_phrase()         { CADRE_TIMEOUT="${CADRE_TIMEOUT:-}" _py failure_phrase "$@"; }
quota_exhausted()        { _py quota_exhausted "$@"; }
rate_limited()           { _py rate_limited "$@"; }
env_blocked()            { _py env_blocked "$@"; }
provider_window_closed() { _py provider_window_closed "$@"; }
window_reset_epoch()     { _py window_reset_epoch "$@"; }
window_record()          { _py window_record "$@"; }
window_closed_until()    { _py window_closed_until "$@"; }
review_findings()        { _py review_findings "$@"; }
has_verdict()            { _py has_verdict "$@"; }
extract_json_slice()     { _py extract_json_slice "$@"; }
extract_json()           { _py extract_json_slice "$@"; }
detect_language()        { _py detect_language "$@"; }
changed_files()          { _py changed_files "$@"; }
secrets_preflight()      { _py secrets_preflight "$@"; }
render_review_prompt()   { _py render_review_prompt "$@"; }
record_event()           { _py record_event "$@"; }
record_rows()            { _py record_rows "$@"; }
meta_field()             { _py meta_field "$@"; }
meta_num()               { _py meta_num "$@"; }
input_lock()             { _py input_lock "$@"; }
key_is_clean()           { _py key_is_clean "$@"; }
key_problems()           { _py key_problems "$@"; }
cost_per_hit()           { _py cost_per_hit "$@"; }
key_item_text()          { _py key_item_text "$@"; }
key_two_sided()          { _py key_two_sided "$@"; }
two_sided_line()         { _py two_sided_line "$@"; }
judge_incoherent()       { _py judge_incoherent "$@"; }
quote_collisions()       { _py quote_collisions "$@"; }
frontload_grade_cost()   { _py frontload_grade_cost "$@"; }
reviewed_commit_line()   { _py reviewed_commit_line "$@"; }
verify_pair()            { _py verify_pair "$@"; }
verify_test_cmd()        { _py verify_test_cmd "$@"; }
mine_fixes()             { _py mine_fixes "$@"; }
engine_severity_lines()  { _py engine_severity_lines "$@"; }
engine_write_findings()  { _py engine_write_findings "$@"; }

grade_report_metrics() {
  local _out
  _out=$(_py grade_report_metrics "$@") || return $?
  eval "$_out"
}

anchor_scan() {
  local _out
  _out=$(_py anchor_scan "$@") || return $?
  eval "$_out"
}

coverage_scan() {
  local _out
  _out=$(_py coverage_scan "$@") || return $?
  eval "$_out"
}

run_gauntlet() (
  _has_go=0
  if declare -F grade_one >/dev/null 2>&1; then
    _has_go=1
    export -f grade_one key_is_clean _py
    export _PY_BRIDGE UNUSABLE
    # Export fixture helper functions/vars inside a subshell so temporary
    # command-prefix vars (e.g. `MISSES=1 grade`) never get promoted to
    # permanent globals in the caller's shell (Bash 5.2 behavior).
    for _fn in runfile gradefile; do
      declare -F "$_fn" >/dev/null 2>&1 && export -f "$_fn"
    done
    for _v in TMP MISSES SPLIT OUTAGE DRIFT_KEY JUDGE_SAYS HITS; do
      [ -v "$_v" ] && export "$_v"
    done
  fi
  CADRE_TEST_GRADE_ONE="$_has_go" \
    CADRE_TEST_SELECTION="${table_selection:-all-runs}" \
    CADRE_TEST_FREEZE="${table_freeze:-0}" \
    _py run_gauntlet "$@"
)
