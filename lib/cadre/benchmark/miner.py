"""Fix-commit pair miner, optional execution verifier, and `cadre setup`."""

from __future__ import annotations

from collections import Counter
import fnmatch
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from typing import Mapping, Sequence

from ..core.errors import UsageError
from ..core.git_ops import run_git
from ..core.paths import CadreEnv, is_same_or_inside
from ..core.prompts import detect_test_cmd
from .passes import init_home

_REVERT_SUBJ_RE = re.compile(r'^[0-9a-f]+\t[0-9]+\t"?revert', re.IGNORECASE)
_NOISE_SUBJ_RE = re.compile(
    r"bump|release|changeset|v[0-9]+\.[0-9]+\.[0-9]+|typo|lint|format", re.IGNORECASE
)
_CI_SUBJ_RE = re.compile(
    r"tsc|type ?check|deno type|\bCI\b|failing test|flaky|satisfy .* types|jsdoc|comment",
    re.IGNORECASE,
)
_CODE_EXT_RE = re.compile(r"\.(ts|tsx|js|jsx|py|go|rs|java|rb)$")
_TEST_OR_DTS_RE = re.compile(r"(^|/)(tests?|__tests__|spec|e2e)/|\.(test|spec)\.|\.d\.ts$", re.IGNORECASE)
_TEST_PATH_RE = re.compile(r"(^|/)(tests?|__tests__|spec|e2e)/|\.(test|spec)\.", re.IGNORECASE)
_TEST_BASENAME_PATTERNS = (
    "*_test.go",
    "test_*.py",
    "*_test.py",
    "*_spec.rb",
    "spec_*.rb",
    "*_test.rb",
    "test_*.rb",
    "*Test.java",
    "*Tests.java",
    "Test*.java",
)
_HUNK_PRE_RE = re.compile(r"^@@ -([0-9]+)(?:,([0-9]+))?", re.MULTILINE)
_BLAME_SHA_RE = re.compile(r"^([0-9a-f]{40}) ", re.MULTILINE)
_RUST_INLINE_TEST_RE = re.compile(r"(^|[^0-9A-Za-z_])(test|doctest)([^0-9A-Za-z_]|$)")

_NOTEST_HELP = """The test-change filter took most of them. It is the strongest signal that a
defect was real (the author proved it with a test), but a repo that does not
commit tests alongside fixes will never satisfy it, and plenty of working repos
do not.

You do not need the miner. `cadre make-pass` takes the two shas directly:

  cadre make-pass <label> <repo-dir> <target-sha> <fix-sha>

Pick a fix commit you remember, find what it repaired, and read the draft key
carefully. Without the test filter the pairing is a guess, so the burden of
proving the target really introduced the defect moves onto you. ★ Check the
target against the code AROUND it at that time, not against the fix's subject
line: a commit titled "fix: ..." is often a requirements change, and a key built
on one scores every reviewer as missing a bug that was never there."""


def verify_pairs_check(repo: Path | str, cadre_env: CadreEnv, env: Mapping[str, str]) -> Path:
    """Validate preconditions for `--verify` execution checks."""
    top_proc = run_git(repo, ["rev-parse", "--show-toplevel"])
    if top_proc.returncode != 0 or not top_proc.stdout.strip():
        raise UsageError("verification needs a working-tree repository")
    top = Path(top_proc.stdout.strip())
    timeout_raw = env.get("CADRE_VERIFY_TIMEOUT", "120")
    if not timeout_raw.isdigit() or int(timeout_raw) <= 0:
        raise UsageError("CADRE_VERIFY_TIMEOUT must be a positive integer (seconds)")
    if is_same_or_inside(cadre_env.work, top):
        raise UsageError("pair verification CADRE_WORK must be outside the source repo")
    return top


def verify_test_cmd(dest: Path, env: Mapping[str, str]) -> str:
    """Resolve executable test command for `--verify` (expanding targeted prompt placeholders)."""
    override = env.get("CADRE_TEST_CMD", "")
    if override:
        return override
    cmd = detect_test_cmd(dest, env=env)
    mapping = {
        "go test ./<pkg>": "go test ./...",
        "cargo test <name>": "cargo test",
        "pytest <path-to-test-file>": "pytest",
        "npx vitest run <path-to-test-file>": "npx --no-install vitest run",
        "npx jest <path-to-test-file>": "npx --no-install jest",
    }
    return mapping.get(cmd, cmd)


