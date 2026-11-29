"""Atomic directory admission control for live review labels (`claim_review`).

Rules:
- Live claim by running PID (same host + matching `ps lstart`) or within TTL -> exit 8.
- Finished review (`report.md` exists) without `--force` -> exit 2.
- Finished review with `--force` or dead/stale claim -> park at `<out>.stale.<epoch>.<pid>`
  under a `.taking` sidecar and recreate `<out>`.
"""

from __future__ import annotations

import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from typing import Mapping

from ..core.errors import UsageError


def _int_env(e: Mapping[str, str], name: str, default: int) -> int:
    raw = e.get(name, "")
    return int(raw) if raw and raw.isdigit() else default


def _nonempty(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def claim_pstart(pid: int) -> str:
    """Return `ps -o lstart= -p <pid>` normalized, or '' if unavailable."""
    try:
        proc = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ""
    if proc.returncode != 0:
        return ""
    return " ".join(proc.stdout.split())


def claim_dir_fresh(path: Path, *, now: int | None = None) -> bool:
    """Return True if `path` was modified within the last 60 seconds."""
    now_ts = int(time.time()) if now is None else now
    try:
        mtime = int(path.stat().st_mtime)
    except OSError:
        mtime = 0
    return (now_ts - mtime) < 60


def claim_live(
    cpid: str,
    chost: str,
    cstart: str,
    this_host: str,
    cpstart: str = "",
    *,
    ttl: int = 14400,
    now: int | None = None,
) -> bool:
    """Return True if a claim record belongs to a live run."""
    if not cpid or cpid == "0" or not cpid.isdigit():
        return False
    if not cstart or not cstart.isdigit():
        return False
    pid_int = int(cpid)
    started_int = int(cstart)
    if chost == this_host:
        try:
            os.kill(pid_int, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        except OSError:
            return False
        cur = claim_pstart(pid_int)
        if cpstart and cur:
            return cur == cpstart
    now_ts = int(time.time()) if now is None else now
    return (now_ts - started_int) < ttl


def _format_epoch_local(epoch: int) -> str:
    try:
        proc = subprocess.run(
            ["date", "-d", f"@{epoch}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except OSError:
        pass
    return f"epoch {epoch}"


def _claim_reclaim(out: Path, *, force: bool, host: str, ttl: int) -> int:
    """Inside the `.taking` sidecar: inspect `out` and either refuse or park+recreate."""
    claim = out / ".claim"
    cpid = chost = cstart = cpstart = ""
    if claim.is_file():
        lines = claim.read_bytes().decode("utf-8", errors="replace").splitlines()
        cpid = lines[0] if len(lines) > 0 else ""
        chost = lines[1] if len(lines) > 1 else ""
        cstart = lines[2] if len(lines) > 2 else ""
        cpstart = lines[3] if len(lines) > 3 else ""

    if cpid and cstart:
        if claim_live(cpid, chost, cstart, host, cpstart, ttl=ttl):
            when = _format_epoch_local(int(cstart)) if cstart.isdigit() else f"epoch {cstart}"
            print(
                f"cadre: {out} is being reviewed right now by pid {cpid} on {chost} "
                f"(since {when}). Nothing to do; this is not a failure.",
                file=sys.stderr,
            )
            return 8
        reason = f"pid {cpid} on {chost} is gone"
    elif _nonempty(out / "report.md"):
        if not force:
            print(
                f"cadre: {out} already holds a finished review. Labels are single-use: "
                "pick another --label, or --force to re-measure the same target on purpose.",
                file=sys.stderr,
            )
            return 2
        reason = "re-measured with --force"
    elif claim_dir_fresh(out):
        print(
            f"cadre: {out} was just claimed by another caller. Nothing to do; this is not a failure.",
            file=sys.stderr,
        )
        return 8
    else:
        reason = "no claim and no report, a run died before either"

    park = Path(f"{out}.stale.{int(time.time())}.{os.getpid()}")
    try:
        os.rename(out, park)
    except OSError:
        print(f"cadre: cannot park {out}", file=sys.stderr)
        return 2
    print(f"cadre: reclaimed {out.name} ({reason}); the old directory is parked at {park}")
    try:
        os.mkdir(out)
    except FileExistsError:
        print(
            f"cadre: {out} was claimed by another caller while reclaiming it. "
            "Nothing to do; this is not a failure.",
            file=sys.stderr,
        )
        return 8
    except OSError:
        print(f"cadre: cannot recreate {out}", file=sys.stderr)
        return 2
    return 0


def claim_review(
    out: Path,
    *,
    force: bool = False,
    env: Mapping[str, str] | None = None,
) -> int:
    """Acquire atomic directory claim on `out`. Returns 0 (claimed), 8 (live), or 2 (spent/error)."""
    e = os.environ if env is None else env
    host = e.get("HOSTNAME") or socket.gethostname()
    ttl = _int_env(e, "CADRE_CLAIM_TTL", 14400)

    try:
        os.mkdir(out)
    except FileExistsError:
        gate = Path(f"{out}.taking")
        acquired_gate = False
        try:
            os.mkdir(gate)
            acquired_gate = True
        except FileExistsError:
            if not claim_dir_fresh(gate):
                try:
                    os.rmdir(gate)
                except OSError:
                    pass
            try:
                os.mkdir(gate)
                acquired_gate = True
            except OSError:
                print(
                    f"cadre: {out.name} is being reclaimed by another caller right now. "
                    "Nothing to do; this is not a failure.",
                    file=sys.stderr,
                )
                return 8
        except OSError:
            print(f"cadre: cannot create claim gate {gate}", file=sys.stderr)
            return 2

        try:
            rc = _claim_reclaim(out, force=force, host=host, ttl=ttl)
        finally:
            if acquired_gate:
                try:
                    os.rmdir(gate)
                except OSError:
                    pass
        if rc != 0:
            return rc
    except OSError as exc:
        raise UsageError(f"cannot create {out}: {exc}") from exc

    claim = out / ".claim"
    claim_tmp = out / ".claim.tmp"
    pid = os.getpid()
    now = int(time.time())
    pstart = claim_pstart(pid)
    try:
        claim_tmp.write_text(f"{pid}\n{host}\n{now}\n{pstart}\n", encoding="utf-8")
        os.replace(claim_tmp, claim)
    except OSError as exc:
        claim_tmp.unlink(missing_ok=True)
        try:
            os.rmdir(out)
        except OSError:
            pass
        raise UsageError(f"cannot write {claim}: {exc}") from exc
    return 0
