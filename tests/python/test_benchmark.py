"""Unit tests for Phase 3 Python benchmark engine modules (`anchors`, `grade`, `panel`,
`table_manifest`, `dataset`, `miner`, `keys`)."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))

from cadre.benchmark.anchors import compute_blockers, scan_anchors
from cadre.benchmark.dataset import cmd_dataset
from cadre.benchmark.grade import (
    cost_per_hit,
    coverage_scan,
    grade_report_metrics,
    judge_incoherent,
    leak_check,
    need_runs,
    quote_collisions,
    regrade_ledger,
    reviewed_commit_line,
    scan_run_evidence,
    slot_band,
)
from cadre.benchmark.keys import key_item_text, two_sided_line
from cadre.benchmark.panel import cmd_panel
from cadre.benchmark.table_manifest import TableManifest, TableManifestError
from cadre.core.errors import UsageError
from cadre.core.paths import CadreEnv


class TestBenchmarkUnits(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cadre-test-p3-"))
        self.home = self.tmp / "home"
        self.work = self.tmp / "work"
        self.home.mkdir()
        self.work.mkdir()
        self.cenv = CadreEnv(
            root=ROOT,
            home=self.home,
            work=self.work,
            agents_d=self.tmp / "no-user-agents",
            prompt_file=None,
            lock_file=ROOT / "cadre.lock.json",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_anchor_scanner_overlap_drift_unresolved_and_exclude(self) -> None:
        patch = "@@ -10,5 +10,5 @@\n"
        excl = "@@ -12,1 +12,1 @@\n"
        shares, blockers = compute_blockers("src/app.ts", "app.ts", ["src/app.ts", "other/my_app.ts"])
        self.assertEqual(shares, 1)
        self.assertIn("my_app.ts", blockers)

        text = (
            "Bug in src/app.ts:11 (inside hunk)\n"
            "Bug in app.ts:12 (excluded by intervening commit)\n"
            "Drift in src/app.ts:30 (outside hunk)\n"
            "Ghost in src/app.ts:200 (past EOF)\n"
            "Ignored in my_app.ts:11 (blocker)\n"
        )
        res = scan_anchors(
            text,
            path="src/app.ts",
            basename="app.ts",
            patch=patch,
            blockers=blockers,
            unique=shares,
            oldlen=50,
            newlen=50,
            exclude=excl,
        )
        self.assertEqual(res.checked, 4)
        self.assertEqual(res.drift, 2)
        self.assertEqual(res.unresolved, 1)
        self.assertIn("src/app.ts:12", res.anchors)
        self.assertIn("src/app.ts:30", res.anchors)
        self.assertEqual(res.unresolved_anchors, "src/app.ts:200")

    def test_grade_helpers_and_metrics_parser(self) -> None:
        self.assertEqual(need_runs("2"), 2)
        with self.assertRaises(UsageError):
            need_runs("--rescore")
        with self.assertRaises(UsageError):
            need_runs("0")

        self.assertEqual(slot_band(0, 0), "inconclusive")
        self.assertEqual(slot_band(4, 4), "can review alone")
        self.assertEqual(slot_band(2, 4), "needs a second reader")
        self.assertEqual(slot_band(1, 4), "do not slot")

        self.assertEqual(cost_per_hit(4000, 2, True, False), "500")
        self.assertEqual(cost_per_hit(4000, 0, True, False), "-")
        self.assertEqual(cost_per_hit(4000, 2, True, True), "-")

        kf = self.tmp / "key.md"
        kf.write_text(
            "### K1 - BLOCKING - Swallows timeout errors silently across retries\nBody 1\n"
            "### K2 - SHOULD-FIX - Drops retry payload when requeuing job items\nBody 2\n"
        )
        self.assertIn("Body 1", key_item_text(kf, "K1"))
        self.assertNotIn("Body 2", key_item_text(kf, "K1"))

        rev = self.tmp / "rev.md"
        rev.write_text(
            "1. blocking - Swallows timeout errors silently across retries\n"
            "2. should-fix - Drops retry payload when requeuing job items\n"
        )
        self.assertEqual(leak_check(kf, rev), 2)

        ev = scan_run_evidence(kf, rev, 0)
        self.assertEqual(ev.leaked, 2)

        gf = self.tmp / "g.json"
        gf.write_text(json.dumps({"items": {"K1": "MISS"}, "extras": []}))
        self.assertTrue(judge_incoherent(gf, rev))

        gf2 = self.tmp / "g2.json"
        gf2.write_text(
            json.dumps(
                {
                    "items": {"K1": "HIT", "K2": "HIT"},
                    "quotes": {"K1": "same quote", "K2": "same   quote"},
                }
            )
        )
        self.assertEqual(quote_collisions(gf2), {"K1", "K2"})

        ok, nchg, summary = regrade_ledger(self.cenv, gf, gf2, "judgeA", kf, kept_prior=False)
        self.assertTrue(ok)
        self.assertEqual(nchg, 2)
        self.assertIn("K1 MISS→HIT", summary)

        cov = coverage_scan(rev, ["src/a.ts", "src/x/index.ts", "src/y/index.ts"])
        self.assertEqual((cov.total, cov.covered, cov.uncovered), (3, 0, 3))

        self.assertIn("not recorded", two_sided_line(self.cenv, "p1", kf))

        runlog = self.tmp / "runs.jsonl"
        runlog.write_text(
            json.dumps({"event": "complete", "slug": "s1", "run": 1, "target_sha": "abcdef1234567890"})
            + "\n"
        )
        self.assertIn("matches the pass row", reviewed_commit_line(runlog, "s1", 1, "abcdef1234567890"))

    def test_table_manifest_lifecycle_and_freeze(self) -> None:
        rep = self.home / "report-demo.md"
        kf = self.home / "keys" / "p1.md"
        kf.parent.mkdir(parents=True, exist_ok=True)
        kf.write_text("### K1 - BLOCKING - test\n")

        tm = TableManifest(self.cenv, rep, "codex", 2, "all-runs", True, "", ["judge"])
        tm.record_pass("p1", "abc123", kf)
        tm.record_run("p1", 1, "graded", "K1=HIT")
        tm.record_totals(1, 1, 0, 1, 1, 0, 0, 0, 0)
        tm.working_report.write_text("# Gauntlet: `codex`\n\nBody\n")
        tm.finish(tm.working_report)

        self.assertTrue(rep.is_file())
        self.assertIn("Status: `frozen`.", rep.read_text())
        manifest = json.loads((self.home / "report-demo.table" / "manifest.json").read_text())
        self.assertEqual(manifest["status"], "frozen")

        with self.assertRaises(TableManifestError):
            TableManifest(self.cenv, rep, "codex", 2, "all-runs", False, "", ["judge"])

    def test_panel_unresolved_and_spread_unavailable(self) -> None:
        rep = self.home / "report-cand-by-j.md"
        rep.write_text(
            "# Gauntlet: `cand`\n\n"
            "## p1\n\n"
            "- run 1: K1=UNRESOLVED K2=HIT, verdict \"ok\"\n"
            "- run 2: K1=MISS K2=HIT, verdict \"ok\"\n\n"
            "## Verdict: SEAT: needs a second reader\n\n"
            "Reason.\n\n"
            "- output cap: **not recorded** (no adapter declared one; see cadre_cap in docs/ADDING-AN-AGENT.md)\n"
            "- run-to-run spread (blocking hit rate): **unavailable**, 1 UNRESOLVED item(s) leave each sweep a lower bound (run 1: 1/2 (+1 unresolved), run 2: 1/2); tighten the key and re-grade\n"
            "- rounds per pass behind the blocking hit rate: **2** (the fewest scored runs any pass had)\n"
            "- blocking items hit: **2 to 3 / 4** (1 UNRESOLVED)\n"
            "- est. tokens per blocking item hit: **500**\n"
        )
        m = grade_report_metrics(rep)
        self.assertTrue(m.spread_unavail)
        self.assertEqual(m.spread, "-")

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cmd_panel(self.cenv, [])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("Noise floor: NOT MEASURED. Spread was unavailable", text)
        self.assertIn("UNRES*", text)
        self.assertIn("NOTHING in this lineup catches: p1/K1", text)

    def test_dataset_aggregates_recorded_and_reconstructed_panels(self) -> None:
        rev = self.home / "reviews"
        p1 = rev / "panel1"
        p1.mkdir(parents=True)
        (p1 / "manifest.txt").write_text("base-tree: 11111111aaaa\nreviewed-tree: 22222222bbbb\n")
        (p1 / "slots.tsv").write_text("panel1\tcodex\topenai\tok\t500\t12\t900\t2\tp\ta\th\t\n")
        (p1 / "synthesis.md").write_text("merged\n")

        out_dir = self.tmp / "ds"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cmd_dataset(self.cenv, [str(out_dir)])
        self.assertEqual(rc, 0)
        self.assertIn("11111111..22222222\t1\t1\t0\t0\t0\tok", (out_dir / "panels.tsv").read_text())
        self.assertIn("\trecorded\n", (out_dir / "slots.tsv").read_text())


if __name__ == "__main__":
    unittest.main()
