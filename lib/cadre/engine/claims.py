"""Verbatim claims projection and merged findings projection (`findings.json`).

Two layers, separated by construction:
- `claims[]`: verbatim severity lines extracted deterministically from each
  reviewer's file on disk. NO model touches it, and NO downstream fields
  (`status`, `ledger_id`, `verdict`) are ever written onto it.
- `findings[]`: lossy projection of `synthesis.md` carrying `[num/den]`
  agreement tags and `status` / `ledger_id` slots (initialized to None).
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
from typing import Any, Sequence

from ..core.classify import extract_severity_lines
from ..core.paths import slug
from ..core.records import parse_manifest

_AGREEMENT_RE = re.compile(r"\[([0-9]+)/([0-9]+)\]")


def _nonempty(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def engine_claims(out_dir: Path | str, specs: Sequence[str]) -> list[dict[str, Any]]:
    """Extract verbatim `claims[]` directly from reviewer files on disk."""
    out = Path(out_dir)
    rows: list[dict[str, Any]] = []
    for sp in specs:
        sl = slug(sp)
        full_file = out / f"{sl}.md"
        partial_file = out / f"{sl}.md.partial"
        if _nonempty(full_file):
            fname = f"{sl}.md"
            state = "ok"
            target = full_file
        elif _nonempty(partial_file):
            fname = f"{sl}.md.partial"
            state = "degraded"
            target = partial_file
        else:
            continue

        for lineno, sev, text in extract_severity_lines(target):
            rows.append(
                {
                    "reviewer": sp,
                    "reviewer_state": state,
                    "severity_stated": sev if sev else None,
                    "source": {"file": fname, "line": lineno},
                    "source_text": text,
                    "location": None,
                }
            )
    return rows


def engine_findings(out_dir: Path | str) -> list[dict[str, Any]]:
    """Extract merged `findings[]` from `synthesis.md`."""
    out = Path(out_dir)
    synth_file = out / "synthesis.md"
    if not _nonempty(synth_file):
        return []

    rows: list[dict[str, Any]] = []
    for lineno, sev, text in extract_severity_lines(synth_file):
        match = _AGREEMENT_RE.search(text)
        agreement: dict[str, int] | None = None
        if match is not None:
            agreement = {
                "numerator": int(match.group(1), 10),
                "denominator": int(match.group(2), 10),
            }
        rows.append(
            {
                "severity": sev if sev else None,
                "agreement": agreement,
                "source": {"file": "synthesis.md", "line": lineno},
                "source_text": text,
                "status": None,
                "ledger_id": None,
            }
        )
    return rows


def engine_panel(
    out_dir: Path | str,
    skipped_rows: Sequence[tuple[str, str, str]],
    specs: Sequence[str],
) -> list[dict[str, Any]]:
    """Build `panel[]` entries covering dispatched (`ok|degraded|absent`) and `skipped` seats."""
    out = Path(out_dir)
    rows: list[dict[str, Any]] = []
    for sp in specs:
        sl = slug(sp)
        if _nonempty(out / f"{sl}.md"):
            state = "ok"
        elif _nonempty(out / f"{sl}.md.partial"):
            state = "degraded"
        else:
            state = "absent"
        rows.append(
            {
                "reviewer": sp,
                "state": state,
                "skipped_gate": None,
                "skipped_reason": None,
            }
        )

    for sp, gate, reason in skipped_rows:
        if not sp:
            continue
        rows.append(
            {
                "reviewer": sp,
                "state": "skipped",
                "skipped_gate": gate,
                "skipped_reason": reason,
            }
        )
    return rows


def engine_write_findings(
    out_dir: Path | str,
    synth: str,
    skipped_rows: Sequence[tuple[str, str, str]],
    specs: Sequence[str],
) -> Path | None:
    """Project `claims[]`, `findings[]`, and `panel[]` into `<out_dir>/findings.json`."""
    out = Path(out_dir)
    if not out.is_dir():
        return None

    mf = out / "manifest.txt"
    base = ""
    rev = ""
    if _nonempty(mf):
        parsed_mf = parse_manifest(mf)
        base = parsed_mf.get("base-tree", "")
        rev = parsed_mf.get("reviewed-tree", "")
    if base == "unknown":
        base = ""
    if rev == "unknown":
        rev = ""
    if not base or not rev:
        print(
            f"cadre: ⚠ no tree ids in {mf}; findings.json is not content-addressed.",
            file=sys.stderr,
        )

    if _nonempty(out / "synthesis.md"):
        sstatus = "ok"
    elif _nonempty(out / "synthesis.md.failed"):
        sstatus = "failed"
    elif not synth or synth == "none":
        sstatus = "not_run"
    else:
        sstatus = "skipped"

    rebuttal_obj: Any = None
    rebut_path = out / "rebuttal.json"
    if _nonempty(rebut_path):
        try:
            rebuttal_obj = json.loads(rebut_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            print(
                f"cadre: ⚠ {rebut_path} does not parse; findings.json carries no rebuttal.",
                file=sys.stderr,
            )
            rebuttal_obj = None

    try:
        claims = engine_claims(out, specs)
        findings = engine_findings(out)
        panel = engine_panel(out, skipped_rows, specs)
    except OSError:
        print(
            f"cadre: ⚠ the findings projection failed; no findings.json written for {out}.",
            file=sys.stderr,
        )
        print(
            "     The reviews themselves are intact. Do not read a missing file as a clean panel.",
            file=sys.stderr,
        )
        return None

    doc: dict[str, Any] = {
        "schema": "cadre/findings@1",
        "target": {
            "base_tree": base if base else None,
            "reviewed_tree": rev if rev else None,
        },
        "panel": panel,
        "synthesis": {
            "status": sstatus,
            "agent": None if (not synth or synth == "none") else synth,
        },
        "verify": {"ran": False},
        "claims": claims,
        "findings": findings,
    }
    if rebuttal_obj is not None:
        doc["rebuttal"] = rebuttal_obj

    dest = out / "findings.json"
    try:
        dest.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError:
        print(f"cadre: ⚠ could not write {dest}", file=sys.stderr)
        return None

    print(f"saved: {dest}")
    return dest
