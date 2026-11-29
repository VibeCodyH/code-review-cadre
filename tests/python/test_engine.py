"""Unit tests for the Python live review engine (`lib/cadre/engine/`)."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout

from cadre.core.paths import CadreEnv, slug
from cadre.core.specs import SeatEntry
from cadre.engine.claims import (
    engine_claims,
    engine_findings,
    engine_panel,
    engine_write_findings,
)
from cadre.engine.rebut import rebut_block, rebut_votes, render_rebuttal_markdown
from cadre.engine.review import (
    DiffMetrics,
    _evaluate_roster_gates,
    claim_live,
    claim_pstart,
    claim_review,
    cmd_review,
)
from cadre.engine.review_report import shell_quote_q
from cadre.engine.settle import cmd_settle
from cadre.engine.synthesize import cmd_synthesize

ROOT = Path(__file__).resolve().parents[2]


def _make_stub_env(tmp: Path) -> tuple[CadreEnv, dict[str, str], Path]:
    home = tmp / "home"
    work = tmp / "work"
    agents_d = tmp / "agents.d"
    bin_d = tmp / "bin"
    for d in (home, work, agents_d, bin_d):
        d.mkdir(parents=True, exist_ok=True)
    env = {
        "HOME": str(tmp),
        "PATH": f"{bin_d}:/usr/bin:/bin",
        "CADRE_ROOT": str(ROOT),
        "CADRE_HOME": str(home),
        "CADRE_WORK": str(work),
        "CADRE_AGENTS_D": str(agents_d),
        "CADRE_RETRY_WAIT": "0",
        "CADRE_PROBE": "0",
    }
    cadre_env = CadreEnv.from_env(env, root=ROOT)
    return cadre_env, env, bin_d


def _add_stub_agent(agents_d: Path, bin_d: Path, name: str, body: str) -> None:
    exe = bin_d / name
    exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    exe.chmod(0o755)
    (agents_d / f"{name}.sh").write_text(f"run_{name}() {{\n{body}\n}}\n", encoding="utf-8")


class TestEngineUnits(unittest.TestCase):
    def test_claims_findings_panel_and_stray_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "panel-1"
            out.mkdir()
            (out / "manifest.txt").write_text(
                "base-tree: aaaa1111\nreviewed-tree: bbbb2222\n", encoding="utf-8"
            )

            s_ok = slug("alpha")
            s_deg = slug("beta")
            # Include invalid UTF-8 bytes so we verify binary/stray-byte safety.
            (out / f"{s_ok}.md").write_bytes(
                b"- blocking: drops write on retry\xff\xfe\n"
                b"#### **1. `nit`** rename var\n"
                b"Verdict: blocking\n"
            )
            (out / f"{s_deg}.md.partial").write_text(
                "- should-fix: missing bounds check\n_TRUNCATED_\n", encoding="utf-8"
            )
            (out / "synthesis.md").write_text(
                "# Synthesis (synth)\n\n"
                "- blocking [1/2]: drops write on retry\n"
                "- should-fix [2/2]: missing bounds check\n",
                encoding="utf-8",
            )

            claims = engine_claims(out, ["alpha", "beta", "absent_seat"])
            self.assertEqual(len(claims), 3)
            self.assertEqual(claims[0]["reviewer"], "alpha")
            self.assertEqual(claims[0]["reviewer_state"], "ok")
            self.assertEqual(claims[0]["severity_stated"], "blocking")
            self.assertEqual(claims[0]["source"], {"file": f"{s_ok}.md", "line": 1})
            self.assertIsNone(claims[0]["location"])
            for c in claims:
                self.assertNotIn("status", c)
                self.assertNotIn("ledger_id", c)
                self.assertNotIn("verdict", c)

            findings = engine_findings(out)
            self.assertEqual(len(findings), 2)
            self.assertEqual(findings[0]["agreement"], {"numerator": 1, "denominator": 2})
            self.assertIsNone(findings[0]["status"])
            self.assertIsNone(findings[0]["ledger_id"])

            panel = engine_panel(
                out,
                [("gated", "?min-lines=500", "diff is 4 lines")],
                ["alpha", "beta", "absent_seat"],
            )
            states = {p["reviewer"]: p["state"] for p in panel}
            self.assertEqual(
                states,
                {"alpha": "ok", "beta": "degraded", "absent_seat": "absent", "gated": "skipped"},
            )

            with redirect_stdout(io.StringIO()):
                dest = engine_write_findings(
                    out,
                    "synth",
                    [("gated", "?min-lines=500", "diff is 4 lines")],
                    ["alpha", "beta", "absent_seat"],
                )
            self.assertIsNotNone(dest)
            doc = json.loads((out / "findings.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["schema"], "cadre/findings@1")
            self.assertEqual(doc["verify"], {"ran": False})
            self.assertEqual(doc["synthesis"], {"status": "ok", "agent": "synth"})
            self.assertNotIn("rebuttal", doc)

            # Corrupt rebuttal.json warns and leaves rebuttal omitted.
            (out / "rebuttal.json").write_text("{not-json", encoding="utf-8")
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                engine_write_findings(out, "synth", [], ["alpha", "beta"])
            self.assertIn("does not parse", err.getvalue())
            doc2 = json.loads((out / "findings.json").read_text(encoding="utf-8"))
            self.assertNotIn("rebuttal", doc2)

    def test_synthesize_truncation_delimiters_and_window_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cadre_env, env, bin_d = _make_stub_env(tmp)
            captured = tmp / "captured.txt"
            _add_stub_agent(
                cadre_env.agents_d,
                bin_d,
                "synth",
                f'printf "%s\\n" "$prompt" > "{captured}"\n'
                'echo "- blocking [1/2]: merged issue"\n'
                'echo "Verdict: blocking"\n',
            )

            out = tmp / "panel"
            out.mkdir()
            (out / "manifest.txt").write_text("base-tree: aa\nreviewed-tree: bb\n", encoding="utf-8")
            (out / "report.md").write_text("# Report\n", encoding="utf-8")
            (out / f"{slug('codex')}.md").write_text("- blocking: " + ("x" * 200) + "\n", encoding="utf-8")
            (out / f"{slug('codex:gpt-5')}.md.partial").write_text(
                "- should-fix: partial note\n_TRUNCATED_\n", encoding="utf-8"
            )

            # Trigger CADRE_SYNTH_MAX capping on the full review while keeping partial labelled PARTIAL.
            env_cap = dict(env, CADRE_SYNTH_MAX="120")
            buf = io.StringIO()
            with redirect_stdout(buf):
                cmd_synthesize(cadre_env, out, "synth", ["codex", "codex:gpt-5"], env=env_cap)
            self.assertTrue((out / "synthesis.md").is_file())
            prompt_text = captured.read_text(encoding="utf-8")
            self.assertIn("COMPLETE, BUT CADRE SENT ONLY ITS FIRST 60 BYTES", prompt_text)
            self.assertIn("PARTIAL, THIS REVIEWER STOPPED EARLY", prompt_text)
            self.assertIn("SEATS THAT SHARE A MODEL LINEAGE", prompt_text)

            # Closed usage window skips synthesis and appends note to report.md.
            wdir = cadre_env.home / "windows"
            wdir.mkdir(parents=True, exist_ok=True)
            (wdir / slug("synth")).write_text(f"{int(time.time()) + 3600}\n", encoding="utf-8")
            (out / "synthesis.md").unlink()
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                cmd_synthesize(cadre_env, out, "synth", ["codex", "codex:gpt-5"], env=env)
            self.assertIn("usage window closed", err.getvalue())
            self.assertFalse((out / "synthesis.md").exists())
            self.assertIn("SKIPPED, usage window closed", (out / "report.md").read_text(encoding="utf-8"))

    def test_settle_exit_codes_and_fenced_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cadre_env, env, bin_d = _make_stub_env(tmp)
            ledger = cadre_env.home / "ledger"
            ledger.write_text("# header comment\nL1 | wontfix | known noise\n", encoding="utf-8")
            review = tmp / "report.md"
            review.write_text("- blocking: something\n", encoding="utf-8")

            _add_stub_agent(
                cadre_env.agents_d,
                bin_d,
                "jsettled",
                "cat <<'JSON'\n"
                "Here is the result:\n"
                "```json\n"
                '{"findings":[{"status":"SETTLED","ledger_id":"L1","summary":"known"}]}\n'
                "```\n"
                "JSON",
            )
            _add_stub_agent(
                cadre_env.agents_d,
                bin_d,
                "jnew",
                'printf "{\\"findings\\":[{\\"status\\":\\"NEW\\",\\"summary\\":\\"real bug\\"},{\\"status\\":\\"SETTLED\\",\\"ledger_id\\":\\"L1\\",\\"summary\\":\\"known\\"}]}\\n"',
            )
            _add_stub_agent(
                cadre_env.agents_d,
                bin_d,
                "jfail",
                'echo "partial json {"; return 1',
            )

            out_s = io.StringIO()
            with redirect_stdout(out_s):
                rc0 = cmd_settle(cadre_env, [str(review), "--judge", "jsettled"], env=env)
            self.assertEqual(rc0, 0)
            self.assertIn("already settled (1 of 1)", out_s.getvalue())

            out_n = io.StringIO()
            with redirect_stdout(out_n):
                rc1 = cmd_settle(cadre_env, [str(review), "--judge", "jnew"], env=env)
            self.assertEqual(rc1, 1)
            self.assertIn("NEW (1 of 2):", out_n.getvalue())

            err_f = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err_f):
                rc_fail = cmd_settle(cadre_env, [str(review), "--judge", "jfail"], env=env)
            self.assertEqual(rc_fail, 1)
            self.assertIn("failed or stopped early", err_f.getvalue())
            # Ledger remained completely untouched.
            self.assertEqual(
                ledger.read_text(encoding="utf-8"),
                "# header comment\nL1 | wontfix | known noise\n",
            )

    def test_rebut_votes_block_and_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            rf = tmp / "rebut.md"
            long_why = "a" * 320
            rf.write_text(
                f"**F1:** HOLDS — verified in code\n"
                f"- F2 – refuted: {long_why}\n"
                f"F3. cannot tell - missing file\n"
                f"F1: REFUTED changed my mind\n"
                f"F99: HOLDS out of range\n",
                encoding="utf-8",
            )
            rows = rebut_votes(rf, 3)
            self.assertEqual(rows[0][0], 1)
            self.assertEqual(rows[0][1], "CONFLICT")
            self.assertEqual(rows[1][0], 2)
            self.assertEqual(rows[1][1], "REFUTED")
            self.assertEqual(len(rows[1][2]), 303)
            self.assertTrue(rows[1][2].endswith("..."))
            self.assertEqual(rows[2], (3, "CANNOT TELL", "missing file"))

            rev = tmp / "rev.md"
            rev.write_text(
                "- blocking: first issue\nline two\n\nVerdict: blocking\n- nit: second\n",
                encoding="utf-8",
            )
            blk = rebut_block(rev, 1, [1, 5])
            self.assertEqual(blk, ["- blocking: first issue", "line two"])

            rj = tmp / "rebuttal.json"
            rj.write_text(
                json.dumps(
                    {
                        "ran": True,
                        "findings": 1,
                        "rebutters": [{"reviewer": "a", "state": "ok", "answered": 1}],
                        "not_asked": [],
                        "marks": [
                            {
                                "id": 1,
                                "reviewer": "a",
                                "source": {"file": "a.md", "line": 1},
                                "severity_stated": "blocking",
                                "source_text": "- blocking: bug",
                                "mark": "contested",
                                "author_vote": "HOLDS",
                                "held_by": [],
                                "refuted_by": ["b"],
                                "cannot_tell": [],
                                "no_vote": [],
                                "conflicting": [],
                                "votes": [{"reviewer": "b", "vote": "REFUTED", "reason": "false"}],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            md = render_rebuttal_markdown(rj)
            self.assertIn("## Rebuttal round", md)
            self.assertIn("**1 contested, 0 retracted, 0 untested, 0 survived.**", md)
            self.assertIn("### Contested (1)", md)

    def test_claims_admission_gates_and_panel_floor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            out = tmp / "lbl"
            self.assertEqual(claim_review(out), 0)
            self.assertTrue((out / ".claim").is_file())
            # Live claim from current PID returns 8.
            with redirect_stderr(io.StringIO()):
                self.assertEqual(claim_review(out), 8)
            self.assertTrue(claim_live(str(os.getpid()), os.uname().nodename, str(int(time.time())), os.uname().nodename, claim_pstart(os.getpid())))

            # Finished review refuses without --force (exit 2), reclaims with --force (exit 0).
            (out / ".claim").unlink()
            (out / "report.md").write_text("# done\n", encoding="utf-8")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(claim_review(out, force=False), 2)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(claim_review(out, force=True), 0)
            parked = list(tmp.glob("lbl.stale.*"))
            self.assertEqual(len(parked), 1)

            # Shell quoting for manifest roster-path.
            self.assertEqual(shell_quote_q(""), "''")
            self.assertEqual(shell_quote_q("/tmp/a/b"), "/tmp/a/b")
            self.assertTrue(shell_quote_q("/tmp/a b\nc").startswith("$'"))

            # Gate evaluation.
            metrics = DiffMetrics(
                lines=10, files=2, has_nontest=True, has_test=True, paths=("src/a.py", "tests/t.py")
            )
            entries = [
                SeatEntry("a", ("?min-lines=5", "x2"), rolls=2),
                SeatEntry("b", ("?min-lines=50",), rolls=1),
                SeatEntry("c", ("?untested",), rolls=1),
                SeatEntry("d", ("?paths=src/",), rolls=1),
            ]
            specs, skipped, rolls = _evaluate_roster_gates(
                entries, full=False, all_seats=False, metrics=metrics
            )
            self.assertEqual(specs, ["a", "d"])
            self.assertEqual(rolls, {"a": 2})
            self.assertEqual([(s, g) for s, g, _ in skipped], [("b", "?min-lines=50"), ("c", "?untested")])

            # End-to-end CADRE_PANEL_MIN exit 10.
            cadre_env, env, bin_d = _make_stub_env(tmp / "e2e")
            _add_stub_agent(
                cadre_env.agents_d,
                bin_d,
                "good",
                'echo "- blocking: real bug"; echo "Verdict: blocking"',
            )
            _add_stub_agent(
                cadre_env.agents_d,
                bin_d,
                "bad",
                'echo "DID NOT COMPLETE, error"; return 1',
            )
            target = tmp / "e2e" / "target"
            target.mkdir()
            (target / "a.py").write_text("x = 1\n", encoding="utf-8")
            env_floor = dict(env, CADRE_PANEL_MIN="2")
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                rc = cmd_review(
                    cadre_env,
                    ["--full", "--label", "floor1", "--roster", "good,bad", str(target)],
                    env=env_floor,
                )
            self.assertEqual(rc, 10)
            self.assertIn("PANEL BELOW FLOOR", err.getvalue())
            self.assertTrue((cadre_env.home / "reviews" / "floor1" / "findings.json").is_file())


if __name__ == "__main__":
    unittest.main()
