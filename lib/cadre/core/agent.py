"""Adapter inspection, env scrubbing, capability preflight, window/dead cache, and unified dispatch."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from typing import Callable, Mapping, Sequence

from .classify import (
    classify_run,
    epoch_iso,
    provider_window_closed,
    quota_exhausted,
    rate_limited,
    window_reset_epoch,
)
from .errors import UsageError
from .paths import CadreEnv, slug, write_atomic
from .specs import spec_agent, spec_model

# Explicit adapter-facing CADRE_* env vars permitted through `scrubbed_env()`.
SCRUB_ENV_ALLOWLIST_EXACT = frozenset(
    {
        "CADRE_TIMEOUT",
        "CADRE_PROBE_TIMEOUT",
        "CADRE_PASS_BASE",
        "CADRE_AGY_RETRIES",
        "CADRE_PI_THINKING",
        "CADRE_PI_REVIEW_ARTIFACTS",
    }
)
SCRUB_ENV_ALLOWLIST_PREFIXES: tuple[str, ...] = ("CADRE_OLLAMA_",)


def scrubbed_env(base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a copy of `base_env` with every non-allowlisted `CADRE_*` variable removed."""
    src = os.environ if base_env is None else base_env
    out: dict[str, str] = {}
    for k, v in src.items():
        if k.startswith("CADRE_"):
            if k in SCRUB_ENV_ALLOWLIST_EXACT or any(
                k.startswith(pfx) for pfx in SCRUB_ENV_ALLOWLIST_PREFIXES
            ):
                out[k] = v
            continue
        out[k] = v
    return out


@dataclass(frozen=True)
class AdapterInfo:
    """Machine-readable adapter metadata returned by `bin/agentcall --inspect`."""

    spec: str
    agent: str
    exists: bool
    installed: bool
    binary: str
    promptless: bool
    nomodel: bool
    has_alive_probe: bool
    cannot: tuple[str, ...]
    files: tuple[Path, ...]