def _extract_archive(repo: Path, rev: str, dest: Path) -> bool:
    proc = run_git(repo, ["archive", rev], text=False)
    if proc.returncode != 0:
        return False
    try:
        with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tf:
            tf.extractall(path=dest)
        return True
    except (tarfile.TarError, OSError):
        return False


def verify_pair(
    repo: Path,
    fix_sha: str,
    cadre_env: CadreEnv,
    receipts_root: Path,
    env: Mapping[str, str],
) -> str:
    """Execute tests at `fix_sha` (green) and with source files reverted to `fix_sha^` (red)."""
    timeout_secs = int(env.get("CADRE_VERIFY_TIMEOUT", "120"))
    receipt = receipts_root / fix_sha
    receipt.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="verify-", dir=cadre_env.work))

    status = "unverified"
    reason = "checkout-error"
    fixed_rc: int | str = ""
    reverted_rc: int | str = ""

    try:
        if _extract_archive(repo, fix_sha, dest):
            cmd = verify_test_cmd(dest, env)
            (receipt / "command.txt").write_text(f"{cmd}\n", encoding="utf-8")
            if not cmd:
                status = "no-test-cmd"
                reason = "no-test-cmd"
            else:
                fixed_rc = _run_verify_cmd(dest, cmd, receipt / "fixed.log", timeout_secs, env)
                reason = "fixed-not-green"
                if fixed_rc == 0:
                    shutil.rmtree(dest, ignore_errors=True)
                    dest.mkdir(parents=True, exist_ok=True)
                    if _extract_archive(repo, fix_sha, dest):
                        diff_names = run_git(
                            repo,
                            ["diff", "--no-renames", "--name-only", "-z", f"{fix_sha}^", fix_sha],
                            text=False,
                        )
                        paths: list[str] = []
                        inline_tests = False
                        for raw_f in diff_names.stdout.split(b"\0"):
                            if not raw_f:
                                continue
                            f = raw_f.decode("utf-8", errors="replace")
                            if not _CODE_EXT_RE.search(f):
                                continue
                            bn = f.rsplit("/", 1)[-1]
                            if any(fnmatch.fnmatchcase(bn, pat) for pat in _TEST_BASENAME_PATTERNS):
                                continue
                            if _TEST_OR_DTS_RE.search(f):
                                continue
                            if f.endswith(".rs"):
                                p1 = run_git(repo, ["show", f"{fix_sha}:{f}"])
                                p2 = run_git(repo, ["show", f"{fix_sha}^:{f}"])
                                combined = (p1.stdout if p1.returncode == 0 else "") + (
                                    p2.stdout if p2.returncode == 0 else ""
                                )
                                if _RUST_INLINE_TEST_RE.search(combined):
                                    inline_tests = True
                            paths.append(f":(literal){f}")

                        reason = "inline-tests-not-separated" if inline_tests else "source-revert-error"
                        if not inline_tests and paths:
                            patch_proc = run_git(
                                repo,
                                ["diff", "--binary", "--no-renames", fix_sha, f"{fix_sha}^", "--", *paths],
                                text=False,
                            )
                            patch_file = receipt / "source-revert.patch"
                            if patch_proc.returncode == 0:
                                patch_file.write_bytes(patch_proc.stdout)
                                apply_env = dict(env)
                                apply_env["GIT_CEILING_DIRECTORIES"] = str(dest.parent)
                                apply_proc = subprocess.run(
                                    ["git", "apply", "--binary", "--", str(patch_file)],
                                    cwd=str(dest),
                                    env=apply_env,
                                    capture_output=True,
                                    check=False,
                                )
                                (receipt / "revert.log").write_bytes(apply_proc.stderr)
                                if apply_proc.returncode == 0:
                                    reverted_rc = _run_verify_cmd(
                                        dest, cmd, receipt / "reverted.log", timeout_secs, env
                                    )
                                    reason = "reverted-not-red"
                                    if 0 < reverted_rc < 124:
                                        status = "verified"
                                        reason = "fixed-green-reverted-red"
    finally:
        shutil.rmtree(dest, ignore_errors=True)

    (receipt / "result.tsv").write_text(
        f"status\treason\tfixed_exit\treverted_exit\n{status}\t{reason}\t{fixed_rc}\t{reverted_rc}\n",
        encoding="utf-8",
    )
    return status


