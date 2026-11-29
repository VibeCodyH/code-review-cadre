"""Answer-key parsing, structural validation, and two-sided citation verification."""

from __future__ import annotations

from pathlib import Path
import re

from ..core.git_ops import run_git
from ..core.paths import CadreEnv
from .anchors import compute_blockers, scan_anchors

_K_ITEM_RE = re.compile(r"\bK([0-9]+)\b")
_CLEAN_HEADING_RE = re.compile(r"^#+ *\*{0,2}CLEAN\b", re.IGNORECASE)
_SEV_WORD_RE = re.compile(r"blocking|should-fix|nit", re.IGNORECASE)
_HEADING_HASH_RE = re.compile(r"^#+")
_OLD_HUNK_RE = re.compile(r"^@@ -([0-9]+(?:,[0-9]+)?) \+[0-9]+(?:,[0-9]+)? @@.*")


def _read_lines(path: Path | str) -> list[str]:
    try:
        return Path(path).read_bytes().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []


def key_items(keyfile: Path | str) -> list[str]:
    """Return unique `K<n>` identifiers referenced in `keyfile`, sorted numerically."""
    nums: set[int] = set()
    for line in _read_lines(keyfile):
        for match in _K_ITEM_RE.finditer(line):
            nums.add(int(match.group(1)))
    return [f"K{n}" for n in sorted(nums)]


def key_severity(keyfile: Path | str, item: str) -> str:
    """Return lowercase severity (`blocking` | `should-fix` | `nit`) from `item`'s heading, or ''."""
    escaped = re.escape(item)
    heading_re = re.compile(
        rf"^#+ *\*{{0,2}}{escaped}\b|^\*{{0,2}}\*\*{escaped}\*\*|^- \*\*{escaped}\*\*",
        re.IGNORECASE,
    )
    for line in _read_lines(keyfile):
        if heading_re.search(line):
            sev = _SEV_WORD_RE.search(line)
            return sev.group(0).lower() if sev else ""
    return ""


def key_is_clean(keyfile: Path | str) -> bool:
    """Return True if `keyfile` explicitly declares a CLEAN (zero-defect) pass heading."""
    for line in _read_lines(keyfile):
        if _CLEAN_HEADING_RE.search(line):
            return True
    return False


def key_problems(keyfile: Path | str) -> list[str]:
    """Return structural problems preventing `keyfile` from being graded; empty list means valid."""
    p = Path(keyfile)
    if not p.is_file() or p.stat().st_size == 0:
        return ["key file is empty"]
    lines = _read_lines(p)
    items = key_items(p)
    if key_is_clean(p):
        if items:
            return [f"declares CLEAN but also lists {len(items)} key item(s)"]
        return []
    if not items:
        return ["no K1/K2… items"]

    problems: list[str] = []
    for item in items:
        escaped = re.escape(item)
        item_heading_re = re.compile(rf"^#+ *\*{{0,2}}{escaped}\b", re.IGNORECASE)
        if not any(item_heading_re.search(line) for line in lines):
            problems.append(f"{item} is referenced but has no '### {item} - SEVERITY - …' heading")
            continue
        if not key_severity(p, item):
            problems.append(f"{item}'s heading carries no BLOCKING/SHOULD-FIX/NIT severity word")
    return problems


def key_item_text(keyfile: Path | str, item: str) -> str:
    """Return `item`'s heading and body up to the next heading at its level or above."""
    escaped = re.escape(item)
    start_re = re.compile(rf"^#+ *[*]?[*]?(?:{escaped})(?:[^0-9A-Za-z_]|$)")
    lines = _read_lines(keyfile)
    out: list[str] = []
    on = False
    start_level = 0
    for line in lines:
        if line.startswith("#"):
            m = _HEADING_HASH_RE.match(line)
            lv = len(m.group(0)) if m else 0
            if on and lv <= start_level:
                break
            if not on and start_re.search(line):
                on = True
                start_level = lv
        if on:
            out.append(line)
    return "\n".join(out) + ("\n" if out else "")


