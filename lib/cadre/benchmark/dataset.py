"""Operational dataset aggregation (`cadre dataset [out-dir]`, parity with `lib/aggregate.sh`)."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from ..core.errors import UsageError
from ..core.paths import CadreEnv, slug, write_atomic
from ..core.records import parse_manifest
from ..core.specs import spec_family
from .passes import init_home


def cmd_dataset(cadre_env: CadreEnv, argv: Sequence[str]) -> int:
    """Aggregate `$CADRE_HOME/reviews/*` into `slots.tsv` and `panels.tsv`."""
    init_home(cadre_env)
    reviews_dir = cadre_env.home / "reviews"
    if not reviews_dir.is_dir():
        raise UsageError(f"no reviews at {reviews_dir}")

    out_dir = Path(argv[0]) if argv else (cadre_env.home / "dataset")
    out_dir.mkdir(parents=True, exist_ok=True)
    slots_path = out_dir / "slots.tsv"
    panels_path = out_dir / "panels.tsv"

    panel_dirs = sorted(p for p in reviews_dir.iterdir() if p.is_dir())
    slot_rows: list[list[str]] = []

    for pdir in panel_dirs:
        pname = pdir.name
        live_slots = pdir / "slots.tsv"
        if live_slots.is_file() and live_slots.stat().st_size > 0:
            for line in live_slots.read_text(encoding="utf-8", errors="replace").splitlines():
                cols = line.split("\t")
                if len(cols) < 2 or not cols[1]:
                    continue
                padded = [cols[i] if i < len(cols) else "" for i in range(12)]
                slot_rows.append([pname, *padded[1:12], "recorded"])
            continue

        manifest = parse_manifest(pdir / "manifest.txt")
        roster = manifest.get("roster", "").split()
        if not roster:
            continue
        for spec in roster:
            sl = slug(spec)
            st = "failed"
            art: Path | None = None
            for suffix, state_name in (
                (".md", "ok"),
                (".md.partial", "degraded"),
                (".md.inconclusive", "inconclusive"),
                (".md.failed", "failed"),
            ):
                cand = pdir / f"{sl}{suffix}"
                if cand.is_file() and cand.stat().st_size > 0:
                    st = state_name
                    art = cand
                    break
            nbytes = art.stat().st_size if art is not None else 0
            slot_rows.append(
                [pname, spec, spec_family(spec), st, str(nbytes), "", "", "", "", "", "", "", "reconstructed"]
            )

    slot_header = "panel\tslot\tfamily\tstatus\tbytes\tsecs\tprompt_bytes\tv\tprompt_sha\tadapter_sha\tharness_sha\tmodel\tsource"
    write_atomic(
        slots_path,
        "\n".join([slot_header, *("\t".join(r) for r in slot_rows)]) + "\n",
    )

    panel_lines = ["panel\tdiff_id\tseats\tok\tdegraded\tinconclusive\tfailed\tsynthesis"]
    for pdir in panel_dirs:
        pname = pdir.name
        manifest = parse_manifest(pdir / "manifest.txt")
        bt = manifest.get("base-tree", "")
        rt = manifest.get("reviewed-tree", "")
        diff_id = f"{bt[:8]}..{rt[:8]}" if (bt and rt) else "unknown"

        seats = ok = deg = inc = fail = 0
        for row in slot_rows:
            if row[0] != pname:
                continue
            st = row[3]
            if st == "skipped":
                continue
            seats += 1
            if st == "ok":
                ok += 1
            elif st == "degraded":
                deg += 1
            elif st == "inconclusive":
                inc += 1
            else:
                fail += 1

        syn = "none"
        if (pdir / "synthesis.md").is_file() and (pdir / "synthesis.md").stat().st_size > 0:
            syn = "ok"
        elif (pdir / "synthesis.md.failed").is_file() and (pdir / "synthesis.md.failed").stat().st_size > 0:
            syn = "failed"

        panel_lines.append(f"{pname}\t{diff_id}\t{seats}\t{ok}\t{deg}\t{inc}\t{fail}\t{syn}")

    write_atomic(panels_path, "\n".join(panel_lines) + "\n")
    print(f"wrote {slots_path}")
    print(f"wrote {panels_path}")
    return 0
