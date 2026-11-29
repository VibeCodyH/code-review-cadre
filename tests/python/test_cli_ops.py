"""Unit & parity tests for Phase 2 Python CLI commands (`passes`, `preflight`, `doctor`,
`onboard`, `ledger`, `receipts`, `seats`, `lock`, `selfcheck`)."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))

from cadre.benchmark.keys import key_is_clean, key_items, key_problems, key_severity
from cadre.cli import dispatch_cli
from cadre.core.errors import UsageError
from cadre.core.git_ops import run_git
from cadre.core.paths import CadreEnv
from cadre.ops import cmd_seats


def _capture(fn, *args, **kwargs) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = fn(*args, **kwargs)
    return rc, out.getvalue(), err.getvalue()


class TestKeysAndDoctor(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cadre-test-p2-"))
        self.home = self.tmp / "home"
        self.work = self.tmp / "work"
        self.home.mkdir()
        self.work.mkdir()
        self.env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.tmp / "user"),
            "CADRE_ROOT": str(ROOT),
            "CADRE_HOME": str(self.home),
            "CADRE_WORK": str(self.work),
            "CADRE_AGENTS_D": str(self.tmp / "no-user-agents"),
        }

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_key_validation_helpers(self) -> None:
        kf = self.tmp / "k.md"
        kf.write_text("### K2 - SHOULD-FIX - race\n### K1 - BLOCKING - leak\n")
        self.assertEqual(key_items(kf), ["K1", "K2"])
        self.assertEqual(key_severity(kf, "K1"), "blocking")
        self.assertEqual(key_severity(kf, "K2"), "should-fix")
        self.assertFalse(key_is_clean(kf))
        self.assertEqual(key_problems(kf), [])

        clean = self.tmp / "clean.md"
        clean.write_text("### **CLEAN** - no planted defects\n")
        self.assertTrue(key_is_clean(clean))
        self.assertEqual(key_problems(clean), [])

        contradiction = self.tmp / "badclean.md"
        contradiction.write_text("### CLEAN\nMentions K1\n")
        self.assertEqual(key_problems(contradiction), ["declares CLEAN but also lists 1 key item(s)"])

        clobbered = self.tmp / "clobbered.md"
        clobbered.write_text("Scoring rules mention K1.\n")
        probs = key_problems(clobbered)
        self.assertEqual(len(probs), 1)
        self.assertIn("has no '### K1", probs[0])

    def test_doctor_pass_checks_and_key_inside_checkout(self) -> None:
        checkout = self.work / "pass1"
        checkout.mkdir()
        run_git(checkout, ["init", "-q"], check=True)
        run_git(checkout, ["config", "user.name", "t"], check=True)
        run_git(checkout, ["config", "user.email", "t@t"], check=True)
        (checkout / "a.txt").write_text("hi\n")
        run_git(checkout, ["add", "-A"], check=True)
        run_git(checkout, ["commit", "-q", "-m", "init"], check=True)

        keys_dir = self.home / "keys"
        keys_dir.mkdir()
        key_ok = keys_dir / "p1.md"
        key_ok.write_text("### K1 - BLOCKING - bug\n")
        (self.home / "passes.conf").write_text(f"p1|abc123|{checkout}|HEAD~1|keys/p1.md\n")

        rc, out, _ = _capture(dispatch_cli, ["doctor"], env=self.env)
        self.assertEqual(rc, 0)
        self.assertIn("ok, 1 key items, 1 commits visible", out)

        # Put key inside checkout -> doctor MUST fail with exit 1.
        leaked = checkout / "leaked.md"
        leaked.write_text("### K1 - BLOCKING - bug\n")
        (self.home / "passes.conf").write_text(f"p1|abc123|{checkout}|HEAD~1|{leaked}\n")
        rc, out, _ = _capture(dispatch_cli, ["doctor"], env=self.env)
        self.assertEqual(rc, 1)
        self.assertIn("KEY IS INSIDE THE CHECKOUT", out)


class TestOpsCommands(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cadre-test-ops-"))
        self.home = self.tmp / "home"
        self.work = self.tmp / "work"
        self.home.mkdir()
        self.work.mkdir()
        self.env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.tmp / "user"),
            "CADRE_ROOT": str(ROOT),
            "CADRE_HOME": str(self.home),
            "CADRE_WORK": str(self.work),
            "CADRE_AGENTS_D": str(self.tmp / "no-user-agents"),
        }

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_passes_and_ledger_and_onboard(self) -> None:
        rc, out, _ = _capture(dispatch_cli, ["passes"], env=self.env)
        self.assertEqual(rc, 0)
        self.assertIn("no passes yet", out)

        (self.home / "passes.conf").write_text("# comment\np1|1111111|dir1|HEAD~1|keys/p1.md\n")
        rc, out, _ = _capture(dispatch_cli, ["passes"], env=self.env)
        self.assertEqual(rc, 0)
        self.assertIn("LABEL", out)
        self.assertIn("p1", out)

        rc, out, _ = _capture(dispatch_cli, ["ledger", "path"], env=self.env)
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), str(self.home / "ledger"))

        rc, out, _ = _capture(dispatch_cli, ["ledger", "show"], env=self.env)
        self.assertEqual(rc, 0)
        self.assertIn("no ledger at", out)

        (self.home / "ledger").write_text("L1 | wontfix | intentional\n")
        rc, out, _ = _capture(dispatch_cli, ["ledger"], env=self.env)
        self.assertEqual(rc, 0)
        self.assertIn("L1 | wontfix | intentional", out)

        with self.assertRaises(UsageError):
            dispatch_cli(["ledger", "write"], env=self.env)

        rc, out, _ = _capture(dispatch_cli, ["onboard", "--brief"], env=self.env)
        self.assertEqual(rc, 0)
        self.assertIn("{env:PROVIDER_API_KEY}", out)

        rc, out, _ = _capture(dispatch_cli, ["onboard"], env=self.env)
        self.assertEqual(rc, 0)
        self.assertIn("Adding a second reviewer, free.", out)

    def test_receipts_grouping_harness_and_model_splits(self) -> None:
        r1 = self.tmp / "r1"
        r2 = self.tmp / "r2"
        r1.mkdir()
        r2.mkdir()
        # Headerless live slots.tsv with 12 columns (model in col 12).
        (r1 / "slots.tsv").write_text(
            "p1\tclaudecr:high\tanthropic\tok\t400\t12\t1200\t2\t\t\thashA\topus-5\n"
            "p1\tcodex\topenai\tok\t800\t20\t1200\t2\t\t\thashA\t\n"
        )
        (r2 / "slots.tsv").write_text(
            "p2\tclaudecr:high\tanthropic\tok\t400\t15\t1200\t2\t\t\thashB\tsonnet-5\n"
            "p2\tcodex\topenai\tfailed\t100\t\t\t?\t\t\t\t\n"
        )

        rc, out, _ = _capture(dispatch_cli, ["receipts", str(r1), str(r2)], env=self.env)
        self.assertEqual(rc, 0)
        self.assertIn("Listed on more than one row, one per slots.tsv schema: openai.", out)
        self.assertIn("Harness: these rows span 2 versions (hashA, hashB).", out)
        self.assertIn("Harness: 1 row(s) name none", out)
        self.assertIn("Model: seat claudecr:high was served by 2 different model sets (opus-5; sonnet-5).", out)
        self.assertIn("1 rows predate prompt-byte capture", out)

    def test_seats_window_stale_pruning_and_health_classification(self) -> None:
        rev = self.home / "reviews"
        live = rev / "panel-a"
        stale = rev / "panel-a.stale.12345.999"
        live.mkdir(parents=True)
        stale.mkdir(parents=True)

        # Stale dir must be pruned even though it has runs.jsonl.
        (stale / "runs.jsonl").write_text(
            json.dumps({"event": "complete", "panel": "panel-a", "seat": "ghost", "family": "x", "state": "failed", "secs": 10, "ts": 100}) + "\n"
        )

        events = [
            {"event": "complete", "panel": "p1", "seat": "fast", "family": "openai", "state": "ok", "secs": 10, "ts": 1000},
            {"event": "complete", "panel": "p2", "seat": "fast", "family": "openai", "state": "ok", "secs": 20, "ts": 2000},
            {"event": "complete", "panel": "p3", "seat": "fast", "family": "openai", "state": "ok", "secs": 30, "ts": 3000},
            {"event": "complete", "panel": "p1", "seat": "slow", "family": "anthropic", "state": "ok", "secs": 150, "ts": 1000},
            {"event": "complete", "panel": "p2", "seat": "slow", "family": "anthropic", "state": "ok", "secs": 150, "ts": 2000},
            {"event": "complete", "panel": "p3", "seat": "slow", "family": "anthropic", "state": "ok", "secs": 150, "ts": 3000},
            {"event": "complete", "panel": "p1", "seat": "flaky", "family": "xai", "state": "failed", "secs": 5, "ts": 1000},
            {"event": "complete", "panel": "p2", "seat": "flaky", "family": "xai", "state": "ok", "secs": 5, "ts": 2000},
            {"event": "complete", "panel": "p3", "seat": "flaky", "family": "xai", "state": "failed", "secs": 5, "ts": 3000},
            {"event": "complete", "panel": "p1", "seat": "skipped_only", "family": "meta", "state": "skipped", "secs": None, "ts": 1000},
        ]
        (live / "runs.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n")

        cenv = CadreEnv.from_env(self.env)
        rc, out, _ = _capture(cmd_seats, cenv, [str(rev)], now=3000 + 86400 * 2)
        self.assertEqual(rc, 0)
        self.assertNotIn("ghost", out)
        self.assertIn("UNRELIABLE", out)
        self.assertIn("TOO SLOW", out)
        self.assertIn("NEVER RAN, every panel skipped it", out)
        self.assertIn("1 skipped panel(s) are in SKIP", out)
        # Flaky (rank 0) appears ahead of slow (rank 1) ahead of fast (rank 2).
        self.assertLess(out.index("flaky"), out.index("slow"))
        self.assertLess(out.index("slow"), out.index("fast"))

    def test_bin_cadre_routes_to_python_cli_end_to_end(self) -> None:
        proc = subprocess.run(
            [str(ROOT / "bin" / "cadre"), "preflight", "--roster", "codex,opencode:cerebras/qwen3"],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Roster source: explicit", proc.stdout)
        self.assertIn("opencode:cerebras/qwen3", proc.stdout)
        self.assertIn("role:reviewer", proc.stdout)

    def test_help_and_helper_commands_work_via_python_entrypoint(self) -> None:
        from cadre.cli import main as cli_main

        for argv in ([], ["-h"], ["--help"]):
            rc, out, err = _capture(cli_main, argv)
            self.assertEqual(rc, 0, err)
            self.assertIn("Code Review Cadre:", out)
            self.assertIn("cadre contract-snapshot", out)
            self.assertIn("cadre export-evidence", out)

        rc, out, err = _capture(cli_main, ["no-such-cmd"])
        self.assertEqual(rc, 2)
        self.assertIn("unknown command 'no-such-cmd'", err)
        self.assertIn("Code Review Cadre:", out)

        # Both standalone helper scripts route through cadre.cli without needing
        # HOME / CADRE_HOME / CADRE_WORK state paths.
        stateless_env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / "lib")}
        for cmd in ("contract-snapshot", "export-evidence"):
            proc = subprocess.run(
                [sys.executable, "-B", "-m", "cadre.cli", cmd, "--help"],
                env=stateless_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("usage:", proc.stdout.lower())

        # Missing helper script (e.g. non-editable install without CADRE_ROOT)
        # fails with a clear UsageError instead of a raw python3 file error.
        empty_root = self.tmp / "empty-root"
        empty_root.mkdir()
        with self.assertRaises(UsageError) as ctx:
            dispatch_cli(["contract-snapshot", "--help"], env={"CADRE_ROOT": str(empty_root)})
        self.assertIn("helper script not found", str(ctx.exception))
        self.assertIn("CADRE_ROOT", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