def _run_verify_cmd(
    dest: Path, cmd: str, log_path: Path, timeout_secs: int, env: Mapping[str, str]
) -> int:
    try:
        with log_path.open("wb") as sink:
            proc = subprocess.run(
                ["bash", "-c", cmd],
                cwd=str(dest),
                env=dict(env),
                stdout=sink,
                stderr=subprocess.STDOUT,
                timeout=timeout_secs,
                check=False,
            )
        return proc.returncode
    except subprocess.TimeoutExpired:
        return 124


def mine_fixes(
    repo: Path,
    cadre_env: CadreEnv,
    *,
    limit: int = 150,
    max_age: int = 120,
    verify: bool = False,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """Mine `(fix_sha, target_sha)` rows, printing tally diagnostics to stderr.

    Returns the list of TSV lines (including header).
    """
    e = os.environ if env is None else env
    receipts_root: Path | None = None
    if verify:
        verify_pairs_check(repo, cadre_env, e)
        cadre_env.work.mkdir(parents=True, exist_ok=True)
        ver_dir = cadre_env.home / "verification"
        ver_dir.mkdir(parents=True, exist_ok=True)
        receipts_root = Path(tempfile.mkdtemp(prefix="run-", dir=ver_dir))
        print(
            f"Executing repository tests (not sandboxed); receipts: {receipts_root}",
            file=sys.stderr,
        )

    log_proc = run_git(
        repo,
        [
            "log",
            "--no-merges",
            "-n",
            str(limit),
            "--format=%H%x09%at%x09%s",
            "--grep=^fix",
            "--grep=[Ff]ixes #",
            "-i",
        ],
    )
    fixes = [
        line
        for line in log_proc.stdout.splitlines()
        if line
        and not _REVERT_SUBJ_RE.search(line)
        and not _NOISE_SUBJ_RE.search(line)
        and not _CI_SUBJ_RE.search(line)
    ]

    tsv_lines = ["fix_sha\ttarget_sha\tsrc\ttest\tshare\tage\tfix_subject\tverification"]
    n_cand = n_kept = 0
    d_footprint = d_nosrc = d_notest = d_noblame = d_nodominant = d_share = d_age = 0

    for line in fixes:
        n_cand += 1
        parts = line.split("\t", 2)
        if len(parts) < 3:
            continue
        fix_sha, bt_str, fix_subj = parts[0], parts[1], parts[2]
        bt = int(bt_str) if bt_str.isdigit() else 0

        names_proc = run_git(repo, ["diff", "--name-only", f"{fix_sha}^", fix_sha])
        if names_proc.returncode != 0:
            d_footprint += 1
            continue
        all_files = [f for f in names_proc.stdout.splitlines() if f]
        code_files = [f for f in all_files if _CODE_EXT_RE.search(f)]
        if not (1 <= len(code_files) <= 4):
            d_footprint += 1
            continue

        nsrc = sum(1 for f in code_files if not _TEST_OR_DTS_RE.search(f))
        if nsrc < 1:
            d_nosrc += 1
            continue

        has_test = sum(1 for f in all_files if _TEST_PATH_RE.search(f))
        if has_test < 1:
            d_notest += 1
            continue

        votes: Counter[str] = Counter()
        total = 0
        for f in code_files:
            diff_proc = run_git(repo, ["diff", "-U0", f"{fix_sha}^", fix_sha, "--", f])
            if diff_proc.returncode != 0:
                continue
            for m in _HUNK_PRE_RE.finditer(diff_proc.stdout):
                st = int(m.group(1))
                length = 1 if m.group(2) is None else int(m.group(2))
                if length == 0 or st == 0:
                    continue
                blame_proc = run_git(
                    repo,
                    ["blame", "-l", "--line-porcelain", "-L", f"{st},+{length}", f"{fix_sha}^", "--", f],
                )
                if blame_proc.returncode != 0:
                    continue
                for bm in _BLAME_SHA_RE.finditer(blame_proc.stdout):
                    votes[bm.group(1)] += 1
                    total += 1

        if total == 0:
            d_noblame += 1
            continue

        target_sha, best = votes.most_common(1)[0]
        if not target_sha or target_sha == fix_sha:
            d_nodominant += 1
            continue

        share = (best * 100) // total
        if share < 60:
            d_share += 1
            continue

        at_proc = run_git(repo, ["log", "-1", "--format=%at", target_sha])
        if at_proc.returncode != 0 or not at_proc.stdout.strip().isdigit():
            d_age += 1
            continue
        age = (bt - int(at_proc.stdout.strip())) // 86400
        if age < 0 or age > max_age:
            d_age += 1
            continue

        n_kept += 1
        verification = "unverified"
        if verify and receipts_root is not None:
            verification = verify_pair(repo, fix_sha, cadre_env, receipts_root, e)
        tsv_lines.append(
            f"{fix_sha[:9]}\t{target_sha[:9]}\t{nsrc}\t{has_test}\t{share}%\t{age}\t{fix_subj}\t{verification}"
        )

    print("", file=sys.stderr)
    print(f"kept {n_kept} of {n_cand} fix-shaped commit(s). Dropped:", file=sys.stderr)
    print(f"  {d_footprint:5d}  not 1-4 code files", file=sys.stderr)
    print(f"  {d_nosrc:5d}  no source file outside tests/ or *.d.ts", file=sys.stderr)
    print(f"  {d_notest:5d}  the fix changed no test file", file=sys.stderr)
    print(f"  {d_noblame:5d}  nothing to blame in the parent", file=sys.stderr)
    print(f"  {d_nodominant:5d}  no single dominant target commit", file=sys.stderr)
    print(f"  {d_share:5d}  dominant target under 60% of the blame", file=sys.stderr)
    print(f"  {d_age:5d}  target older than {max_age} days", file=sys.stderr)

    if n_kept == 0 and n_cand > 0:
        print("", file=sys.stderr)
        print(
            "NOTHING SURVIVED. That is a property of this repo's history, not a crash.",
            file=sys.stderr,
        )
        if d_notest >= (n_cand + 1) // 2:
            print(_NOTEST_HELP, file=sys.stderr)
        else:
            print(
                "Try a larger limit (cadre setup <repo> 500) or a longer max age",
                file=sys.stderr,
            )
            print(
                "(mine-fixes.sh <repo> <limit> <max-age-days>) before hand-picking.",
                file=sys.stderr,
            )

    return tsv_lines


def cmd_setup(
    cadre_env: CadreEnv,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run `cadre setup <repo-dir> [limit] [--verify]`."""
    e = os.environ if env is None else env
    repo_arg = ""
    limit_str = "200"
    have_limit = False
    verify_raw = e.get("CADRE_VERIFY_PAIRS", "0")
    verify = verify_raw == "1"
    if verify_raw not in ("0", "1"):
        raise UsageError("CADRE_VERIFY_PAIRS must be 0 or 1")

    for arg in argv:
        if arg == "--verify":
            verify = True
        elif arg.startswith("--"):
            raise UsageError(f"unknown setup option: {arg}")
        elif not repo_arg:
            repo_arg = arg
        elif not have_limit:
            limit_str = arg
            have_limit = True
        else:
            raise UsageError("usage: cadre setup <repo-dir> [limit] [--verify]")

    if not repo_arg:
        raise UsageError("usage: cadre setup <repo-dir> [limit] [--verify]")
    if not limit_str.isdigit() or int(limit_str) <= 0:
        raise UsageError("setup limit must be a positive integer")
    limit = int(limit_str)

    if run_git(repo_arg, ["rev-parse", "--git-dir"]).returncode != 0:
        raise UsageError(f"not a git repo: {repo_arg}")
    top_proc = run_git(repo_arg, ["rev-parse", "--show-toplevel"])
    if top_proc.returncode != 0 or not top_proc.stdout.strip():
        raise UsageError("setup needs a working-tree repository")
    repo = Path(top_proc.stdout.strip())

    if verify:
        verify_pairs_check(repo, cadre_env, e)

    init_home(cadre_env)
    out = cadre_env.home / f"shortlist-{Path(os.path.realpath(repo)).name}.tsv"
    print(f"mining fix-commit pairs in {repo} (last {limit} fix-shaped commits)…")
    tsv_lines = mine_fixes(repo, cadre_env, limit=limit, max_age=120, verify=verify, env=e)
    body = "\n".join(tsv_lines) + "\n"
    out.write_text(body, encoding="utf-8")
    print(body, end="")
    print()

    rows = max(0, len(tsv_lines) - 1)
    if rows == 0:
        print("no pass candidates. See the tally above for which filter emptied the table.")
        print(f"The header-only file is still at: {out}")
        return 0

    print(f"saved: {out}")
    print(
        f"""
Each of the {rows} row(s) is a candidate pass with a source and test change.
The verification column says whether tests passed at fix_sha and failed with
its source changes reverted. Unverified rows remain candidates, not proven bugs.

Pick a row where the fix is a behavioural repair you would have wanted a
reviewer to catch, then:

  cadre make-pass <label> {repo} <target_sha> <fix_sha>"""
    )
    return 0
