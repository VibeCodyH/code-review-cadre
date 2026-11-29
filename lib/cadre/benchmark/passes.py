"""Pass lifecycle commands (`make-pass`, `add-pass`) and shared benchmark judge helpers."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Mapping, Sequence

from ..core.agent import capability_block, inspect_adapters, pick_judge, scrubbed_env
from ..core.errors import UsageError
from ..core.git_ops import run_git, secrets_preflight
from ..core.paths import CadreEnv
from ..core.specs import spec_agent, spec_family, spec_model
from .keys import key_is_clean, key_items, key_problems, key_two_sided

_LABEL_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def init_home(cadre_env: CadreEnv) -> None:
    """Create `$CADRE_HOME/{keys,passes.d}` and `$CADRE_WORK`, seeding `passes.conf` if absent."""
    (cadre_env.home / "keys").mkdir(parents=True, exist_ok=True)
    (cadre_env.home / "passes.d").mkdir(parents=True, exist_ok=True)
    cadre_env.work.mkdir(parents=True, exist_ok=True)
    passes_file = cadre_env.home / "passes.conf"
    if not passes_file.is_file():
        shutil.copyfile(cadre_env.root / "templates" / "passes.conf", passes_file)


def judge_specs(raw: str) -> list[str]:
    """Parse comma/newline-separated judge specs, preserving order and deduplicating."""
    out: list[str] = []
    seen: set[str] = set()
    for part in raw.replace(",", "\n").splitlines():
        j = part.strip()
        if not j or j in seen:
            continue
        seen.add(j)
        out.append(j)
    return out


def need_judge(
    cadre_env: CadreEnv, *, env: Mapping[str, str] | None = None
) -> tuple[str, list[str]]:
    """Resolve and validate `$CADRE_JUDGE` (or pick default), returning `(raw_judge, specs)`."""
    e = os.environ if env is None else env
    raw = e.get("CADRE_JUDGE", "")
    if not raw:
        picked = pick_judge(cadre_env, env=e)
        if not picked:
            raise UsageError("no judge CLI installed; set CADRE_JUDGE=<agent[:model]>")
        print(f"judge: {picked} (set CADRE_JUDGE to override)")
        raw = picked

    specs = judge_specs(raw)
    if not specs:
        raise UsageError("no judge available, set CADRE_JUDGE to an agent agentcall can run")

    inspected = inspect_adapters(cadre_env, specs, env=e)
    for j in specs:
        ja = spec_agent(j)
        info = inspected.get(j)
        if info is None or not info.installed:
            raise UsageError(f"CADRE_JUDGE names '{j}' but '{ja}' is not installed")
        blk = capability_block(j, "judge", info=info)
        if blk is not None:
            decl, reason = blk
            raise UsageError(
                f"CADRE_JUDGE '{j}' is blocked by capability preflight ({decl}: {reason})"
            )

    if len(specs) > 2:
        raise UsageError(
            f"CADRE_JUDGE names {len(specs)} judges. Two is the most this scores.\n"
            "     Beyond two, 'they agree' stops being a rule and becomes a vote, and a\n"
            "     majority over three noisy graders reads as consensus while hiding that one\n"
            "     of them dissented. Pick the two whose failures you expect to differ."
        )

    if len(specs) > 1:
        fams = [spec_family(j) for j in specs]
        seen_f: set[str] = set()
        dups: list[str] = []
        for f in fams:
            if f in seen_f and f not in dups:
                dups.append(f)
            seen_f.add(f)
        if dups:
            dup_str = ", ".join(dups)
            print(
                f"⚠ {' '.join(specs)} are both {dup_str} models. Two graders of one lineage agree\n"
                "  where one grader was already confident and split where it was not, so their\n"
                "  agreement is not independent evidence about the candidate."
            )
    return raw, specs


def judge_call(
    cadre_env: CadreEnv,
    judge_spec: str,
    prompt_text: str,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[int, str]:
    """Run one judge invocation in an isolated empty cwd with scrubbed environment."""
    agent = spec_agent(judge_spec)
    model = spec_model(judge_spec)
    empty_dir = Path(tempfile.mkdtemp(prefix="cadre-judge-"))
    try:
        cmd = [str(cadre_env.root / "bin" / "agentcall"), agent]
        if model:
            cmd.extend(["-M", model])
        cmd.extend(["-d", str(empty_dir), "-m", "ro"])
        call_env = scrubbed_env(env)
        call_env["CADRE_AGENTS_D"] = str(cadre_env.agents_d)
        proc = subprocess.run(
            cmd,
            input=prompt_text.encode("utf-8"),
            env=call_env,
            capture_output=True,
            check=False,
        )
        out = (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
        return proc.returncode, out
    finally:
        try:
            empty_dir.rmdir()
        except OSError:
            pass


def cmd_make_pass(
    cadre_env: CadreEnv,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Build a leak-controlled shallow checkout and draft an answer key."""
    if len(argv) < 4:
        raise UsageError("usage: cadre make-pass <label> <repo-dir> <target-sha> <fix-sha>")
    label, repo_arg, target, fix = argv[0], argv[1], argv[2], argv[3]
    if not _LABEL_RE.match(label):
        raise UsageError("label must be [a-zA-Z0-9_-]")

    e = os.environ if env is None else env
    init_home(cadre_env)
    judge_raw, _specs = need_judge(cadre_env, env=e)
    for req in ("git", "jq"):
        if not shutil.which(req, path=e.get("PATH", "")):
            raise UsageError(f"{req} is required but not installed")

    cadre_env.work.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix=f"{label}-", dir=cadre_env.work))
    dest.rmdir()

    repo = Path(repo_arg)
    if run_git(repo, ["cat-file", "-e", f"{target}^{{commit}}"]).returncode != 0:
        raise UsageError(f"no such commit: {target}")
    if run_git(repo, ["cat-file", "-e", f"{fix}^{{commit}}"]).returncode != 0:
        raise UsageError(f"no such commit: {fix}")

    tmpbranch = f"cadre/{label}"
    if run_git(repo, ["rev-parse", "--verify", "-q", tmpbranch]).returncode == 0:
        raise UsageError(f"branch {tmpbranch} already exists in {repo}, pick another label")
    if run_git(repo, ["branch", tmpbranch, target]).returncode != 0:
        raise UsageError(f"could not create {tmpbranch}")

    try:
        clone_proc = subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                "--depth",
                "2",
                "--single-branch",
                "--branch",
                tmpbranch,
                f"file://{os.path.realpath(repo)}",
                str(dest),
            ],
            capture_output=True,
            check=False,
        )
        if clone_proc.returncode != 0:
            raise UsageError("clone failed")
    finally:
        run_git(repo, ["branch", "-D", tmpbranch])

    run_git(dest, ["remote", "remove", "origin"])
    print(f"checkout: {dest}")
    print("history visible to a reviewer:")
    for line in run_git(dest, ["log", "--oneline"]).stdout.splitlines():
        print(f"  {line}")
    cnt_str = run_git(dest, ["rev-list", "--count", "HEAD"]).stdout.strip()
    n_commits = int(cnt_str) if cnt_str.isdigit() else 0
    if n_commits > 2:
        print(f"  ⚠ {n_commits} commits visible, deeper than expected, check for leaks")

    secrets_preflight(dest, allow_secrets=(e.get("CADRE_ALLOW_SECRETS") == "1"))

    print()
    print(f"drafting an answer key with {judge_raw} …")
    keygen_tpl = (cadre_env.root / "lib" / "prompts" / "keygen.md").read_text(
        encoding="utf-8", errors="replace"
    )
    target_show = run_git(repo, ["show", "--stat", "--patch", target], text=False).stdout[:200000].decode(
        "utf-8", errors="replace"
    )
    fix_show = run_git(repo, ["show", "--stat", "--patch", fix], text=False).stdout[:200000].decode(
        "utf-8", errors="replace"
    )
    prompt_body = (
        f"{keygen_tpl}\n"
        f"=============== TARGET COMMIT ({target}) ===============\n"
        f"{target_show}\n"
        f"=============== FIX COMMIT ({fix}) ===============\n"
        f"{fix_show}"
    )

    _rc, draft_out = judge_call(cadre_env, judge_raw, prompt_body, env=e)
    keyfile = cadre_env.home / "keys" / f"{label}.md"
    keyfile.write_text(
        f"<!-- CADRE-DRAFT: machine-written, not yet reviewed by a human.\n"
        f"     Correct it, then delete this comment and run: cadre add-pass {label} -->\n\n"
        f"{draft_out}",
        encoding="utf-8",
    )

    base = "HEAD~1"
    if n_commits < 2:
        print(
            "  ⚠ only one commit visible (target is a root commit), edit the base field in passes.conf by hand"
        )
    meta_line = f"{label}|{target[:9]}|{dest}|{base}|keys/{label}.md\n"
    (cadre_env.home / "passes.d" / f"{label}.meta").write_text(meta_line, encoding="utf-8")

    full_target = run_git(repo, ["rev-parse", f"{target}^{{commit}}"]).stdout.strip()
    full_fix = run_git(repo, ["rev-parse", f"{fix}^{{commit}}"]).stdout.strip()
    (cadre_env.home / "passes.d" / f"{label}.fix").write_text(
        f"{os.path.realpath(repo)}\t{full_target}\t{full_fix}\n",
        encoding="utf-8",
    )

    print(
        f"""
draft key: {keyfile}

★ READ IT AND FIX IT. A key the judge wrote and the judge grades against
measures agreement-with-the-generator, not review quality. The fix commit is
your external evidence; the draft is just a transcription of it, and it will
get severities wrong, invent items, or miss the point of the repair.

Every K item must cite a TARGET path:line that the fix changes. add-pass
checks that against {repo} and refuses an item that cites none: an item the
fix never touched has no clean side to prove it against.

Then register it:

  cadre add-pass {label}"""
    )
    return 0