def inspect_adapters(
    cadre_env: CadreEnv,
    specs: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, AdapterInfo]:
    """Query `bin/agentcall --inspect` once and return structured `AdapterInfo` records."""
    cmd = [str(cadre_env.root / "bin" / "agentcall"), "--inspect"]
    if specs:
        cmd.extend(specs)
    call_env = dict(os.environ if env is None else env)
    call_env["CADRE_ROOT"] = str(cadre_env.root)
    call_env["CADRE_HOME"] = str(cadre_env.home)
    call_env["CADRE_AGENTS_D"] = str(cadre_env.agents_d)

    proc = subprocess.run(cmd, env=call_env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise UsageError(
            f"agentcall --inspect failed (exit {proc.returncode}): {proc.stderr.strip()}"
        )
    try:
        payload = json.loads(proc.stdout)
    except ValueError as exc:
        raise UsageError(f"agentcall --inspect returned invalid JSON: {exc}") from exc

    raw_adapters = payload.get("adapters")
    if not isinstance(raw_adapters, dict):
        raise UsageError("agentcall --inspect payload missing 'adapters' object")

    result: dict[str, AdapterInfo] = {}
    for spec_key, item in raw_adapters.items():
        result[spec_key] = AdapterInfo(
            spec=spec_key,
            agent=str(item.get("agent", spec_agent(spec_key))),
            exists=bool(item.get("exists", False)),
            installed=bool(item.get("installed", False)),
            binary=str(item.get("binary", "")),
            promptless=bool(item.get("promptless", False)),
            nomodel=bool(item.get("nomodel", False)),
            has_alive_probe=bool(item.get("has_alive_probe", False)),
            cannot=tuple(str(c) for c in item.get("cannot", ())),
            files=tuple(Path(f) for f in item.get("files", ())),
        )
    return result


def model_cannot(model: str) -> tuple[str, ...]:
    """Model-keyed incapabilities independent of which CLI fronts the model."""
    if model.startswith("cerebras/"):
        return ("role:reviewer",)
    return ()


def prompt_is_security_audit(text_or_path: str | Path | None) -> bool:
    """Return True if a prompt text or file asks for a codebase security/vulnerability audit."""
    if not text_or_path:
        return False
    text = str(text_or_path)
    p = Path(text)
    if "\n" not in text and len(text) < 4096 and p.is_file():
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    low = text.lower()
    if any(
        needle in low
        for needle in (
            "security audit",
            "security-audit",
            "audit for vulnerabilit",
            "audit this code",
            "audit this codebase",
            "audit this repo",
            "audit the codebase",
        )
    ):
        return True
    idx = low.find("vulnerabilit")
    return idx != -1 and "audit" in low[idx:]


def declaration_reason(spec: str, decl: str) -> str:
    """Human-readable explanation for a capability declaration."""
    m = spec_model(spec)
    if decl == "role:reviewer":
        if m.startswith("cerebras/"):
            return "cerebras rejects reasoning_content on the 2nd assistant turn after a tool call"
        return "declared unable to serve as a reviewer"
    if decl == "role:judge":
        return "declared unable to serve as a judge"
    if decl == "role:synth":
        return "declared unable to serve as a synthesizer"
    if decl == "prompt:security-audit":
        return "returns a refusal, not a review, on security-audit-shaped prompts"
    return f"declared unable ({decl})"


def seat_declarations(spec: str, info: AdapterInfo | None = None) -> list[str]:
    """Combine model-level and adapter-level incapability declarations for `spec`."""
    out: list[str] = list(model_cannot(spec_model(spec)))
    if info is not None:
        for tag in info.cannot:
            if tag not in out:
                out.append(tag)
    return out


def capability_block(
    spec: str,
    role: str,
    *,
    info: AdapterInfo | None = None,
    prompt: str | Path | None = None,
) -> tuple[str, str] | None:
    """Return `(declaration, reason)` if `spec` cannot serve `role` (or `prompt`), else None."""
    for decl in seat_declarations(spec, info):
        if decl == "role:reviewer" and role == "reviewer":
            return decl, declaration_reason(spec, decl)
        if decl == "role:judge" and role == "judge":
            return decl, declaration_reason(spec, decl)
        if decl == "role:synth" and role == "synth":
            return decl, declaration_reason(spec, decl)
        if decl == "prompt:security-audit" and role == "reviewer" and prompt_is_security_audit(prompt):
            return decl, declaration_reason(spec, decl)
    return None


def window_file(cadre_env: CadreEnv, spec: str) -> Path:
    return cadre_env.home / "windows" / slug(spec)


def window_record(
    cadre_env: CadreEnv, spec: str, refusal_file: Path | str, *, now: int | None = None
) -> str:
    """Record a closed usage window reset epoch for `spec` and return its UTC ISO string."""
    reset_ts = window_reset_epoch(refusal_file, now=now)
    try:
        write_atomic(window_file(cadre_env, spec), f"{reset_ts}\n")
    except OSError:
        pass
    return epoch_iso(reset_ts)


def window_closed_until(
    cadre_env: CadreEnv, spec: str, *, now: int | None = None
) -> int | None:
    """Return reset epoch if `spec`'s recorded window is still closed, else forget it and return None."""
    wf = window_file(cadre_env, spec)
    if not wf.is_file():
        return None
    now_ts = int(time.time()) if now is None else int(now)
    try:
        digits = "".join(ch for ch in wf.read_text(encoding="utf-8", errors="replace") if ch.isdigit())
    except OSError:
        digits = ""
    if digits:
        ts = int(digits, 10)
        if now_ts < ts:
            return ts
    try:
        wf.unlink(missing_ok=True)
    except OSError:
        pass
    return None


def dead_file(cadre_env: CadreEnv, spec: str) -> Path:
    return cadre_env.home / "dead" / slug(spec)


def dead_record(
    cadre_env: CadreEnv,
    spec: str,
    why: str,
    *,
    ttl: int | None = None,
    now: int | None = None,
) -> str:
    """Bench a dead model for `ttl` seconds (default 86400) and return expiry UTC ISO."""
    if ttl is None or ttl <= 0:
        env_ttl = os.environ.get("CADRE_DEAD_TTL", "86400")
        ttl = int(env_ttl) if env_ttl.isdigit() and int(env_ttl) > 0 else 86400
    now_ts = int(time.time()) if now is None else int(now)
    expiry = now_ts + ttl
    clean_why = "".join(ch for ch in why if ord(ch) >= 32)[:160]
    try:
        write_atomic(dead_file(cadre_env, spec), f"{expiry}\n{clean_why}\n")
    except OSError:
        pass
    return epoch_iso(expiry)


def dead_cached(
    cadre_env: CadreEnv, spec: str, *, now: int | None = None
) -> tuple[int, str] | None:
    """Return `(expiry_epoch, why)` if `spec` is cached dead, else forget record and return None."""
    df = dead_file(cadre_env, spec)
    if not df.is_file():
        return None
    now_ts = int(time.time()) if now is None else int(now)
    try:
        lines = df.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    if lines:
        digits = "".join(ch for ch in lines[0] if ch.isdigit())
        if digits:
            expiry = int(digits, 10)
            if now_ts < expiry:
                why = lines[1] if len(lines) > 1 else ""
                return expiry, why
    try:
        df.unlink(missing_ok=True)
    except OSError:
        pass
    return None


def seat_probe(
    cadre_env: CadreEnv,
    spec: str,
    *,
    base_env: Mapping[str, str] | None = None,
) -> str:
    """Ask `bin/agentcall --alive` whether `spec`'s model is served."""
    agent = spec_agent(spec)
    model = spec_model(spec)
    cmd = [str(cadre_env.root / "bin" / "agentcall"), "--alive", agent]
    if model:
        cmd.extend(["-M", model])
    call_env = scrubbed_env(base_env)
    call_env["CADRE_AGENTS_D"] = str(cadre_env.agents_d)
    proc = subprocess.run(
        cmd,
        env=call_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip()


def pick_judge(
    cadre_env: CadreEnv,
    explicit: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Return `explicit` (or `$CADRE_JUDGE`) if set, else the first installed default judge."""
    if explicit:
        return explicit
    e = os.environ if env is None else env
    if e.get("CADRE_JUDGE"):
        return e["CADRE_JUDGE"]
    candidates = ("claude", "codex", "grok", "opencode")
    inspected = inspect_adapters(cadre_env, candidates, env=e)
    for name in candidates:
        info = inspected.get(name)
        if info is not None and info.installed:
            return name
    return None


def retry_wait(attempt: int, *, base: int = 60, cap: int = 600) -> int:
    """Exponential backoff seconds for 1-based `attempt`, capped at `cap` (default 600s)."""
    wait = base * (1 << max(0, attempt - 1))
    return min(wait, cap)


@dataclass(frozen=True)
class DispatchResult:
    """Structured result from one `dispatch()` invocation (including retries)."""

    spec: str
    state: str  # ok | degraded | inconclusive | failed
    rc: int
    attempts: int
    secs: int
    out_path: Path
    meta_path: Path | None
    refusal: str = ""  # "" | "window" | "budget" | "rate_limit"
    window_until_iso: str = ""


def dispatch(
    cadre_env: CadreEnv,
    spec: str,
    prompt_path: Path | str | None,
    out_path: Path | str,
    *,
    cwd: Path | str | None = None,
    mode: str = "ro",
    ctx: str = "run",
    pass_base: str = "",
    max_retries: int = 3,
    retry_base: int = 60,
    base_env: Mapping[str, str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> DispatchResult:
    """Run an agent via `bin/agentcall` with scrubbed env, isolated cwd/meta, and unified refusal loop.

    Refusal precedence (matching `lib/run-review.sh` and `lib/run-pass.sh`):
    1. `provider_window_closed` -> record window, do NOT retry.
    2. `quota_exhausted` -> out of budget, do NOT retry.
    3. `rate_limited` -> exponential backoff up to `max_retries`.
    """
    agent = spec_agent(spec)
    model = spec_model(spec)
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = Path(f"{dest}.part")
    part_meta = Path(f"{part}.meta")

    owned_cwd: Path | None = None
    if cwd is None:
        owned_cwd = Path(tempfile.mkdtemp(prefix="cadre-empty-"))
        run_cwd = owned_cwd
    else:
        run_cwd = Path(cwd)

    t0 = time.monotonic()
    attempt = 0
    rc = 0
    state = "failed"
    refusal = ""
    window_iso = ""

    try:
        while True:
            attempt += 1
            part.unlink(missing_ok=True)
            part_meta.unlink(missing_ok=True)

            metad = Path(tempfile.mkdtemp(prefix="cadre-meta-"))
            meta_file = metad / "meta"
            try:
                cmd = [str(cadre_env.root / "bin" / "agentcall"), agent, "-d", str(run_cwd), "-m", mode]
                if model:
                    cmd.extend(["-M", model])

                call_env = scrubbed_env(base_env)
                call_env["CADRE_AGENTS_D"] = str(cadre_env.agents_d)
                call_env["CADRE_RUN_META"] = str(meta_file)
                if pass_base:
                    call_env["CADRE_PASS_BASE"] = pass_base

                with part.open("wb") as out_fh:
                    if prompt_path is not None:
                        with Path(prompt_path).open("rb") as in_fh:
                            proc = subprocess.run(
                                cmd,
                                env=call_env,
                                stdin=in_fh,
                                stdout=out_fh,
                                stderr=subprocess.STDOUT,
                                check=False,
                            )
                    else:
                        proc = subprocess.run(
                            cmd,
                            env=call_env,
                            stdin=subprocess.DEVNULL,
                            stdout=out_fh,
                            stderr=subprocess.STDOUT,
                            check=False,
                        )
                rc = proc.returncode
                if meta_file.is_file() and meta_file.stat().st_size > 0:
                    shutil.move(str(meta_file), str(part_meta))
            finally:
                shutil.rmtree(metad, ignore_errors=True)

            state = classify_run(part, rc, ctx=ctx)
            if state != "failed":
                break

            if provider_window_closed(part):
                refusal = "window"
                window_iso = window_record(cadre_env, spec, part)
                snippet = part.read_bytes()[:160].decode("utf-8", errors="replace").replace("\n", " ")
                banner = f"DID NOT COMPLETE, provider usage window closed, not retried: {snippet}\n"
                write_atomic(part, banner.encode("utf-8") + part.read_bytes())
                break

            if quota_exhausted(part):
                refusal = "budget"
                snippet = part.read_bytes()[:160].decode("utf-8", errors="replace").replace("\n", " ")
                banner = f"DID NOT COMPLETE, out of budget, not retried: {snippet}\n"
                write_atomic(part, banner.encode("utf-8") + part.read_bytes())
                break

            if not rate_limited(part):
                break

            if attempt >= max_retries:
                refusal = "rate_limit"
                banner = f"DID NOT COMPLETE, rate-limited after {attempt} attempt(s):\n"
                write_atomic(part, banner.encode("utf-8") + part.read_bytes())
                break

            sleep_fn(retry_wait(attempt, base=retry_base))

        os.replace(part, dest)
        final_meta: Path | None = None
        if part_meta.is_file() and part_meta.stat().st_size > 0:
            final_meta = Path(f"{dest}.meta")
            os.replace(part_meta, final_meta)

        secs = int(round(time.monotonic() - t0))
        return DispatchResult(
            spec=spec,
            state=state,
            rc=rc,
            attempts=attempt,
            secs=secs,
            out_path=dest,
            meta_path=final_meta,
            refusal=refusal,
            window_until_iso=window_iso,
        )
    finally:
        part.unlink(missing_ok=True)
        part_meta.unlink(missing_ok=True)
        if owned_cwd is not None:
            try:
                owned_cwd.rmdir()
            except OSError:
                shutil.rmtree(owned_cwd, ignore_errors=True)
