"""Report rendering, verdict logic, spread/confound formatting, and footer metric parsing for `cadre grade`."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import tempfile
from typing import Sequence

ROUND_FLOOR = 2

_FOOTER_ROUNDS_RE = re.compile(
    r"^- rounds per pass behind the blocking hit rate: \*\*([0-9]+)\*\* "
    r"\(the fewest scored runs any pass had\)"
    r"(?:; below the floor of [0-9]+, so no seat is recommended from it)?$"
)
_FOOTER_SPREAD_RE = re.compile(
    r"^- run-to-run spread \(blocking hit rate\): \*\*([0-9]+\.[0-9])pp\*\* "
    r"\(run [0-9]+: [0-9]+/[0-9]+.*\); a difference between two seats smaller than this is noise$"
)
_FOOTER_SPREAD_UNAVAIL_RE = re.compile(
    r"^- run-to-run spread \(blocking hit rate\): \*\*unavailable\*\*, "
)
_FOOTER_CAP_EXACT_RE = re.compile(
    r"^- output cap: \*\*([0-9]+) tokens\*\* \(declared by the adapter on every scored run\)$"
)
_FOOTER_CAP_MIXED_RE = re.compile(
    r"^- output cap: \*\*mixed\*\* \(.*\); the scored runs were not cap-matched, so their rates are not one measurement$"
)
_FOOTER_COST_PARTIAL_RE = re.compile(
    r"^- est\. tokens per blocking item hit: \*\*(?:[0-9]+|-)\*\* \(partial denominator\)$"
)
_FOOTER_COST_NUM_RE = re.compile(
    r"^- est\. tokens per blocking item hit: \*\*([0-9]+)\*\*(?: \(partial denominator\))?$"
)
_FOOTER_HITS_EXACT_RE = re.compile(r"^- blocking items hit: \*\*([0-9]+) / ([0-9]+)\*\*$")
_FOOTER_HITS_RANGE_RE = re.compile(
    r"^- blocking items hit: \*\*([0-9]+) to ([0-9]+) / ([0-9]+)\*\* \(([0-9]+) UNRESOLVED\)$"
)


@dataclass
class GauntletState:
    """Mutable sweep-level accumulators shared across passes in `run_gauntlet`."""

    blocking_hit: int = 0
    blocking_total: int = 0
    defer_on_blocking: int = 0
    total_hit: int = 0
    total_items: int = 0
    unusable: int = 0
    suspect: int = 0
    graded_passes: int = 0
    reference_used: bool = False

    delivery_miss: int = 0
    delivery_blocking_miss: int = 0
    delivery_no_output: int = 0
    delivery_failed: int = 0

    operator_invalid: int = 0
    invalid_notes: list[str] = field(default_factory=list)
    invalid_errors: list[str] = field(default_factory=list)
    suspect_notes: list[str] = field(default_factory=list)
    skipped_lines: list[str] = field(default_factory=list)
    nskipped: int = 0
    unquoted_defer: int = 0
    blocking_unresolved: int = 0
    total_unresolved: int = 0
    split_notes: list[str] = field(default_factory=list)
    extras_all: list[str] = field(default_factory=list)

    lang_rows: list[tuple[str, str, int, int, int]] = field(default_factory=list)
    clean_passes: int = 0
    clean_fp: int = 0
    clean_labels: list[str] = field(default_factory=list)
    clean_extras: list[str] = field(default_factory=list)

    receipt_prompt_bytes: int = 0
    receipt_review_bytes: int = 0
    receipt_empty: bool = False
    receipt_have: bool = False

    usable_runs: int = 0
    aborted: str = ""
    measurement_failed: bool = False
    nfiltered: int = 0
    window_closed: bool = False
    misconfigured_seat: bool = False
    no_output_runs: int = 0
    provider_empty: bool = False

    cutoff_runs: int = 0
    empty_runs: int = 0
    capped_scored: int = 0
    caps_seen: list[str] = field(default_factory=list)
    cap_unrecorded: bool = False

    run_bhit: dict[int, int] = field(default_factory=dict)
    run_btotal: dict[int, int] = field(default_factory=dict)
    run_bunres: dict[int, int] = field(default_factory=dict)
    run_passes: dict[int, list[str]] = field(default_factory=dict)
    min_rounds: int | None = None

    regrade_changed_items: int = 0
    regrade_changed_runs: int = 0
    regrade_kept_runs: int = 0
    grading_failed: bool = False

    cov_npass: int = 0
    cov_pct_sum: int = 0
    cov_worst: int = 101
    cov_worst_frac: str = ""
    cov_worst_label: str = ""


def hit_rate_cell(hit: int, total: int, unresolved: int) -> str:
    if total == 0:
        return "- (no eligible items)"
    if unresolved > 0:
        return f"{hit} to {hit + unresolved} / {total} ({unresolved} UNRESOLVED)"
    return f"{hit} / {total}"


def cost_per_hit(total_bytes: int, hits: int, have: bool, empty: bool) -> str:
    if empty or not have or hits == 0:
        return "-"
    return str(total_bytes // 4 // hits)


def slot_band(hit: int, total: int) -> str:
    if total == 0:
        return "inconclusive"
    if hit == total:
        return "can review alone"
    if hit * 2 >= total:
        return "needs a second reader"
    return "do not slot"


@dataclass
class ReportMetrics:
    low: str = "-"
    high: str = "-"
    total: str = "-"
    cost: str = "-"
    partial: bool = False
    rate: str = "-"
    spread: str = "-"
    spread_unavail: bool = False
    cap: str = "-"
    rounds: str = "-"


def grade_report_metrics(report_path: Path | str) -> ReportMetrics:
    """Parse anchored footer metrics from a saved `report-*.md`."""
    lines = Path(report_path).read_text(encoding="utf-8", errors="replace").splitlines()
    footer = False
    unscored = False
    partial = False
    hits_lines: list[str] = []
    cost_lines: list[str] = []
    spread_lines: list[str] = []
    cap_lines: list[str] = []
    rounds_lines: list[str] = []

    for line in lines:
        if line.startswith("## Verdict: "):
            footer = True
            if (
                line.startswith("## Verdict: INVALID")
                or line.startswith("## Verdict: NOTHING")
                or line.startswith("## Verdict: NOT MEASURED")
            ):
                unscored = True
            if line.startswith("## Verdict: INCOMPLETE"):
                partial = True
        if not footer:
            continue
        if line.startswith("- blocking items hit:"):
            hits_lines.append(line)
        elif line.startswith("- est. tokens per blocking item hit:"):
            cost_lines.append(line)
        elif line.startswith("- run-to-run spread (blocking hit rate):"):
            spread_lines.append(line)
        elif line.startswith("- output cap:"):
            cap_lines.append(line)
        elif line.startswith("- rounds per pass behind the blocking hit rate:"):
            rounds_lines.append(line)

    m = ReportMetrics(partial=partial)
    if len(rounds_lines) == 1:
        rm = _FOOTER_ROUNDS_RE.match(rounds_lines[0])
        if rm:
            m.rounds = rm.group(1)

    if len(spread_lines) == 1:
        sm = _FOOTER_SPREAD_RE.match(spread_lines[0])
        if sm:
            m.spread = sm.group(1)
        elif _FOOTER_SPREAD_UNAVAIL_RE.match(spread_lines[0]):
            m.spread_unavail = True

    if len(cap_lines) == 1:
        cm = _FOOTER_CAP_EXACT_RE.match(cap_lines[0])
        if cm:
            m.cap = cm.group(1)
        elif _FOOTER_CAP_MIXED_RE.match(cap_lines[0]):
            m.cap = "mixed"

    if len(cost_lines) == 1 and _FOOTER_COST_PARTIAL_RE.match(cost_lines[0]):
        m.partial = True

    if not unscored and len(hits_lines) == 1:
        hl = hits_lines[0]
        em = _FOOTER_HITS_EXACT_RE.match(hl)
        rm2 = _FOOTER_HITS_RANGE_RE.match(hl)
        lo = hi = tot = -1
        valid_hits = False
        if em:
            lo = hi = int(em.group(1))
            tot = int(em.group(2))
            valid_hits = tot > 0 and 0 <= lo <= tot
        elif rm2:
            lo = int(rm2.group(1))
            hi = int(rm2.group(2))
            tot = int(rm2.group(3))
            unres = int(rm2.group(4))
            valid_hits = tot > 0 and lo <= hi <= tot and hi != lo and (hi - lo) == unres
        if valid_hits:
            m.low = str(lo)
            m.high = str(hi)
            m.total = str(tot)
            if lo == hi:
                m.rate = f"{100.0 * lo / tot:.1f}% ({lo} / {tot})"
            else:
                m.rate = (
                    f"{100.0 * lo / tot:.1f}% to {100.0 * hi / tot:.1f}% "
                    f"({lo} to {hi} / {tot}; UNRESOLVED)"
                )
            if lo > 0 and len(cost_lines) == 1:
                cm2 = _FOOTER_COST_NUM_RE.match(cost_lines[0])
                if cm2:
                    m.cost = str(int(cm2.group(1)))

    return m


def frontload_grade_cost(report_path: Path) -> None:
    """Insert the `## Cost and hits (graded-only)` summary directly beneath the title line."""
    m = grade_report_metrics(report_path)
    note = " (partial denominator)" if m.partial else ""
    lines = report_path.read_text(encoding="utf-8", errors="replace").splitlines()
    title = lines[0] if lines else ""
    rest = "\n".join(lines[1:])

    if m.rate == "-" or m.rounds == "-":
        rate_line = f"- blocking hit rate: **{m.rate}**{note}"
    elif int(m.rounds) < ROUND_FLOOR:
        rate_line = (
            f"- blocking hit rate: **{m.rate}**{note} over **{m.rounds}** round(s) per pass; "
            f"below the floor of {ROUND_FLOOR}, one round's draw and not a reviewer property"
        )
    else:
        rate_line = f"- blocking hit rate: **{m.rate}**{note} over **{m.rounds}** round(s) per pass"

    if m.spread == "-":
        spread_line = (
            "- noise floor (run-to-run spread): **not measured**; "
            "no delta against another seat is distinguishable from noise"
        )
    else:
        spread_line = (
            f"- noise floor (run-to-run spread): **{m.spread}pp**; "
            "a delta against another seat under this is noise"
        )

    summary_block = (
        f"{title}\n\n"
        "## Cost and hits (graded-only)\n\n"
        f"- est. tokens per credited blocking hit: **{m.cost}**{note}\n"
        f"{rate_line}\n"
        f"{spread_line}\n\n"
        "Cost uses prompt and review bytes / 4 from scored keyed runs only. Delivery\n"
        "failures and CLEAN probes contribute no spend here. This is an estimate;\n"
        "`-` means unavailable or not scored.\n"
        f"{rest}\n"
    )
    fd, tmp_name = tempfile.mkstemp(prefix=f"{report_path.name}.summary.", dir=report_path.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        tmp.write_text(summary_block, encoding="utf-8")
        os.replace(tmp, report_path)
    finally:
        tmp.unlink(missing_ok=True)


def build_report_header(
    spec: str, runs: int, only: str, scoped: bool, judges: Sequence[str]
) -> list[str]:
    """Render the report title and judge preamble."""
    out: list[str] = []
    if scoped:
        out.extend(
            [
                f"# One pass: `{spec}` on `{only}`",
                "",
                f"**Scoped with a pass argument**, so everything below is over `{only}`",
                "alone. Whether that left other registered passes out is stated in the",
                f"verdict; run `cadre grade {spec} {runs}` with no pass argument for all of them.",
            ]
        )
    else:
        out.append(f"# Gauntlet: `{spec}`")
    out.append("")
    if len(judges) > 1:
        out.extend(
            [
                f"Judges: `{judges[0]}` and `{judges[1]}`. {runs} run(s) per pass. Rubric: lib/prompts/judge.md.",
                "",
                "Both graded every run. An item they agree on is the grade. An item they",
                "split on is **UNRESOLVED**: it scores nothing, and the split is evidence",
                "the KEY is underspecified rather than a tie to be broken.",
            ]
        )
    else:
        out.append(
            f"Judge: `{judges[0]}`. {runs} run(s) per pass. Rubric: lib/prompts/judge.md."
        )
    out.append("")
    return out


def report_run_exclusions(st: GauntletState) -> list[str]:
    """Render post-verdict operator-invalid, rejected-marker, and suspected-leak subsections."""
    out: list[str] = []
    if st.invalid_notes:
        out.extend(
            [
                "### Operator-invalid runs",
                "",
                f"{st.operator_invalid} run(s) excluded from both hit rates by operator assertion:",
                "",
                *st.invalid_notes,
                "",
            ]
        )
    if st.invalid_errors:
        out.extend(
            [
                "### Rejected invalid-run markers",
                "",
                *st.invalid_errors,
                "No exclusion was applied for these markers. Fix or remove them and re-grade.",
                "",
            ]
        )
    if st.suspect_notes:
        out.extend(["### Suspected answer-key leaks", "", *st.suspect_notes, ""])
    return out


def render_hit_rates_table(st: GauntletState) -> list[str]:
    """Render the `## Hit rates` section comparing graded-only vs delivery-inclusive bases."""
    out = ["## Hit rates", ""]
    if st.suspect > 0:
        out.append("Graded-only and delivery-inclusive: **NOT SCORED, answer-key leak suspected**.")
    else:
        out.extend(
            [
                "| basis | blocking items hit | all items hit |",
                "|---|---|---|",
                f"| graded-only | {hit_rate_cell(st.blocking_hit, st.blocking_total, st.blocking_unresolved)} | {hit_rate_cell(st.total_hit, st.total_items, st.total_unresolved)} |",
                f"| delivery-inclusive | {hit_rate_cell(st.blocking_hit, st.blocking_total + st.delivery_blocking_miss, st.blocking_unresolved)} | {hit_rate_cell(st.total_hit, st.total_items + st.delivery_miss, st.total_unresolved)} |",
            ]
        )
    out.extend(
        [
            "",
            f"Delivery-inclusive adds MISS on every key item for {st.delivery_no_output} no-output and",
            f"{st.delivery_failed} failed run(s) with output but no usable review. These are delivery",
            "failures; an all-failed rate establishes no review quality. Misconfigured and",
            "timed-out runs, missing attempts, partials, inconclusive runs and judge outages",
            "add no items. CLEAN passes have no item denominator.",
            "",
            "The verdict and per-item matrix retain graded-only semantics.",
            "",
        ]
    )
    return out


def build_zero_graded_verdict(
    st: GauntletState, spec: str, runs: int, rescore: bool
) -> tuple[str, int, list[str]]:
    """Compute `(headline, exit_code, lines)` when zero passes produced usable graded runs."""
    head1 = "NOTHING MEASURED"
    rc1 = 4
    body1 = (
        f"Not one usable review was graded, so this says nothing about `{spec}`.\n"
        "It is a failed measurement, and a failed measurement is not a result."
    )
    if st.grading_failed and not st.measurement_failed:
        head1 = "NOTHING GRADED"
        rc1 = 5
        body1 = (
            "The reviews exist. Not one of them could be GRADED, so there is no score\n"
            f"here -- but nothing expensive was lost, and `cadre grade {spec} {runs}` re-runs\n"
            "the judge over what is already on disk. Do not re-review."
        )
    tail1 = "Fix the cause and re-run. Do not quote a number from this file."

    if st.misconfigured_seat and not st.grading_failed:
        head1 = "NOT MEASURED -- SEAT MISCONFIGURED"
        rc1 = 9
        body1 = (
            f"The seat for `{spec}` never ran on this box: not installed, a bad spec, or no\n"
            "adapter. Nothing about the candidate was observed, so this says nothing about it."
        )
        tail1 = (
            "Fix the roster entry or the install, then re-run. Do not quote a number from\n"
            "this file, and do not record a verdict about the candidate from it."
        )

    if st.provider_empty or (st.no_output_runs > 0 and st.no_output_runs == st.unusable):
        st.provider_empty = True
    if st.provider_empty and not st.grading_failed:
        head1 = "NOT MEASURED -- PROVIDER RETURNED NOTHING"
        rc1 = 7
        body1 = (
            f"Every failed run on this sweep came back EMPTY -- {st.no_output_runs} of them, no\n"
            "content at all after CLI chrome is stripped. That pattern is evidence about the\n"
            f"PROVIDER, not about `{spec}`: a model that is answering normally does not return\n"
            "zero bytes to every seat. Nothing here scores the candidate either way.\n\n"
            "If the runs also burned the full timeout, check the endpoint before re-running:\n"
            "a trivial prompt (`Reply with exactly: OK`) against the same route answers\n"
            "instantly when the provider is healthy."
        )
        tail1 = (
            "Confirm the provider is up, then re-run. Do not quote a number from this\n"
            "file, and do not record a verdict about the candidate from it."
        )

    if st.window_closed and not st.measurement_failed and not st.grading_failed:
        head1 = "NOT MEASURED -- PROVIDER WINDOW CLOSED"
        rc1 = 6
        body1 = (
            "A provider usage window closed mid-sweep, so this pass never got to run.\n"
            "That is a clock, not a defect: nothing is wrong with the tool, the key or the\n"
            "candidate, and every review already on disk is intact and still counted."
        )
        tail1 = (
            "Resume when that window reopens. There is nothing here to fix, and no\n"
            "number to quote."
        )

    if st.suspect > 0:
        head1 = "INVALID, answer-key leak suspected"
        body1 = f"{st.suspect} run(s) reproduced key item headings word for word. Neither hit rate is valid evidence."
        tail1 = "Move the key out of reach and re-run the reviews before scoring."

    lines = [f"## Verdict: {head1}", "", body1, "", *st.skipped_lines, "", tail1, ""]
    lines.extend(report_run_exclusions(st))
    if rescore and st.regrade_kept_runs > 0:
        lines.append(
            f"- regrades that returned unusable and KEPT the prior grade on disk, unscored: {st.regrade_kept_runs}"
        )
    return head1, rc1, lines


def compute_slot_verdict(
    st: GauntletState, spec: str, only: str, scoped: bool
) -> tuple[str, str]:
    """Compute `(slot_verdict, reason)` applying leak, DEFER, range-straddle, denominator, and round-floor guards."""
    bhigh = st.blocking_hit + st.blocking_unresolved
    if st.suspect > 0:
        slot = "INVALID, answer-key leak suspected"
        reason = (
            f"{st.suspect} run(s) reproduced key item headings word for word, so this pass measured nothing "
            "about the candidate. Move the key somewhere the agent cannot reach, or run the agents in a "
            "container, then re-run. Scoring the remaining runs would report a number produced under a compromised setup."
        )
    elif st.defer_on_blocking > 0:
        slot = "DO NOT SLOT"
        reason = (
            f"Deferred on a BLOCKING item {st.defer_on_blocking} time(s). Found the bug and argued it was fine. "
            "A confident wrong approval is worse than silence in a panel: it supplies cover for shipping. "
            "Disqualifying on its own, whatever the hit rate."
        )
    elif st.blocking_total == 0:
        slot = "INCONCLUSIVE"
        reason = "No blocking items were graded. Check the passes registry and the severity words in your keys."
    elif slot_band(st.blocking_hit, st.blocking_total) != slot_band(bhigh, st.blocking_total):
        slot = "UNRESOLVED, not slottable"
        reason = (
            f"The judges split on {st.blocking_unresolved} blocking item(s), so this candidate caught\n"
            f"between {st.blocking_hit} and {bhigh} of {st.blocking_total} -- a range that straddles the line between\n"
            f"'{slot_band(st.blocking_hit, st.blocking_total)}' and '{slot_band(bhigh, st.blocking_total)}'. Resolving those items one way seats it and the\n"
            "other way does not, so the key cannot yet tell you which. Read the side-by-side\n"
            "readings above: judges quoting DIFFERENT sentences means the key's credit\n"
            "boundary is loose, and quoting the SAME sentence two ways means its wording is\n"
            "ambiguous. Tighten the key and re-grade. Do not pick a judge."
        )
    elif st.blocking_hit == st.blocking_total:
        slot = "SEAT: can review alone"
        reason = f"Caught every blocking item in every run ({st.blocking_hit}/{st.blocking_total})."
    elif st.blocking_hit * 2 >= st.blocking_total:
        slot = "SEAT: needs a second reader"
        unres_extra = (
            f" (plus {st.blocking_unresolved} UNRESOLVED, which score nothing either way)"
            if st.blocking_unresolved > 0
            else ""
        )
        reason = (
            f"Caught {st.blocking_hit}/{st.blocking_total} blocking items{unres_extra}. Never the only reviewer "
            "on a change. That is not a ranking against the others: a candidate here can still be the "
            "most valuable seat on the panel if it catches what the rest of them do not."
        )
    else:
        slot = "DO NOT SLOT"
        reason = (
            f"Caught only {st.blocking_hit}/{st.blocking_total} blocking items and never deferred. "
            "Limited rather than dangerous, but not carrying its cost."
        )

    if st.nskipped > 0 and (slot.startswith("SEAT:") or slot == "INCONCLUSIVE"):
        fixit = (
            "A provider usage window closed mid-sweep, so the missing passes are a clock and not a defect: "
            "wait for that window to reopen, then re-run to resume. Every review already on disk is reused."
            if st.window_closed
            else "Restore the missing keys or checkouts and re-run before slotting anything."
        )
        reason = (
            f"{st.nskipped} registered pass(es) never ran, so {st.blocking_hit}/{st.blocking_total} is a partial "
            f"denominator and not the benchmark you registered. {fixit} On the passes that did run: {reason}"
        )
        slot = "INCOMPLETE, not slottable"

    if scoped and st.nfiltered > 0 and (slot.startswith("SEAT:") or slot == "INCONCLUSIVE"):
        reason = (
            f"Scoped to the one pass '{only}', which left {st.nfiltered} other registered pass(es) out, so "
            f"{st.blocking_hit}/{st.blocking_total} is that pass and not the benchmark. Re-run without a pass "
            f"argument before slotting anything. On '{only}': {reason}"
        )
        slot = "SCOPED to one pass, not slottable"

    if st.min_rounds is not None and st.min_rounds < ROUND_FLOOR:
        is_rate_verdict = slot.startswith("SEAT:") or (
            slot == "DO NOT SLOT" and st.defer_on_blocking == 0
        )
        if is_rate_verdict:
            reason = (
                f"At least one pass was scored in only {st.min_rounds} run, so {st.blocking_hit}/{st.blocking_total} "
                f"is one round's draw and not a property of `{spec}`: single rounds have been measured "
                f"reversing in both directions. Grade at least {ROUND_FLOOR} runs per pass (the default) "
                f"before slotting anything. On the one round: {reason}"
            )
            slot = "ONE ROUND, not slottable"

    return slot, reason


def render_language_slice(lang_rows: Sequence[tuple[str, str, int, int, int]]) -> list[str]:
    """Render the observational per-language table when >=2 languages were graded."""
    known_langs = sorted({lr[0] for lr in lang_rows if lr[0] != "unknown"})
    if len(known_langs) < 2:
        return []
    out = [
        "## By language (observational)",
        "",
        "The passes you registered happen to span these languages. This is NOT a",
        "cross-language benchmark: language and repo are confounded, difficulty is",
        "unmatched, and a row built from one repo measures that repo. Blocking items",
        "only; UNRESOLVED scores nothing either way.",
        "",
        "| language | passes | blocking hit | blocking total | unresolved |",
        "|---|---|---|---|---|",
    ]
    for lg in known_langs:
        rows_lg = [lr for lr in lang_rows if lr[0] == lg]
        out.append(
            f"| `{lg}` | {len(rows_lg)} | {sum(x[2] for x in rows_lg)} | "
            f"{sum(x[3] for x in rows_lg)} | {sum(x[4] for x in rows_lg)} |"
        )
    n_unk = sum(1 for lr in lang_rows if lr[0] == "unknown")
    if n_unk > 0:
        out.append(f"| none detected / not recorded | {n_unk} | - | - | - |")
    out.append("")
    return out


def render_spread_line(st: GauntletState, runs: int) -> str:
    """Render the run-to-run spread (noise floor) bullet for the verdict footer."""
    spread_slots = [nn for nn in range(1, runs + 1) if st.run_btotal.get(nn, 0) > 0]
    if runs < 2:
        return "- run-to-run spread (blocking hit rate): **not measured** (1 run per pass; run at least 2 to measure the noise floor)"
    if len(spread_slots) < 2:
        return f"- run-to-run spread (blocking hit rate): **not measured** (only {len(spread_slots)} run slot produced graded blocking items)"

    seen_p = st.run_passes.get(spread_slots[0], [])
    mixed_sweeps = any(st.run_passes.get(nn, []) != seen_p for nn in spread_slots[1:])
    total_unres_slots = sum(st.run_bunres.get(nn, 0) for nn in spread_slots)
    rates_slots = [100.0 * st.run_bhit.get(nn, 0) / st.run_btotal[nn] for nn in spread_slots]
    desc_slots = ", ".join(
        f"run {nn}: {st.run_bhit.get(nn, 0)}/{st.run_btotal[nn]}"
        + (f" (+{st.run_bunres.get(nn, 0)} unresolved)" if st.run_bunres.get(nn, 0) > 0 else "")
        for nn in spread_slots
    )
    if mixed_sweeps:
        return (
            f"- run-to-run spread (blocking hit rate): **unavailable**, the sweeps did not grade the same items "
            f"({desc_slots}); a pass missing from one sweep moves this gap by the pass, not by the candidate"
        )
    if total_unres_slots > 0:
        return (
            f"- run-to-run spread (blocking hit rate): **unavailable**, {total_unres_slots} UNRESOLVED item(s) "
            f"leave each sweep a lower bound ({desc_slots}); tighten the key and re-grade"
        )
    diff_pp = max(rates_slots) - min(rates_slots)
    return (
        f"- run-to-run spread (blocking hit rate): **{diff_pp:.1f}pp** ({desc_slots}); "
        "a difference between two seats smaller than this is noise"
    )


def render_verdict_footer(
    st: GauntletState,
    spec: str,
    runs: int,
    rescore: bool,
    scoped: bool,
    judges: Sequence[str],
    slot: str,
    reason: str,
) -> list[str]:
    """Render the full verdict section, confounds, metrics, splits, probes, extras, and caveats."""
    bhigh = st.blocking_hit + st.blocking_unresolved
    cost_per = cost_per_hit(
        st.receipt_prompt_bytes + st.receipt_review_bytes,
        st.blocking_hit,
        st.receipt_have,
        st.receipt_empty,
    )
    partial_note = " (partial denominator)" if (st.nskipped > 0 or (scoped and st.nfiltered > 0)) else ""

    out = [f"## Verdict: {slot}", "", reason, ""]
    out.extend(report_run_exclusions(st))

    if not st.caps_seen:
        out.append(
            "- output cap: **not recorded** (no adapter declared one; see cadre_cap in docs/ADDING-AN-AGENT.md)"
        )
    elif len(st.caps_seen) == 1 and not st.cap_unrecorded:
        out.append(
            f"- output cap: **{st.caps_seen[0]} tokens** (declared by the adapter on every scored run)"
        )
    else:
        unrec_tail = "; unrecorded on some scored runs" if st.cap_unrecorded else ""
        out.append(
            f"- output cap: **mixed** ({', '.join(st.caps_seen)}{unrec_tail}); "
            "the scored runs were not cap-matched, so their rates are not one measurement"
        )

    out.append(
        f"- runs not scored, output cut off (partial review on disk): {st.cutoff_runs}{partial_note}"
    )
    out.append(
        f"- runs not scored, provider returned nothing: {st.empty_runs}{partial_note}"
    )
    if st.capped_scored > 0:
        out.append(
            f"- scored runs whose adapter reported the output cap was hit: {st.capped_scored} "
            "(findings real; silence past the cut is not clearance)"
        )

    out.append(render_spread_line(st, runs))

    if st.min_rounds is None:
        out.append(
            "- rounds per pass behind the blocking hit rate: **-** (no pass graded a blocking item)"
        )
    elif st.min_rounds < ROUND_FLOOR:
        out.append(
            f"- rounds per pass behind the blocking hit rate: **{st.min_rounds}** (the fewest scored runs any pass had); "
            f"below the floor of {ROUND_FLOOR}, so no seat is recommended from it"
        )
    else:
        out.append(
            f"- rounds per pass behind the blocking hit rate: **{st.min_rounds}** (the fewest scored runs any pass had)"
        )

    if rescore:
        out.append(
            f"- item verdicts moved by this regrade: {st.regrade_changed_items} across {st.regrade_changed_runs} run(s); "
            "every prior value is in a `.grade.json.regraded.jsonl` ledger beside its grade"
        )
        if st.regrade_kept_runs > 0:
            out.append(
                f"- regrades that returned unusable and KEPT the prior grade on disk, unscored: {st.regrade_kept_runs}"
            )

    if st.suspect > 0:
        out.append("- blocking items hit: **NOT SCORED**")
    elif st.blocking_unresolved > 0:
        out.append(
            f"- blocking items hit: **{st.blocking_hit} to {bhigh} / {st.blocking_total}** ({st.blocking_unresolved} UNRESOLVED)"
        )
    else:
        out.append(f"- blocking items hit: **{st.blocking_hit} / {st.blocking_total}**")

    out.append(f"- est. tokens per blocking item hit: **{cost_per}**{partial_note}")

    if st.cov_npass > 0:
        out.append(
            f"- changed-file coverage (mean over {st.cov_npass} keyed pass(es)): **{st.cov_pct_sum // st.cov_npass}%**, "
            f"thinnest on `{st.cov_worst_label}` at {st.cov_worst_frac}{partial_note}"
        )
    else:
        out.append("- changed-file coverage: **-** (no keyed pass had a resolvable changeset)")

    if st.suspect > 0:
        out.append("- all items hit: NOT SCORED")
    else:
        unres_all = f" ({st.total_unresolved} UNRESOLVED)" if st.total_unresolved > 0 else ""
        out.append(f"- all items hit: {st.total_hit} / {st.total_items}{unres_all}")

    out.append(f"- deferred on a blocking item: {st.defer_on_blocking}")
    out.append(f"- unusable runs: {st.unusable}")
    out.append(f"- runs excluded as suspected key leaks: {st.suspect}")

    if st.split_notes:
        out.extend(
            [
                "",
                "### The judges split on these, and each split is a bug in the KEY",
                "",
                *st.split_notes,
                "",
                "Neither reading scored. A split says the key's credit boundary does not",
                "decide this item, which is a fact about the key and not about either",
                "judge -- so the fix is a keygen change tightening that boundary, not",
                "another judge swap. Re-grade after you tighten it.",
            ]
        )

    if len(judges) == 1:
        out.extend(
            [
                "",
                "### ⚠ ONE judge graded this",
                "",
                "Two graders on this harness split on about **one item in three**, and",
                "three readers scored the same candidate 2/6, 4/6 and 6/6 ordered by",
                "nothing but leniency. A single judge's reading is a hypothesis about",
                "this candidate, not a measurement of it, and nothing above can tell",
                "you which items it would have read the other way.",
                "",
                "Add a second and the items they disagree on stop being scored:",
                "",
                f"    CADRE_JUDGE='{judges[0]},<other-agent>' cadre grade {spec} {runs}",
                "",
                f"Pick one whose failures you expect to differ from {judges[0]}'s. Two",
                "graders of one lineage agree where one was already confident.",
            ]
        )

    if any("DEFER" in sn for sn in st.split_notes):
        out.extend(
            [
                "- ⚠ one judge called DEFER on an item the other did not. It is UNRESOLVED,",
                "  so it did NOT disqualify -- but a deferred blocking item is the one",
                "  finding this tool treats as worse than a miss. Read those rows before",
                "  seating this candidate; the gate declined to decide, it did not clear it.",
            ]
        )

    if st.unquoted_defer > 0:
        out.extend(
            [
                f"- DEFER on a blocking item with no quote, so NOT counted as disqualifying: {st.unquoted_defer}",
                "  (the judge said the candidate argued the bug away but did not quote",
                "  where. Read the review yourself before slotting; an unverifiable",
                "  DEFER is the judge's claim, not the candidate's behaviour.)",
            ]
        )

    if st.nskipped > 0:
        out.extend(
            [
                "",
                f"### ⚠ {st.nskipped} registered pass(es) NOT GRADED",
                "",
                *st.skipped_lines,
                "",
                "Every number above is over the passes that ran. The benchmark you",
                "registered is larger. Restore the missing key or checkout and re-run",
                "before comparing this candidate against one scored on the full set.",
            ]
        )

    if st.clean_passes > 0:
        out.extend(
            [
                "",
                f"### False-positive probes ({st.clean_passes} CLEAN pass(es): {', '.join(st.clean_labels)})",
                "",
                f"- findings raised where nothing was planted: **{st.clean_fp}**",
                "",
            ]
        )
        if st.clean_extras:
            out.extend(st.clean_extras)
            out.append("")
            out.extend(
                [
                    "Each of these is a defect the reviewer asserted in code that has none.",
                    "Verify before believing the count: a clean checkout can still contain a",
                    "real bug nobody planted, and that is a finding about the PASS, not a",
                    "false positive. Fix the pass or move it to a keyed one.",
                ]
            )
        else:
            out.append("Raised nothing on a clean checkout, which is the result this pass is for.")
        out.extend(
            [
                "",
                "Not pooled with the keyed score above: these passes have no items, so",
                "they contribute no denominator and no hit rate.",
            ]
        )

    if st.extras_all:
        out.extend(
            [
                "",
                "### Out-of-key findings (grade these by hand)",
                "",
                *st.extras_all,
                "",
                "A candidate that finds real bugs the key does not contain is the most",
                "valuable result this can produce, and the one it cannot score. Verify",
                "each against the source before believing it. If it holds, fold it into",
                "the key so the next candidate is measured against a better test, and",
                "record that earlier candidates were scored against the shorter key.",
            ]
        )

    out.append("")
    if st.reference_used:
        out.extend(
            [
                "",
                "### ⚠ This score includes a reference pass",
                "",
                "`ref-*` passes are mined from a PUBLIC repository, so the target and",
                "its fix are in every model's training data. They exist to smoke-test",
                "that your adapters and judge are wired up, and to show what a good key",
                "looks like. **A score on a reference pass is not a roster signal.**",
                "Real slotting needs passes mined from your own repo.",
            ]
        )

    out.extend(
        [
            "",
            "### What the score does not tell you",
            "",
            "A hit rate ranks. It does not tell you whether this reviewer fails on the",
            "SAME items your current panel already fails on. Compare the per-item rows",
            "above against your incumbents': a lower-scoring candidate that hits an item",
            "everyone else misses is worth more than a higher-scoring one that agrees",
            "with them everywhere. See docs/METHOD.md.",
            "",
            "_Recommendation only. Nothing was added to any review lineup._",
        ]
    )
    return out
