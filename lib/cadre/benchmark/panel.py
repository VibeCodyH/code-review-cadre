"""Cross-candidate comparison matrix and roster proposal (`cadre panel [--save] [--force]`)."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Sequence

from ..core.errors import UsageError
from ..core.paths import CadreEnv
from .grade import ROUND_FLOOR, ReportMetrics, grade_report_metrics
from .passes import init_home

_TITLE_RE = re.compile(r"^# Gauntlet: `(.+)`$")
_FILECOV_RE = re.compile(
    r"^- run [0-9]+ coverage: ([0-9]+)/([0-9]+) changed files mentioned"
)
_ITEM_KV_RE = re.compile(r"(?:^|[^A-Za-z0-9_])(K[0-9]+)=(HIT|DEFER|MISS|UNRESOLVED)")


def _sort_k_items(items: set[str]) -> list[str]:
    return sorted(items, key=lambda k: int(k[1:]))


def cmd_panel(cadre_env: CadreEnv, argv: Sequence[str]) -> int:
    """Compare every graded candidate report in `$CADRE_HOME/report-*.md`."""
    init_home(cadre_env)
    save = False
    force = False
    for arg in argv:
        if arg == "--save":
            save = True
        elif arg == "--force":
            force = True
        else:
            raise UsageError(f"panel: unknown option '{arg}'")

    reports = sorted(p for p in cadre_env.home.glob("report-*.md") if p.is_file())
    if not reports:
        raise UsageError("no graded candidates yet. Run: cadre run <agent>")

    rows: list[str] = []
    seen_rows: set[str] = set()
    rowspec: dict[str, str] = {}
    passes_order: list[str] = []
    seen_passes: set[str] = set()
    pass_items: dict[str, set[str]] = {}
    invalid: list[str] = []

    grade: dict[tuple[str, str, str], str] = {}
    firstv: dict[tuple[str, str, str], str] = {}
    flip: set[tuple[str, str, str]] = set()
    filecov_sum: dict[tuple[str, str], int] = {}
    filecov_runs: dict[tuple[str, str], int] = {}

    metrics_by_row: dict[str, ReportMetrics] = {}
    metric_note: dict[str, str] = {}

    for rep in reports:
        text = rep.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        if not lines:
            continue
        m_title = _TITLE_RE.match(lines[0])
        if not m_title:
            continue
        spec = m_title.group(1)
        if any(line.startswith("## Verdict: INVALID") for line in lines):
            invalid.append(spec)
            continue

        base = rep.stem
        judge = base.rsplit("-by-", 1)[1] if "-by-" in base else ""
        rowid = f"{spec}  (judge: {judge})" if judge else spec

        if rowid in seen_rows:
            metrics_by_row[rowid] = ReportMetrics()
            metric_note[rowid] = " (multiple report files)"
        else:
            rows.append(rowid)
            seen_rows.add(rowid)
            rowspec[rowid] = spec
            met = grade_report_metrics(rep)
            metrics_by_row[rowid] = met
            metric_note[rowid] = " (partial denominator)" if met.partial else ""

        cur_pass = "(unlabelled)"
        for line in lines:
            if line.startswith("## "):
                heading = line[3:]
                cur_pass = "" if heading.startswith("Verdict:") else heading
                continue
            if not cur_pass:
                continue

            m_cov = _FILECOV_RE.match(line)
            if m_cov:
                covered = int(m_cov.group(1))
                measured = int(m_cov.group(2))
                if measured > 0 and covered <= measured:
                    key_cp = (rowid, cur_pass)
                    filecov_sum[key_cp] = filecov_sum.get(key_cp, 0) + (100 * covered) // measured
                    filecov_runs[key_cp] = filecov_runs.get(key_cp, 0) + 1

            for km in _ITEM_KV_RE.finditer(line):
                k, v = km.group(1), km.group(2)
                if cur_pass not in seen_passes:
                    passes_order.append(cur_pass)
                    seen_passes.add(cur_pass)
                pass_items.setdefault(cur_pass, set()).add(k)
                cell_key = (rowid, cur_pass, k)
                if cell_key not in firstv:
                    firstv[cell_key] = v
                elif firstv[cell_key] != v:
                    flip.add(cell_key)

                cur_g = grade.get(cell_key, "")
                if cur_g == "DEFER":
                    pass
                elif cur_g == "HIT":
                    if v == "DEFER":
                        grade[cell_key] = "DEFER"
                elif cur_g == "UNRESOLVED":
                    if v in ("DEFER", "HIT"):
                        grade[cell_key] = v
                else:
                    grade[cell_key] = v

    if invalid:
        print(f"EXCLUDED as suspected key leaks, so they score nothing here: {' '.join(invalid)}")
        print("  Those reports are INVALID. Fix the leak and re-run before comparing them.")
        print()

    if not rows:
        raise UsageError(
            f"no scorable reports in {cadre_env.home}.\n"
            "     Reports exist, but every one of them is INVALID or unreadable."
        )

    def render_matrix(pfx: str) -> list[str]:
        out: list[str] = []
        for p in passes_order:
            items_sorted = _sort_k_items(pass_items.get(p, set()))
            out.append(f"{pfx}pass {p}")
            hdr = f"{pfx}{'CANDIDATE':<44s}" + "".join(f"{ki:<8s}" for ki in items_sorted) + "FILES % (runs)"
            out.append(hdr)
            for s in rows:
                cells: list[str] = []
                for ki in items_sorted:
                    raw_c = grade.get((s, p, ki), ".")
                    tok = ("UNRES" if raw_c == "UNRESOLVED" else raw_c) + (
                        "*" if (s, p, ki) in flip else ""
                    )
                    cells.append(f"{tok:<8s}")
                fc_runs = filecov_runs.get((s, p), 0)
                cov_str = f"{filecov_sum[(s, p)] // fc_runs}% ({fc_runs})" if fc_runs > 0 else "-"
                out.append(f"{pfx}{s:<44s}{''.join(cells)}{cov_str}")
            out.append(pfx)
        return out

    def render_metrics(pfx: str) -> list[str]:
        out: list[str] = []
        floor_str = "-"
        floor_val = -1.0
        floor_row = ""
        unmeasured: list[str] = []
        unavail_spread: list[str] = []

        for s in rows:
            m = metrics_by_row[s]
            if m.spread == "-":
                if m.spread_unavail:
                    unavail_spread.append(s)
                else:
                    unmeasured.append(s)
                continue
            sp_val = float(m.spread)
            if floor_str == "-" or sp_val > floor_val:
                floor_str = m.spread
                floor_val = sp_val
                floor_row = s

        if floor_str == "-":
            if unavail_spread:
                out.append(
                    f"{pfx}Noise floor: NOT MEASURED. Spread was unavailable (splits or mismatched sweeps:"
                )
                out.append(
                    f"{pfx}{', '.join(unavail_spread)}), so no rate difference between rows below is distinguishable"
                )
                out.append(f"{pfx}from run-to-run noise.")
            else:
                out.append(
                    f"{pfx}Noise floor: NOT MEASURED. No report ran a pass more than once, so no rate"
                )
                out.append(
                    f"{pfx}difference between rows below is distinguishable from run-to-run noise."
                )
        else:
            out.append(
                f"{pfx}Noise floor: {floor_str}pp, the largest run-to-run spread one row showed against"
            )
            out.append(f"{pfx}itself ({floor_row}). Read every rate difference below against it.")
            if unmeasured:
                out.append(
                    f"{pfx}Spread not measured (one run per pass): {', '.join(unmeasured)}"
                )
            if unavail_spread:
                out.append(
                    f"{pfx}Spread unavailable (splits or mismatched sweeps): {', '.join(unavail_spread)}"
                )

        caps: list[str] = []
        mixed: list[str] = []
        for s in rows:
            c = metrics_by_row[s].cap
            if c == "-":
                continue
            if c == "mixed":
                mixed.append(s)
            elif c not in caps:
                caps.append(c)

        capdiff = len(caps) > 1
        capmix = capdiff or bool(mixed)
        if capdiff:
            out.append(f"{pfx}Output caps differ across rows:")
            for s in rows:
                c = metrics_by_row[s].cap
                if c not in ("-", "mixed"):
                    out.append(f"{pfx}  {s}: {c} tokens")
            out.append(
                f"{pfx}These rates are not cap-matched and are not compared. Re-run the larger-cap"
            )
            out.append(
                f"{pfx}seat at the smaller cap; cadre does not replay a truncation to match them."
            )
        if mixed:
            out.append(
                f"{pfx}Ran under more than one cap within one report, so not one measurement: {', '.join(mixed)}"
            )
            out.append(f"{pfx}That row alone refuses the comparison; re-run it under one cap.")

        out.append(pfx)
        out.append(f"{pfx}Graded-only cost and hit rates (observational)")
        out.append(
            f"{pfx}Report inputs, run counts and judges may differ. These ranges do not rank seats."
        )
        out.append(
            f"{pfx}Cost is est. tokens per credited blocking hit, using scored keyed runs only."
        )
        out.append(f"{pfx}Delivery failures and CLEAN probes contribute no spend; - is unavailable.")
        out.append(
            f"{pfx}ROUNDS is the fewest scored runs any pass had; under {ROUND_FLOOR} a rate is one round's draw."
        )
        out.append(pfx)
        out.append(
            f"{pfx}{'CANDIDATE':<44s}  {'EST.TOKENS/HIT':<15s}  {'ROUNDS':<6s}  BLOCKING HIT RATE"
        )
        for s in rows:
            m = metrics_by_row[s]
            out.append(
                f"{pfx}{s:<44s}  {m.cost:<15s}  {m.rounds:<6s}  {m.rate}{metric_note[s]}"
            )
        out.append(pfx)

        nh = 0
        minhit = maxhit = 0.0
        nc = 0
        mincost = maxcost = 0
        for s in rows:
            m = metrics_by_row[s]
            if m.low != "-" and m.high != "-" and m.total != "-" and int(m.total) > 0:
                lo_r = int(m.low) / int(m.total)
                hi_r = int(m.high) / int(m.total)
                if nh == 0:
                    minhit, maxhit = lo_r, hi_r
                else:
                    minhit = min(minhit, lo_r)
                    maxhit = max(maxhit, hi_r)
                nh += 1
            if m.cost != "-":
                c_val = int(m.cost)
                if nc == 0:
                    mincost = maxcost = c_val
                else:
                    mincost = min(mincost, c_val)
                    maxcost = max(maxcost, c_val)
                nc += 1

        if capmix:
            out.append(f"{pfx}Observed blocking hit-rate bounds: - (rows are not cap-matched).")
        elif nh > 0:
            out.append(
                f"{pfx}Observed blocking hit-rate bounds: {100.0 * minhit:.1f}% to {100.0 * maxhit:.1f}% ({nh} report rows)."
            )
        else:
            out.append(f"{pfx}Observed blocking hit-rate bounds: - (no eligible report rows).")

        if nc > 0:
            out.append(
                f"{pfx}Observed est. tokens per credited blocking hit: {mincost} to {maxcost} ({nc} report rows)."
            )
        else:
            out.append(
                f"{pfx}Observed est. tokens per credited blocking hit: - (no eligible report rows)."
            )
        out.append(
            f"{pfx}Unresolved hit rates contribute their lower/upper bounds; cost uses credited hits."
        )

        if floor_str != "-" and not capmix:
            exact_rates: list[tuple[str, float]] = []
            under_floor: list[str] = []
            unresolved_rows: list[str] = []
            for s in rows:
                m = metrics_by_row[s]
                if m.low != "-" and m.high != "-" and m.total != "-" and int(m.total) > 0:
                    if m.rounds == "-" or int(m.rounds) < ROUND_FLOOR:
                        under_floor.append(s)
                    elif m.low != m.high:
                        unresolved_rows.append(s)
                    else:
                        exact_rates.append((s, 100.0 * int(m.low) / int(m.total)))
            if exact_rates:
                top = max(r for _, r in exact_rates)
                within = [name for name, r in exact_rates if top - r < floor_val]
                out.append(
                    f"{pfx}Within the noise floor of the top rate ({top:.1f}%): {', '.join(within)}"
                )
            if under_floor:
                out.append(
                    f"{pfx}Not placed, under {ROUND_FLOOR} rounds per pass (or none recorded) behind their rate: {', '.join(under_floor)}"
                )
            if unresolved_rows:
                out.append(
                    f"{pfx}Not placed, their rate is an UNRESOLVED range rather than a rate: {', '.join(unresolved_rows)}"
                )
            if not exact_rates and unresolved_rows and not under_floor:
                out.append(
                    f"{pfx}Every row carries a split, so nothing here is ranked. Tighten the key and re-grade."
                )
            elif not exact_rates and under_floor:
                out.append(
                    f"{pfx}Nothing here is ranked: no row has an exact rate over {ROUND_FLOOR} or more rounds per pass. Grade at least {ROUND_FLOOR} runs per pass."
                )

        out.append(pfx)
        return out

    for line in render_metrics(""):
        print(line)
    for line in render_matrix(""):
        print(line)
    print("FILES: mean changed-file mention coverage across measured runs; - is unavailable.")
    print("Shared basenames are excluded. Mentions do not prove a file was reviewed.")
    print()

    gaps: list[str] = []
    for p in passes_order:
        for ki in _sort_k_items(pass_items.get(p, set())):
            if not any(grade.get((s, p, ki)) == "HIT" for s in rows):
                gaps.append(f"{p}/{ki}")

    deferrers: list[str] = []
    for s in rows:
        has_defer = False
        for p in passes_order:
            for ki in _sort_k_items(pass_items.get(p, set())):
                if grade.get((s, p, ki)) == "DEFER":
                    has_defer = True
                    break
            if has_defer:
                break
        if has_defer:
            deferrers.append(s)

    if deferrers:
        print(f"DO NOT SLOT: {' '.join(deferrers)}")
        print("  Deferred on an item, found the defect and argued it was fine. That is")
        print("  worse than missing it. See docs/METHOD.md section 3.")
        print()

    shaky: list[str] = []
    for p in passes_order:
        for ki in _sort_k_items(pass_items.get(p, set())):
            any_hit = False
            firm_hit = False
            for s in rows:
                if grade.get((s, p, ki)) != "HIT":
                    continue
                any_hit = True
                if (s, p, ki) not in flip:
                    firm_hit = True
            if any_hit and not firm_hit:
                shaky.append(f"{p}/{ki}")

    if shaky:
        print(f"★ Caught only by a reviewer whose OWN runs disagreed: {' '.join(shaky)}")
        print("  Those cells are marked *. The candidate found it in one run and missed")
        print("  it in another, on the same checkout and the same prompt, so this is")
        print("  coverage on a coin flip. Run more runs before you staff around it:")
        print("  a cell that flips is what variance looks like, and at two runs it is")
        print("  indistinguishable from a lineage that genuinely covers what the rest")
        print("  of the panel misses.")
        print()

    if gaps:
        print(f"★ NOTHING in this lineup catches: {' '.join(gaps)}")
        print("  This is the most useful line here. Adding a higher-scoring candidate")
        print("  that agrees with the others changes nothing. Add a model family you")
        print("  do not already have and see whether it covers these.")
    else:
        print("Every key item is caught by at least one candidate.")
    print()
    print("Pick the smallest set of rows that covers every column. Prefer a")
    print("candidate that covers a column no one else does, even at a lower total.")
    print("Weigh FILES alongside item hits; a high hit rate can still leave files unmentioned.")
    print("cadre does not choose for you.")

    if not save:
        return 0

    roster_path = cadre_env.home / "roster"
    if roster_path.is_file() and roster_path.stat().st_size > 0 and not force:
        raise UsageError(
            f"a roster already exists at {roster_path}.\n"
            "     Re-running panel would overwrite the lineup you staffed.\n"
            "     Use 'cadre panel --save --force' if that is what you want."
        )

    out_lines = [
        "# Staffed panel for 'cadre review'. Uncomment the reviewers you want.",
        "# cadre does not choose for you: every line below starts commented out.",
        "#",
        "# Coverage at the time this was written:",
        "#",
        *render_metrics("#   "),
        *render_matrix("#   "),
    ]
    if gaps:
        out_lines.append(f"# ★ NOTHING in this lineup catches: {' '.join(gaps)}")
        out_lines.append("#")
    for spec_name in sorted(set(rowspec.values())):
        out_lines.append(f"# {spec_name}")

    try:
        roster_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    except OSError as exc:
        raise UsageError(f"could not write {roster_path}: {exc}") from exc
    print()
    print(f"wrote {roster_path} (all commented). Uncomment your lineup, then: cadre review")
    return 0
