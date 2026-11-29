"""Structured records: `runs.jsonl`, adapter `.meta` files, `slots.tsv`, and `manifest.txt`."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .paths import write_atomic

SLOTS_SCHEMA_V = 2

_CTRL_RE = re.compile(r"[\x00-\x1f]")
_DIGITS_RE = re.compile(r"^[0-9]+$")


def json_escape(value: str) -> str:
    """Strip ASCII control chars and escape `\\` and `\"` (matches `json_escape` in common.sh)."""
    cleaned = _CTRL_RE.sub("", value)
    return cleaned.replace("\\", "\\\\").replace('"', '\\"')


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        return _CTRL_RE.sub("", value)
    return value


def meta_field(meta_path: Path | str, name: str) -> str:
    """Return the last `name=...` value in an adapter `.meta` file, or ''."""
    p = Path(meta_path)
    if not p.is_file():
        return ""
    prefix = f"{name}="
    last = ""
    try:
        for line in p.read_bytes().decode("utf-8", errors="replace").splitlines():
            if line.startswith(prefix):
                last = line[len(prefix) :]
    except OSError:
        return ""
    return last


def meta_num(meta_path: Path | str, name: str) -> int | None:
    """Read an integer field from `.meta` (digits only, <=18 digits, leading zeros stripped)."""
    raw = meta_field(meta_path, name)
    if not raw or len(raw) > 18 or not _DIGITS_RE.match(raw):
        return None
    return int(raw, 10)


def record_event(log_path: Path | str, fields: Mapping[str, Any]) -> None:
    """Atomically append one JSONL event line via a single `O_APPEND` `os.write`."""
    cleaned = {
        _CTRL_RE.sub("", str(k)): _sanitize_value(v)
        for k, v in fields.items()
    }
    line = (json.dumps(cleaned, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    dest = Path(log_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def read_events(log_path: Path | str, *, event_type: str | None = None) -> list[dict[str, Any]]:
    """Read JSON objects from `runs.jsonl`, optionally filtered by `event`."""
    p = Path(log_path)
    if not p.is_file():
        return []
    out: list[dict[str, Any]] = []
    for raw_line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            obj = json.loads(raw_line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if event_type is not None and obj.get("event") != event_type:
            continue
        out.append(obj)
    return out


def read_slots(path: Path | str) -> list[dict[str, str]]:
    """Parse a headered `slots.tsv` file into a list of dicts keyed by column name."""
    p = Path(path)
    if not p.is_file():
        return []
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    if not lines:
        return []
    header = lines[0].split("\t")
    rows: list[dict[str, str]] = []
    for line in lines[1:]:
        if not line:
            continue
        cells = line.split("\t")
        row = {col: (cells[i] if i < len(cells) else "") for i, col in enumerate(header)}
        rows.append(row)
    return rows


def write_slots(
    path: Path | str,
    columns: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
) -> None:
    """Atomically write a headered `slots.tsv` file."""
    out_lines = ["\t".join(columns)]
    for row in rows:
        cells = [
            _CTRL_RE.sub("", "" if row.get(col) is None else str(row.get(col)))
            for col in columns
        ]
        out_lines.append("\t".join(cells))
    write_atomic(path, "\n".join(out_lines) + "\n")


def parse_manifest(path: Path | str) -> dict[str, str]:
    """Parse key: value lines from a Cadre `manifest.txt`."""
    p = Path(path)
    if not p.is_file():
        return {}
    out: dict[str, str] = {}
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key = key.strip()
        if key:
            out[key] = val.strip()
    return out
