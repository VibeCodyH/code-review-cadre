"""Literal-path citation anchor scanner (exact Python port of `lib/anchor-scan.awk`)."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Sequence

_HUNK_RE = re.compile(r"^@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@")
_COLON_RANGE_RE = re.compile(r"^:[0-9]+(?:-[0-9]+)?")
_HASH_RANGE_RE = re.compile(r"^#L[0-9]+(?:-L?[0-9]+)?")
_ALLOWED_ENDING = frozenset("`\"'.,;!?)]}")


@dataclass(frozen=True)
class AnchorScanResult:
    checked: int
    drift: int
    unresolved: int
    anchors: str  # comma-separated list or "-"
    unresolved_anchors: str  # comma-separated list or "-"


def _parse_hunks(patch_text: str, *, both_sides: bool) -> list[tuple[int, int]]:
    hunks: list[tuple[int, int]] = []
    for line in patch_text.splitlines():
        m = _HUNK_RE.match(line)
        if not m:
            continue
        old_start = int(m.group(1))
        old_len = 1 if m.group(2) is None else int(m.group(2))
        if old_len > 0:
            hunks.append((old_start, old_start + old_len - 1))
        if both_sides:
            new_start = int(m.group(3))
            new_len = 1 if m.group(4) is None else int(m.group(4))
            if new_len > 0:
                hunks.append((new_start, new_start + new_len - 1))
    return hunks


def scan_anchors(
    text: str,
    *,
    path: str,
    basename: str,
    patch: str,
    blockers: Sequence[str],
    unique: int,
    oldlen: int,
    newlen: int,
    exclude: str = "",
) -> AnchorScanResult:
    """Scan `text` for literal citations of `path` (or `basename` when `unique == 1`).

    Matches `lib/anchor-scan.awk` line-for-line in delimiter, blocker, range,
    exclusion, and out-of-bounds semantics.
    """
    hunks = _parse_hunks(patch, both_sides=True)
    xhunks = _parse_hunks(exclude, both_sides=False) if exclude else []

    checked = 0
    drift = 0
    unresolved = 0
    drift_list: list[str] = []
    unresolved_list: list[str] = []

    def _scan_line(line: str, name: str) -> None:
        nonlocal checked, drift, unresolved
        if not name:
            return
        offset = 0
        nlen = len(name)
        while True:
            pos = line.find(name, offset)
            if pos < 0:
                break
            before = "" if pos == 0 else line[pos - 1]
            offset = pos + nlen
            if before and not (before.isspace() or before in "`\"'"):
                continue
            if before in "`\"'" and pos >= 2 and not line[pos - 2].isspace():
                continue

            blocked = False
            for blk in blockers:
                blen = len(blk)
                start = offset - blen
                if blen > nlen and start >= 0 and line[start:offset] == blk:
                    blocked = True
                    break
            if blocked:
                continue

            tail = line[offset:]
            m = _COLON_RANGE_RE.match(tail) or _HASH_RANGE_RE.match(tail)
            if m is None:
                continue
            anchor = m.group(0)
            ending = tail[m.end() :]

            for ch in ending:
                if ch.isspace():
                    break
                if ch not in _ALLOWED_ENDING:
                    blocked = True
                    break
            if blocked:
                continue

            nums = anchor.replace(":", "").replace("#", "").replace("L", "")
            parts = nums.split("-")
            first = int(parts[0])
            last = first if len(parts) == 1 else int(parts[1])
            if first < 1 or last < first or not hunks:
                continue

            if first > oldlen and first > newlen:
                checked += 1
                unresolved += 1
                unresolved_list.append(f"{path}{anchor}")
                continue

            overlap = any(first <= hend and last >= hstart for hstart, hend in hunks)
            if overlap and xhunks:
                if any(first <= xend and last >= xstart for xstart, xend in xhunks):
                    overlap = False
            checked += 1
            if not overlap:
                drift += 1
                drift_list.append(f"{path}{anchor}")

    for line in text.splitlines():
        if path != basename or unique == 1:
            _scan_line(line, path)
        if unique == 1 and path != basename:
            _scan_line(line, basename)

    return AnchorScanResult(
        checked=checked,
        drift=drift,
        unresolved=unresolved,
        anchors=", ".join(drift_list) if drift_list else "-",
        unresolved_anchors=", ".join(unresolved_list) if unresolved_list else "-",
    )


def compute_blockers(path: str, basename: str, treepaths: Sequence[str]) -> tuple[int, list[str]]:
    """Compute `(basename_share_count, blockers)` matching `lib/grade.sh`."""
    shares = 0
    blockers: list[str] = []
    for tp in treepaths:
        p_base = tp.rsplit("/", 1)[-1]
        if p_base == basename:
            shares += 1
        if (len(tp) > len(path) and tp.endswith(path)) or (
            len(tp) > len(basename) and tp.endswith(basename)
        ):
            blockers.append(tp)
        if len(p_base) > len(basename) and p_base.endswith(basename):
            blockers.append(p_base)
    return shares, blockers