def key_two_sided(
    keyfile: Path | str, repo: Path | str, target: str, fix: str
) -> list[str]:
    """Verify every K item cites a target line changed by `fix` (and not by intervening commits)."""
    if key_is_clean(keyfile):
        return []
    if run_git(repo, ["cat-file", "-e", f"{target}^{{commit}}"]).returncode != 0:
        return [f"the target {target} is not in {repo}"]
    if run_git(repo, ["cat-file", "-e", f"{fix}^{{commit}}"]).returncode != 0:
        return [f"the reference fix {fix} is not in {repo}"]

    paths_proc = run_git(
        repo, ["-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", f"{fix}^", fix]
    )
    if paths_proc.returncode != 0:
        return [f"cannot read the reference fix {fix} in {repo}"]
    paths = [p for p in paths_proc.stdout.splitlines() if p]

    tree_proc = run_git(repo, ["-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", target])
    if tree_proc.returncode != 0:
        return [f"cannot list the target tree {target} in {repo}"]
    treepaths = [p for p in tree_proc.stdout.splitlines() if p]

    problems: list[str] = []
    for item in key_items(keyfile):
        text = key_item_text(keyfile, item)
        seen = 0
        green = 0
        past_parts: list[str] = []
        outside_parts: list[str] = []

        for f in paths:
            if "\\" in f or '"' in f or "\t" in f:
                continue
            bn = f.rsplit("/", 1)[-1]
            shares, blockers = compute_blockers(f, bn, treepaths)
            patch_proc = run_git(
                repo,
                [
                    "diff",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--no-renames",
                    "--unified=3",
                    target,
                    fix,
                    "--",
                    f":(literal){f}",
                ],
            )
            if patch_proc.returncode != 0:
                continue
            old_hunks: list[str] = []
            for pline in patch_proc.stdout.splitlines():
                hm = _OLD_HUNK_RE.match(pline)
                if hm:
                    span = hm.group(1)
                    old_hunks.append(f"@@ -{span} +{span} @@")
            patch_norm = "\n".join(old_hunks)

            between_proc = run_git(
                repo,
                [
                    "diff",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--no-renames",
                    "--unified=3",
                    target,
                    f"{fix}^",
                    "--",
                    f":(literal){f}",
                ],
            )
            if between_proc.returncode != 0:
                continue

            cat_proc = run_git(repo, ["cat-file", "-p", f"{target}:{f}"], text=False)
            if cat_proc.returncode == 0:
                raw_bytes = cat_proc.stdout
                oldlen = len(raw_bytes.splitlines()) if raw_bytes else 0
            else:
                oldlen = 0

            res = scan_anchors(
                text,
                path=f,
                basename=bn,
                patch=patch_norm,
                blockers=blockers,
                unique=shares,
                oldlen=oldlen,
                newlen=0,
                exclude=between_proc.stdout,
            )
            seen += res.checked
            green += res.checked - res.drift - res.unresolved
            if res.anchors != "-":
                outside_parts.append(res.anchors)
            if res.unresolved_anchors != "-":
                past_parts.append(res.unresolved_anchors)

        if green > 0:
            continue
        if seen == 0:
            problems.append(
                f"{item} cites no path:line in a file the reference fix changes "
                f"({', '.join(paths)}), so nothing ties it to the repair"
            )
        else:
            details: list[str] = []
            if past_parts:
                details.append(f" past the end of the file at the target: {', '.join(past_parts)};")
            if outside_parts:
                details.append(
                    f" outside every line the fix changes, so the clean tree still holds that code: {', '.join(outside_parts)};"
                )
            msg = f"{item} has no citation the reference fix changes:{''.join(details)}"
            if msg.endswith(";"):
                msg = msg[:-1]
            problems.append(msg)
    return problems


def two_sided_line(cadre_env: CadreEnv, label: str, keyfile: Path | str) -> str:
    """Return the per-pass two-sided proof summary line for grade reports."""
    rec = cadre_env.home / "passes.d" / f"{label}.two-sided"
    items = key_items(keyfile)
    if not rec.is_file():
        return (
            "Two-sided key check: not recorded (registered by hand, or before add-pass checked it), "
            "so no item here is proved to discriminate"
        )
    recorded = set(rec.read_text(encoding="utf-8", errors="replace").splitlines())
    proved = [k for k in items if k in recorded]
    added = [k for k in items if k not in recorded]
    proved_str = ", ".join(proved) if proved else "no item"
    if not added:
        return (
            f"Two-sided key check: {proved_str} proved at add-pass "
            "(each cites a target line the reference fix changes)"
        )
    return (
        f"Two-sided key check: {proved_str} proved at add-pass; "
        f"★ {', '.join(added)} added to the key since, with no two-sided proof"
    )
