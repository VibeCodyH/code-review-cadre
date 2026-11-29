"""Python CLI entrypoint for `cadre` subcommands."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Mapping, Sequence

from .benchmark.adjudicate import cmd_adjudicate
from .benchmark.dataset import cmd_dataset
from .benchmark.doctor import cmd_doctor
from .benchmark.grade import cmd_grade, cmd_run
from .benchmark.miner import cmd_setup
from .benchmark.panel import cmd_panel
from .benchmark.passes import cmd_add_pass, cmd_make_pass
from .core.errors import CadreError, UsageError
from .core.paths import CadreEnv, resolve_cadre_root
from .engine.ledger import cmd_ledger
from .engine.review import cmd_review
from .engine.settle import cmd_settle
from .ops import (
    cmd_agents,
    cmd_lock,
    cmd_onboard,
    cmd_passes,
    cmd_preflight,
    cmd_receipts,
    cmd_seats,
    cmd_selfcheck,
)

# Commands owned by the Python CLI driver.
PYTHON_COMMANDS = frozenset(
    {
        "passes",
        "agents",
        "preflight",
        "lock",
        "selfcheck",
        "doctor",
        "onboard",
        "ledger",
        "receipts",
        "seats",
        "setup",
        "make-pass",
        "add-pass",
        "run",
        "grade",
        "adjudicate",
        "panel",
        "dataset",
        "review",
        "settle",
        "contract-snapshot",
        "export-evidence",
    }
)

USAGE = """\
Code Review Cadre: benchmark AI code reviewers on YOUR repo, staff a panel,
then run that panel on the code you are about to ship.

  cadre setup <repo-dir> [limit] [--verify]
                                        mine pairs; optionally execute tests
  cadre make-pass <label> <repo-dir> <target-sha> <fix-sha>
                                        build the leak-controlled checkout and
                                        DRAFT an answer key for you to correct
  cadre add-pass <label>                register a corrected draft as a pass;
                                        refuses an item that cites no target
                                        line the fix changes
  cadre run <agent-spec> [runs] [label] run a candidate, grade it, recommend a slot
  cadre grade <agent-spec> [runs] [label] [--selection all-runs|first-run] [--freeze]
                                        re-grade outputs; optionally freeze the table
  cadre adjudicate <agent-spec> [runs] [label]
                                        OPEN track. Check EVERY finding the
                                        candidate stated against the checkout it
                                        reviewed; report real / false /
                                        unfalsifiable counts. The keyed score is a
                                        floor, this measures the rest of the review
                                        and never feeds the slot recommendation.
  cadre panel [--save [--force]]        show graded-only cost/hit ranges, then the
                                        coverage matrix; --save writes a commented roster
  cadre review [opts] [target]          run the staffed roster against a REAL
                                        change and collect the reviews
      --base <rev>       diff against this (default: merge-base with the
                         default branch)
      --since <rev>      re-review: the change was last reviewed at <rev>.
                         Reviewers still get the whole base...HEAD diff, but
                         start with <rev>..HEAD, where a fix for an earlier
                         finding breaks something else. <rev> must sit between
                         the base and HEAD. Not with --full.
      --full             review <target> as it STANDS, with no diff. The target
                         can be a repo, a subdirectory, a directory that is not
                         a repo at all, or a single file. Opposite of --base.
                         .gitignore is honoured; refuses a target over
                         CADRE_TARGET_MAX_FILES (2000) or _MAX_KB (20480).
      --all-seats        ignore roster seat gates and run every seat
      --roster a,b,c     override env, project, and $CADRE_HOME rosters
      --jobs N           reviewers in parallel (default 1; they share rate limits)
      --synth <spec>     merge the reviews with this agent (default $CADRE_SYNTH)
      --label <name>     output dir name; labels are single-use, and a label
                         under review by another caller exits 8 (not an error:
                         the run exists, go back to sleep). A label whose run
                         died is reclaimed and the dead dir parked as
                         <label>.stale.<epoch>.
      --force            re-measure a label that already holds a finished
                         review; never displaces a live run
      --prerun <cmd>     run <cmd> once on a throwaway copy of the checkout and
                         give every reviewer the transcript. Off unless you ask.
      --rebut            after the reviews, every seat that returned one is shown
                         the panel's findings without their authors and answers
                         HOLDS / REFUTED / CANNOT TELL for each. cadre counts the
                         answers: survived, retracted, contested or untested,
                         with no tie-break. One extra call per seat. Off unless
                         you ask.
  cadre passes                          list registered passes
  cadre agents                          list adapters
  cadre preflight [--roster a,b,c]      show each roster seat's capability
                                        declarations (what it cannot do).
                                        Without --roster, uses the staffed
                                        roster; with none, lists every adapter
                                        plus known model-level quirks.
  cadre contract-snapshot <response.json> [--compare <snapshot.json>]
                                        offline tool-call contract smoke check;
                                        needs python3. Exits 1 on mismatch,
                                        2 on malformed or unsupported input.
  cadre export-evidence <review-dir> <new-out-dir>
                                        save a linked evidence directory per seat;
                                        offline, requires python3 and a saved diff.
  cadre doctor [--probe]                check the install and the passes
  cadre lock --update                   pin current adapters and prompt sources
  cadre selfcheck                       check those inputs against the lock
  cadre onboard [--brief]               walk through adding a second reviewer
                                        for free. --brief prints a prompt to
                                        hand your own coding agent instead.
  cadre ledger [show|path]              findings you have already ruled on
  cadre settle <review> [--judge spec]  split a review into NEW vs already
                                        settled. Exits 0 when nothing is new.
  cadre receipts [dir ...]              total harness-side spend by family;
                                        defaults to $CADRE_HOME/reviews
  cadre seats [--last N|--all] [dir ...]
                                        per-seat health read back out of the run
                                        record: UNRELIABLE (ok under 80% of the
                                        panels it ran in) and TOO SLOW (over 120s
                                        mean when it succeeds) are separate, and a
                                        skipped panel counts as neither. Defaults
                                        to $CADRE_HOME/reviews and the 5 most
                                        recent panels per seat.

