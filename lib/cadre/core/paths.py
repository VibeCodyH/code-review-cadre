"""Environment paths, containment guards, POSIX cksum slugs, and atomic writes."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import tempfile
from typing import Mapping

from .errors import UsageError

_SAFE_SLUG_RE = re.compile(rb"[^A-Za-z0-9._-]")


def _canon(path: Path | str) -> str:
    """Resolve symlinks where present and normalize non-existent suffixes (portable readlink -m)."""
    return os.path.realpath(os.path.abspath(os.fspath(path)))


def is_inside(child: Path | str, parent: Path | str) -> bool:
    """Return True iff `child` is strictly inside `parent` (equal paths return False)."""
    c = _canon(child)
    p = _canon(parent)
    if c == p:
        return False
    prefix = p if p.endswith(os.sep) else p + os.sep
    return c.startswith(prefix)


def is_same_or_inside(child: Path | str, parent: Path | str) -> bool:
    """Return True iff `child` is equal to or inside `parent`."""
    c = _canon(child)
    p = _canon(parent)
    if c == p:
        return True
    prefix = p if p.endswith(os.sep) else p + os.sep
    return c.startswith(prefix)


def resolve_cadre_root() -> Path:
    """Return the repository root containing `lib/cadre/core/paths.py`."""
    return Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class CadreEnv:
    """Resolved Cadre directories and configuration paths."""

    root: Path
    home: Path
    work: Path
    agents_d: Path
    prompt_file: Path | None
    lock_file: Path

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        root: Path | str | None = None,
    ) -> CadreEnv:
        e = os.environ if env is None else env
        resolved_root = Path(root).resolve() if root is not None else Path(
            e.get("CADRE_ROOT") or resolve_cadre_root()
        ).resolve()

        home_raw = e.get("CADRE_HOME", "")
        if not home_raw:
            xdg_state = e.get("XDG_STATE_HOME", "")
            if xdg_state:
                home_raw = os.path.join(xdg_state, "cadre")
            else:
                user_home = e.get("HOME", "")
                if not user_home:
                    raise UsageError(
                        "HOME is unset, so the default for $CADRE_HOME cannot be computed.\n"
                        "     Set CADRE_HOME explicitly, or XDG_STATE_HOME, or set HOME."
                    )
                home_raw = os.path.join(user_home, ".local", "state", "cadre")

        work_raw = e.get("CADRE_WORK", "")
        if not work_raw:
            xdg_cache = e.get("XDG_CACHE_HOME", "")
            if xdg_cache:
                work_raw = os.path.join(xdg_cache, "cadre", "checkouts")
            else:
                user_home = e.get("HOME", "")
                if not user_home:
                    raise UsageError(
                        "HOME is unset, so the default for $CADRE_WORK cannot be computed.\n"
                        "     Set CADRE_WORK explicitly, or XDG_CACHE_HOME, or set HOME."
                    )
                work_raw = os.path.join(user_home, ".cache", "cadre", "checkouts")

        if is_same_or_inside(work_raw, home_raw):
            raise UsageError(
                f"CADRE_WORK ({work_raw}) is inside CADRE_HOME ({home_raw}).\n"
                "     A reviewer's own working directory would spell out where the answer keys\n"
                "     are. Point CADRE_WORK at a separate tree."
            )

        home_path = Path(home_raw)
        work_path = Path(work_raw)
        agents_d = Path(e.get("CADRE_AGENTS_D") or (home_path / "agents.d"))
        prompt_raw = e.get("CADRE_PROMPT_FILE", "")
        prompt_file = Path(prompt_raw) if prompt_raw else None
        lock_file = Path(e.get("CADRE_LOCK_FILE") or (resolved_root / "cadre.lock.json"))

        return cls(
            root=resolved_root,
            home=home_path,
            work=work_path,
            agents_d=agents_d,
            prompt_file=prompt_file,
            lock_file=lock_file,
        )


def check_state_outside_target(
    state_dir: Path | str, target: Path | str, *, label: str = "output directory"
) -> None:
    """Refuse to place reviewer output or state inside the target repository."""
    target_dir = Path(target)
    if target_dir.is_file():
        target_dir = target_dir.parent
    if is_same_or_inside(state_dir, target_dir):
        raise UsageError(
            f"{label} ({state_dir}) is inside the reviewed target ({target_dir}).\n"
            "     Reviewers would see each other's output on disk. Place it outside the target."
        )


def cksum_crc(data: bytes) -> int:
    """Compute exact POSIX `cksum` CRC-32 value for `data`."""
    length = len(data)
    suffix = bytearray()
    while length:
        suffix.append(length & 0xFF)
        length >>= 8
    crc = 0
    for byte in data + suffix:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ (0x04C11DB7 if crc & 0x80000000 else 0)) & 0xFFFFFFFF
    return crc ^ 0xFFFFFFFF


def slug(text: str) -> str:
    """Filename-safe and injective slug using exact POSIX `cksum` CRC-32.

    Matches `slug()` in `lib/common.sh` and `seat_slug()` in `lib/export-evidence.py`.
    """
    data = text.encode("utf-8")
    safe = _SAFE_SLUG_RE.sub(b"-", data).decode("ascii")
    return f"{safe}-{cksum_crc(data)}"


def write_atomic(path: Path | str, data: str | bytes, *, mode: int | None = None) -> None:
    """Write `data` to a sibling temp file and atomically replace `path`."""
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = data.encode("utf-8") if isinstance(data, str) else data
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, dest)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
