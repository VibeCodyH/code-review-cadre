"""String-aware JSON object extraction from prose/fenced model replies."""

from __future__ import annotations

import json
import re
from typing import Any

_FENCE_LINE_RE = re.compile(r"^[ \t]*```.*$", re.MULTILINE)


def _iter_balanced_objects(text: str) -> list[str]:
    """Scan `text` for balanced `{...}` substrings, respecting JSON strings and escapes."""
    found: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] != "{":
            i += 1
            continue
        depth = 0
        in_str = False
        esc = False
        j = i
        while j < n:
            ch = text[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        found.append(text[i : j + 1])
                        i = j
                        break
            j += 1
        i += 1
    return found


def extract_json_slice(text: str) -> str | None:
    """Relaxed fence-strip + first `{` to last `}` slice (matches `extract_json_slice` in common.sh)."""
    stripped = _FENCE_LINE_RE.sub("", text)
    start = stripped.find("{")
    if start < 0:
        return None
    end = stripped.rfind("}")
    if end <= start:
        return None
    return stripped[start : end + 1]


def extract_json(text: str) -> dict[str, Any] | None:
    """Extract the first valid JSON object (`dict`) from a model reply.

    Tries:
    1. Direct parse of stripped text (fast path).
    2. String-aware balanced `{...}` scan over fence-stripped text (handles braces
       inside JSON strings AND prose containing braces before/after the object).
    3. Relaxed `extract_json_slice` fallback (first `{` to last `}`).
    """
    cleaned = _FENCE_LINE_RE.sub("", text).strip()
    if not cleaned:
        return None

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except (ValueError, TypeError):
        pass

    for candidate in _iter_balanced_objects(cleaned):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, TypeError):
            continue

    sliced = extract_json_slice(text)
    if sliced:
        try:
            parsed = json.loads(sliced)
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, TypeError):
            pass
    return None
