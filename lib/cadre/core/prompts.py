"""Review prompt rendering, test-command detection, and --prerun execution."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Mapping

from .errors import UsageError

_TEST_CMD_SNIPPET = (
    "You may run targeted tests, e.g.\n"
    "  {cmd}\n"
    "If you assert that something fails or reproduces, actually run it. If you did\n"
    "not run it, say \"by inspection\" instead. Never claim to have executed\n"
    "something you did not.\n"
)

_NO_TEST_CMD_SNIPPET = (
    "Never claim to have executed something you did not. If a finding is\n"
    "reasoning rather than a reproduction, say \"by inspection\".\n"
)


def detect_test_cmd(
    checkout_dir: Path | str,
    *,
    override: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Detect a representative targeted test command for `checkout_dir`."""
    if override is not None:
        return override
    e = os.environ if env is None else env
    env_override = e.get("CADRE_TEST_CMD", "")
    if env_override:
        return env_override
    d = Path(checkout_dir)
    if (d / "go.mod").is_file():
        return "go test ./<pkg>"
    if (d / "Cargo.toml").is_file():
        return "cargo test <name>"
    if (d / "pyproject.toml").is_file() or (d / "setup.py").is_file():
        return "pytest <path-to-test-file>"
    pkg = d / "package.json"
    if pkg.is_file():
        try:
            text = pkg.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if '"vitest"' in text:
            return "npx vitest run <path-to-test-file>"
        if '"jest"' in text:
            return "npx jest <path-to-test-file>"
        return "npm test"
    return ""


def render_review_prompt(
    template_path: Path | str,
    base: str,
    checkout_dir: Path | str,
    *,
    stack: str | None = None,
    test_cmd: str | None = None,
    prerun_file: Path | str | None = None,
    since: str = "",
) -> str:
    """Render a review prompt template using exact literal substitution.

    Matches `render_review_prompt()` in `lib/common.sh` byte-for-byte, including
    preserving `&`, `\\`, and `$` characters in `stack`, `test_cmd`, and `prerun_file`.
    """
    stack_val = os.environ.get("CADRE_STACK", "") if stack is None else stack
    stack_block = f"{stack_val}\n\n" if stack_val else ""

    since_block = ""
    if since:
        since_block = (
            f"Re-review: this change was last reviewed at {since}.\n"
            "Start with what changed since then, because a fix for an earlier finding is\n"
            "where a new defect most often lands:\n\n"
            f"  git diff {since}..HEAD\n\n"
            f"Then review the rest of {base}...HEAD as well. A defect anywhere in the change\n"
            "counts at full severity, including one an earlier review missed or one the\n"
            "author never fixed.\n\n"
        )

    detected = detect_test_cmd(checkout_dir, override=test_cmd)
    test_block = _TEST_CMD_SNIPPET.format(cmd=detected) if detected else _NO_TEST_CMD_SNIPPET

    prerun_lines: list[str] | None = None
    if prerun_file is not None and str(prerun_file):
        p = Path(prerun_file)
        if p.is_file():
            prerun_lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        else:
            prerun_lines = []

    tpl_lines = Path(template_path).read_text(encoding="utf-8", errors="replace").splitlines()
    out_lines: list[str] = []
    for line in tpl_lines:
        if line == "{{TEST_RESULT}}":
            if prerun_lines is not None:
                out_lines.extend(prerun_lines)
            continue
        rendered = (
            line.replace("{{BASE}}", base)
            .replace("{{SINCE_LINE}}", since_block)
            .replace("{{STACK_LINE}}", stack_block)
            .replace("{{TEST_PARAGRAPH}}", test_block)
        )
        out_lines.append(rendered)
    return "\n".join(out_lines) + "\n"


def run_prerun(
    template_dir: Path | str,
    work_dir: Path | str,
    cmd: str,
    out_path: Path | str,
    *,
    scrubbed_env_map: Mapping[str, str],
    timeout: int = 600,
) -> int:
    """Run `--prerun` against a throwaway copy of `template_dir` and write the transcript.

    Returns the command's exit code (124 on timeout). Raises `UsageError` if the
    command cannot be executed (exit 126/127) or the checkout cannot be copied.
    """
    copy_dir = Path(work_dir) / "prerun"
    try:
        shutil.copytree(template_dir, copy_dir, symlinks=True)
    except OSError as exc:
        raise UsageError(f"could not copy the checkout for --prerun: {exc}") from exc

    raw_fd, raw_name = tempfile.mkstemp(prefix="cadre-prerun-")
    os.close(raw_fd)
    raw_path = Path(raw_name)
    try:
        try:
            with raw_path.open("wb") as sink:
                proc = subprocess.run(
                    ["bash", "-c", cmd],
                    cwd=str(copy_dir),
                    env=dict(scrubbed_env_map),
                    stdout=sink,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                    check=False,
                )
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            rc = 124
        finally:
            shutil.rmtree(copy_dir, ignore_errors=True)

        raw_bytes = raw_path.read_bytes() if raw_path.is_file() else b""
        if rc in (126, 127):
            preview = "\n".join(
                f"     {line}"
                for line in raw_bytes.decode("utf-8", errors="replace").splitlines()[:5]
            )
            msg = f"--prerun command could not be executed (exit {rc}): {cmd}"
            if preview:
                msg = f"{msg}\n{preview}"
            raise UsageError(msg)

        tail_bytes = raw_bytes[-4000:]
        tail_lines = tail_bytes.decode("utf-8", errors="replace").splitlines()[-40:]
        status_line = f"  TIMED OUT after {timeout}s" if rc == 124 else f"  exit {rc}"

        transcript = (
            "The test command below was run ONCE on this exact checkout before you\n"
            "started. Every reviewer on this panel was given this same transcript.\n\n"
            f"  $ {cmd}\n"
            f"{status_line}\n\n"
            "Last lines of its output:\n"
            "```\n"
            + ("\n".join(tail_lines) + "\n" if tail_lines else "")
            + "```\n\n"
            "Treat that as measured fact. Do not re-run the whole suite to confirm\n"
            "it; targeted tests are still worth running. If a finding of yours\n"
            "contradicts this transcript, say so and say which one is wrong.\n\n"
        )
        Path(out_path).write_text(transcript, encoding="utf-8")
        return rc
    finally:
        try:
            raw_path.unlink(missing_ok=True)
        except OSError:
            pass
