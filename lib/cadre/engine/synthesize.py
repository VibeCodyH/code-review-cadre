"""Merge independent panel reviews into `synthesis.md` (`cmd_synthesize`).

Matches `cmd_synthesize()` in `lib/engine/synthesize.sh` byte-for-byte in
delimiters, truncation accounting, lineage/rolls/rebuttal blocks, capability/
window/dead preflight, refusal retry loop, and failure handling.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable, Mapping, Sequence

from ..core.agent import (
    AdapterInfo,
    capability_block,
    dead_cached,
    inspect_adapters,
    retry_wait,
    scrubbed_env,
    window_closed_until,
    window_record,
)
from ..core.classify import (
    classify_run,
    epoch_iso,
    failure_phrase,
    provider_refused,
    provider_window_closed,
)
from ..core.errors import UsageError
from ..core.paths import CadreEnv, slug
from ..core.records import parse_manifest
from ..core.specs import lineage_summary, spec_agent, spec_model


def _nonempty(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _int_env(e: Mapping[str, str], name: str, default: int) -> int:
    raw = e.get(name, "")
    if raw and raw.isdigit():
        return int(raw)
    return default


def _build_rebuttal_block(out: Path) -> str:
    rebut_path = out / "rebuttal.json"
    if not _nonempty(rebut_path):
        return ""
    try:
        data = json.loads(rebut_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict) or data.get("ran") is not True:
        return ""
    marks = data.get("marks")
    if not isinstance(marks, list) or not marks:
        return ""

    def _fmt_names(items: object) -> str:
        if not isinstance(items, list) or not items:
            return "nobody"
        return ", ".join(str(x) for x in items)

    lines: list[str] = []
    for item in marks:
        if not isinstance(item, dict):
            continue
        rev = item.get("reviewer", "")
        src_text = item.get("source_text", "")
        mark = str(item.get("mark", "")).upper()
        held = _fmt_names(item.get("held_by"))
        refuted = _fmt_names(item.get("refuted_by"))
        lines.append(f"  {rev}: {src_text}")
        lines.append(f"    -> {mark} (held: {held}; refuted: {refuted})")
    return "\n".join(lines)


def cmd_synthesize(
    cadre_env: CadreEnv,
    out_dir: Path | str,
    synth: str,
    specs: Sequence[str],
    *,
    adapter_info: Mapping[str, AdapterInfo] | None = None,
    env: Mapping[str, str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    """Merge usable reviews in `out_dir` using `synth`, writing `synthesis.md` or `.failed`."""
    e = os.environ if env is None else env
    out = Path(out_dir)
    cap = _int_env(e, "CADRE_SYNTH_MAX", 200000)
    max_retries = _int_env(e, "CADRE_RETRIES", 3)
    retry_base = _int_env(e, "CADRE_RETRY_WAIT", 60)
    timeout = _int_env(e, "CADRE_TIMEOUT", 900)

    dead: list[str] = []
    sources: list[tuple[str, Path, str]] = []
    for sp in specs:
        sl = slug(sp)
        full_file = out / f"{sl}.md"
        partial_file = out / f"{sl}.md.partial"
        if _nonempty(full_file):
            sources.append((sp, full_file, "ok"))
        elif _nonempty(partial_file):
            sources.append((sp, partial_file, "degraded"))
        else:
            dead.append(sp)

    usable = len(sources)
    if usable < 2:
        print(f"only {usable} usable review(s); nothing to synthesize.")
        return

    sizes = [src_file.stat().st_size for _, src_file, _ in sources]
    total = sum(sizes)

    per = 0
    if total > cap:
        per = cap // usable
        if per < 1:
            per = 1
        print(
            f"⚠ reviews total {total} bytes, over CADRE_SYNTH_MAX ({cap}). Truncating each to {per}."
        )

    body_parts: list[str] = []
    partial_specs: list[str] = []
    capped_specs: list[str] = []
    full_count = 0

    for (sp, src_file, state), size in zip(sources, sizes):
        raw_bytes = src_file.read_bytes()
        cut = False
        if per > 0 and size > per:
            raw_bytes = raw_bytes[:per]
            cut = True
        # Match Bash `text=$(cat ...)` / `text=$(head -c ...)` which strips trailing newlines.
        text = raw_bytes.decode("utf-8", errors="replace").rstrip("\n")
        if state == "degraded":
            body_parts.append(
                f"===== REVIEWER (PARTIAL, THIS REVIEWER STOPPED EARLY): {sp} =====\n{text}\n\n"
            )
            partial_specs.append(sp)
        elif cut:
            body_parts.append(
                f"===== REVIEWER (COMPLETE, BUT CADRE SENT ONLY ITS FIRST {per} BYTES): {sp} =====\n"
                f"{text}\n\n"
            )
            capped_specs.append(sp)
        else:
            body_parts.append(f"===== REVIEWER: {sp} =====\n{text}\n\n")
            full_count += 1

    short_specs = [*partial_specs, *capped_specs]
    completed = full_count + len(capped_specs)
    src_specs = [sp for sp, _, _ in sources]

    if dead:
        dead_str = " ".join(dead)
        body_parts.append(
            f"===== NO USABLE REVIEW: {dead_str} =====\n"
            "These roster members produced no usable review. Say so in the verdict spread and\n"
            "in the header line. Keep them out of every agreement tag: they neither agree nor\n"
            f"disagree with anything. This panel was {len(specs)} reviewers, of whom {completed}\n"
            "returned a complete review.\n\n"
        )

    manifest_rolls = parse_manifest(out / "manifest.txt").get("rolls", "")
    roll_lines: list[str] = []
    if manifest_rolls:
        roll_tokens = manifest_rolls.split()
        for sp in src_specs:
            for tok in roll_tokens:
                if "=" in tok:
                    rs_spec, rs_n = tok.split("=", 1)
                    if rs_spec == sp:
                        roll_lines.append(f"  {sp}: {rs_n} rolls\n")
    if roll_lines:
        body_parts.append(
            "===== SEATS THAT RAN MORE THAN ONCE =====\n"
            + "".join(roll_lines)
            + "Each of these reviewers ran that many times on the same change, and the text\n"
            "under its delimiter is the UNION of those runs, marked `----- roll k of n -----`.\n"
            "It is ONE reviewer: count it once in every denominator and give it one verdict.\n"
            "A finding present in one roll and absent from another is run-to-run variance\n"
            "inside one reviewer, never a disagreement and never a second vote. A finding\n"
            "present in several rolls is still one reviewer raising it.\n\n"
        )

    lin_n, lin_s, lin_dups = lineage_summary(src_specs)
    if lin_dups:
        lin_lines = "".join(f"  {fam}: {', '.join(members)}\n" for fam, members in lin_dups)
        body_parts.append(
            "===== SEATS THAT SHARE A MODEL LINEAGE =====\n"
            + lin_lines
            + "These seats run the same model family, so they fail in the same places and\n"
            f"agreement between them is ONE perspective, not two. The panel's {lin_s} usable\n"
            f"review(s) span {lin_n} independent lineage(s); say so in the panel line. Keep\n"
            "the [x/n] tags counting seats as they do. But when EVERY reviewer that raised a\n"
            "finding is in one of the groups above, append `(one lineage)` to its tag, and\n"
            "never call a finding unanimous when the seats that agree share a lineage.\n\n"
        )

    if short_specs:
        short_str = " ".join(short_specs)
        block = f"===== REVIEWERS WITH INCOMPLETE COVERAGE: {short_str} =====\n"
        if partial_specs:
            block += f"  {' '.join(partial_specs)} -- stopped partway through, out of tokens or time.\n"
        if capped_specs:
            block += (
                f"  {' '.join(capped_specs)} -- reviewed the whole diff, but their review was too long for\n"
                "  this synthesis and CADRE cut it. The reviewer is healthy; the copy you were\n"
                "  given is not the whole of what it wrote. Do not say it stopped early.\n"
            )
        block += (
            "\n"
            "Their text is a real review of the part you can see. Rules for them, unlike a\n"
            "review you have in full:\n"
            "  - On a finding one of them RAISED, it counts in both the numerator and the\n"
            "    denominator, exactly like a complete review.\n"
            "  - On a finding it never mentioned, it counts in NEITHER. That code is outside\n"
            "    what you were given, so its silence is not agreement, disagreement, or\n"
            "    clearance, and the denominator for that finding is smaller. Never list one\n"
            "    under Disagreements for something it simply does not mention.\n"
            "  - Give no overall verdict on behalf of a reviewer that stopped early.\n"
            "\n"
            f"Do the arithmetic for THIS panel. You have {full_count} review(s) in full and {len(short_specs)} with\n"
            f"incomplete coverage ({short_str}). For each finding: denominator = {full_count}, plus one\n"
            f"for EACH of those {len(short_specs)} that raised that finding. So it is {full_count} when none of them\n"
            f"raised it, and at most {full_count + len(short_specs)} when all of them did.\n"
            "\n"
            "The low end is the case that gets written wrong. A defect only the full reviews\n"
            f"named is tagged [x/{full_count}]. A bigger number there claims someone looked at that code\n"
            "and declined to flag it, which is exactly backwards.\n\n"
        )
        body_parts.append(block)

    rb_block = _build_rebuttal_block(out)
    if rb_block:
        body_parts.append(
            "===== REBUTTAL ROUND (COUNTED BY CADRE, NOT A MODEL) =====\n"
            "After the reviews above, every reviewer was shown each finding without its\n"
            "author and asked whether it holds against the code. cadre counted the answers:\n"
            f"{rb_block}\n"
            "\n"
            "Carry each mark onto the finding it belongs to. These are counts, not votes for\n"
            "you to weigh:\n"
            "  - CONTESTED stays contested. List it under Disagreements, say who held it and\n"
            "    who refuted it, and do not decide between them or call it agreed.\n"
            "  - RETRACTED was withdrawn by the reviewer that raised it and held by no one\n"
            "    else. Report it as retracted, never as a live finding.\n"
            "  - UNTESTED means no other reviewer weighed in. It is neither confirmed nor\n"
            "    cleared; keep its [x/n] tag as the reviews give it.\n"
            "  - SURVIVED means another reviewer checked it and nobody refuted it.\n\n"
        )

    body = "".join(body_parts)
    synth_tpl = (cadre_env.root / "lib" / "prompts" / "synthesize.md").read_text(
        encoding="utf-8", errors="replace"
    )
    pf = out / ".synth-prompt"
    pf.write_text(synth_tpl + "\n" + body, encoding="utf-8")

    # Capability preflight.
    info_map = adapter_info
    if info_map is None or synth not in info_map:
        info_map = inspect_adapters(cadre_env, [synth], env=e)
    sblock = capability_block(synth, "synth", info=info_map.get(synth))
    if sblock is not None:
        sdecl, sreason = sblock
        print(
            f"synthesis SKIPPED by capability preflight ({sdecl}: {sreason}). "
            f"Individual reviews are intact in {out}.",
            file=sys.stderr,
        )
        pf.unlink(missing_ok=True)
        return

    until = window_closed_until(cadre_env, synth)
    if until is not None:
        until_iso = epoch_iso(until)
        print(
            f"synthesis SKIPPED, usage window closed until {until_iso} ({synth}). "
            f"Individual reviews are intact in {out}.",
            file=sys.stderr,
        )
        with (out / "report.md").open("a", encoding="utf-8") as rpt:
            rpt.write(
                f"\n> Synthesis (`{synth}`) SKIPPED, usage window closed until {until_iso}. "
                "Individual reviews are intact.\n"
            )
        pf.unlink(missing_ok=True)
        return

    dead_info = dead_cached(cadre_env, synth)
    if dead_info is not None:
        until_ts, why = dead_info
        until_iso = epoch_iso(until_ts)
        print(
            f"synthesis SKIPPED, model not served ({why}), benched until {until_iso} ({synth}). "
            f"Individual reviews are intact in {out}.",
            file=sys.stderr,
        )
        with (out / "report.md").open("a", encoding="utf-8") as rpt:
            rpt.write(
                f"\n> Synthesis (`{synth}`) SKIPPED, model not served, benched until {until_iso}. "
                "Individual reviews are intact.\n"
            )
        pf.unlink(missing_ok=True)
        return

    pcount = ""
    if capped_specs:
        pcount += f", {len(capped_specs)} sent short"
    if partial_specs:
        pcount += f", {len(partial_specs)} partial"
    pnote = f" ({full_count} full{pcount})" if pcount else ""
    print(f"synthesizing {usable} review(s){pnote} with {synth} ...")

    agent = spec_agent(synth)
    model = spec_model(synth)
    call_env_base = scrubbed_env(e)
    call_env_base["CADRE_AGENTS_D"] = str(cadre_env.agents_d)

    synth_tmp = out / ".synth-tmp"
    synth_meta = out / ".synth-tmp.meta"
    attempt = 1
    rc = 0
    raw = ""

    try:
        while True:
            synth_meta.unlink(missing_ok=True)
            smetad = Path(tempfile.mkdtemp(prefix="cadre-smeta."))
            smeta = smetad / "state"
            try:
                sdir = Path(tempfile.mkdtemp(prefix="cadre-synth."))
            except OSError as exc:
                shutil.rmtree(smetad, ignore_errors=True)
                raise UsageError("synthesize: no temp dir") from exc
            try:
                call_env = dict(call_env_base)
                call_env["CADRE_RUN_META"] = str(smeta)
                cmd = [str(cadre_env.root / "bin" / "agentcall"), agent]
                if model:
                    cmd.extend(["-M", model])
                cmd.extend(["-d", str(sdir), "-m", "ro"])
                with pf.open("rb") as stdin_f:
                    proc = subprocess.run(
                        cmd,
                        env=call_env,
                        stdin=stdin_f,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        check=False,
                    )
                rc = proc.returncode
                # Match Bash `raw=$(...)` trailing-newline stripping.
                raw = proc.stdout.decode("utf-8", errors="replace").rstrip("\n")
            finally:
                shutil.rmtree(sdir, ignore_errors=True)
                if smeta.is_file() and smeta.stat().st_size > 0:
                    shutil.move(str(smeta), str(synth_meta))
                shutil.rmtree(smetad, ignore_errors=True)

            synth_tmp.write_text(raw, encoding="utf-8")
            if (
                classify_run(synth_tmp, rc, "synth") == "failed"
                and provider_window_closed(synth_tmp)
            ):
                until_iso = window_record(cadre_env, synth, synth_tmp)
                raw = f"DID NOT COMPLETE, provider usage window closed, not retried: {raw}"
                print(
                    f"synthesis usage window CLOSED, not retried; {synth} skipped until {until_iso}",
                    file=sys.stderr,
                )
                break
            if not provider_refused(synth_tmp, rc):
                synth_tmp.unlink(missing_ok=True)
                break
            synth_tmp.unlink(missing_ok=True)
            if attempt >= max_retries:
                break
            w = retry_wait(attempt, base=retry_base)
            print(f"  synthesis rate limited, waiting {w}s ({attempt + 1}/{max_retries})")
            sleep_fn(w)
            attempt += 1
    finally:
        pf.unlink(missing_ok=True)

    synth_tmp.write_text(raw, encoding="utf-8")
    if classify_run(synth_tmp, rc, "synth") != "ok":
        failed_dest = out / "synthesis.md.failed"
        shutil.move(str(synth_tmp), str(failed_dest))
        synth_meta.unlink(missing_ok=True)
        phrase = failure_phrase(failed_dest, rc, timeout=timeout)
        print(f"synthesis {phrase}, kept as synthesis.md.failed.", file=sys.stderr)
        print(f"The individual reviews are intact in {out}.", file=sys.stderr)
        return

    synth_tmp.unlink(missing_ok=True)
    synth_meta.unlink(missing_ok=True)
    header = (
        f"# Synthesis ({synth})\n\n"
        "_Model-produced and unverified. It merges what the reviewers said; it has\n"
        "not seen the code. Read the individual reviews before acting._\n\n"
    )
    dest = out / "synthesis.md"
    dest.write_text(header + raw + "\n", encoding="utf-8")
    print(f"saved: {dest}")