def cmd_add_pass(cadre_env: CadreEnv, argv: Sequence[str]) -> int:
    """Register a human-reviewed draft key after structural and two-sided validation."""
    if not argv or not argv[0]:
        raise UsageError("usage: cadre add-pass <label>")
    label = argv[0]
    init_home(cadre_env)

    meta_path = cadre_env.home / "passes.d" / f"{label}.meta"
    if not meta_path.is_file():
        raise UsageError(f"no draft for '{label}', run cadre make-pass first")
    keyfile = cadre_env.home / "keys" / f"{label}.md"
    if not keyfile.is_file():
        raise UsageError(f"no key at {keyfile}")
    if "CADRE-DRAFT" in keyfile.read_text(encoding="utf-8", errors="replace"):
        raise UsageError(
            f"{keyfile} still carries the DRAFT marker, read it, correct it, delete the marker"
        )

    probs = key_problems(keyfile)
    if probs:
        import sys

        print(f"cadre: refusing to register '{label}'. The key is not gradeable:", file=sys.stderr)
        for p in probs:
            print(f"  {p}", file=sys.stderr)
        raise UsageError(
            "severity is read out of each item's heading, so an item without one scores as if it does not matter"
        )

    passes_file = cadre_env.home / "passes.conf"
    if passes_file.is_file():
        for line in passes_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith(f"{label}|"):
                raise UsageError(f"pass '{label}' is already registered")

    fixrec = cadre_env.home / "passes.d" / f"{label}.fix"
    clean = key_is_clean(keyfile)
    if not clean:
        if not fixrec.is_file() or fixrec.stat().st_size == 0:
            raise UsageError(
                f"no reference fix recorded for '{label}' at {fixrec}.\n"
                "     make-pass writes it. For a draft made before it did, write one line by hand:\n"
                f"       printf '%s\\t%s\\t%s\\n' <repo-dir> <full-target-sha> <full-fix-sha> > {fixrec}"
            )
        fix_line = fixrec.read_text(encoding="utf-8", errors="replace").splitlines()[0]
        parts = fix_line.split("\t")
        frepo = parts[0] if len(parts) > 0 else ""
        ftarget = parts[1] if len(parts) > 1 else ""
        ffix = parts[2] if len(parts) > 2 else ""
        two_probs = key_two_sided(keyfile, frepo, ftarget, ffix)
        if two_probs:
            import sys

            print(
                f"cadre: refusing to register '{label}'. Not every item is proved on both trees:",
                file=sys.stderr,
            )
            for p in two_probs:
                print(f"  {p}", file=sys.stderr)
            raise UsageError(
                f"an item must cite a line on the target ({ftarget[:9]}) that the reference fix "
                f"({ffix[:9]}) changes. Correct the citation, or drop the item: with no clean side "
                "it cannot tell a reviewer that found the defect from one that did not"
            )

    meta_text = meta_path.read_text(encoding="utf-8", errors="replace")
    with passes_file.open("a", encoding="utf-8") as fh:
        fh.write(meta_text)
        if meta_text and not meta_text.endswith("\n"):
            fh.write("\n")

    if not clean:
        items = key_items(keyfile)
        (cadre_env.home / "passes.d" / f"{label}.two-sided").write_text(
            "\n".join(items) + ("\n" if items else ""),
            encoding="utf-8",
        )
        print(
            f"two-sided: {' '.join(items)} each cite a target line the reference fix changes"
        )

    print(f"registered: {meta_text.strip()}")
    print("next: cadre run codex 2")
    return 0