<agent-spec> is anything agentcall takes: "codex", or "opencode:vendor/model".

Environment:
  CADRE_HOME    state dir (default ${XDG_STATE_HOME:-~/.local/state}/cadre)
  CADRE_WORK    where checkouts live. MUST be outside CADRE_HOME, or an agent
                reaches the answer keys by relative path from its own cwd.
  CADRE_JUDGE   agent that grades reviews against the key. Takes the same
                agent:provider/model spec a candidate does. Give it TWO, comma
                separated, and both grade every run: an item they agree on is
                the grade, an item they split on is UNRESOLVED and scores
                nothing. Two graders here split on about one item in three, so
                one judge's reading is a hypothesis, not a measurement. Max 2 --
                beyond that "they agree" becomes a vote.
  CADRE_ADJUDICATOR  agent for `cadre adjudicate`. Required, and deliberately
                NOT defaulted from CADRE_JUDGE: it reads the CHECKOUT to rule on
                whether a finding is real, which the judge never does. Do not
                point it at the candidate being adjudicated.
  CADRE_STACK   one line of context added to the review brief
  CADRE_TEST_CMD  override the detected test command
  CADRE_LOCK_FILE   input lock (default $CADRE_ROOT/cadre.lock.json).
                    Graded runs require matching inputs and python3. Use a
                    separate lock for user adapters or a custom review prompt.
  CADRE_RETRIES     attempts when a call comes back rate limited (default 3)
  CADRE_RETRY_WAIT  first backoff in seconds, doubling, capped at 600 (default 60)
  CADRE_PANEL_MIN   `cadre review` exits 10 when fewer usable seats than this
                    came back (checked after synthesis; every artifact is
                    intact). Off by default. A runner reads the exit code, not
                    the report, and should alert rather than post a thin panel
                    as if it were the one asked for.
"""


def _helper_root(env: Mapping[str, str]) -> Path:
    return Path(env.get("CADRE_ROOT") or resolve_cadre_root()).resolve()


def _run_helper_script(
    root: Path,
    script_name: str,
    rest: Sequence[str],
    env: Mapping[str, str],
) -> int:
    script = root / "lib" / script_name
    if not script.is_file():
        raise UsageError(
            f"helper script not found: {script} "
            "(requires an editable install `pip install -e .` or CADRE_ROOT pointing to a Cadre checkout)"
        )
    proc = subprocess.run(
        [sys.executable, "-B", str(script), *rest],
        env=dict(env),
        check=False,
    )
    return proc.returncode


def dispatch_cli(
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Dispatch one Cadre subcommand and return its process exit code."""
    if not argv or argv[0] in ("", "-h", "--help"):
        sys.stdout.write(USAGE)
        return 0
    cmd, rest = argv[0], list(argv[1:])
    e = os.environ if env is None else env
    if cmd == "contract-snapshot":
        return _run_helper_script(_helper_root(e), "contract-snapshot.py", rest, e)
    if cmd == "export-evidence":
        return _run_helper_script(_helper_root(e), "export-evidence.py", rest, e)
    cadre_env = CadreEnv.from_env(e)

    if cmd == "passes":
        return cmd_passes(cadre_env, rest)
    if cmd == "agents":
        return cmd_agents(cadre_env, rest, env=e)
    if cmd == "preflight":
        return cmd_preflight(cadre_env, rest, env=e)
    if cmd == "lock":
        return cmd_lock(cadre_env, rest)
    if cmd == "selfcheck":
        return cmd_selfcheck(cadre_env, rest)
    if cmd == "doctor":
        return cmd_doctor(cadre_env, rest, env=e)
    if cmd == "onboard":
        return cmd_onboard(cadre_env, rest, env=e)
    if cmd == "ledger":
        return cmd_ledger(cadre_env, rest, env=e)
    if cmd == "receipts":
        return cmd_receipts(cadre_env, rest)
    if cmd == "seats":
        return cmd_seats(cadre_env, rest)
    if cmd == "setup":
        return cmd_setup(cadre_env, rest, env=e)
    if cmd == "make-pass":
        return cmd_make_pass(cadre_env, rest, env=e)
    if cmd == "add-pass":
        return cmd_add_pass(cadre_env, rest)
    if cmd == "run":
        return cmd_run(cadre_env, rest, env=e)
    if cmd == "grade":
        return cmd_grade(cadre_env, rest, env=e)
    if cmd == "adjudicate":
        return cmd_adjudicate(cadre_env, rest, env=e)
    if cmd == "panel":
        return cmd_panel(cadre_env, rest)
    if cmd == "dataset":
        return cmd_dataset(cadre_env, rest)
    if cmd == "review":
        return cmd_review(cadre_env, rest, env=e)
    if cmd == "settle":
        return cmd_settle(cadre_env, rest, env=e)
    raise UsageError(f"unknown command '{cmd}'")


def main(argv: Sequence[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    try:
        return dispatch_cli(args)
    except CadreError as exc:
        print(f"cadre: {exc}", file=sys.stderr)
        if str(exc).startswith("unknown command '"):
            print()
            sys.stdout.write(USAGE)
        return exc.exit_code


if __name__ == "__main__":
    sys.exit(main())
