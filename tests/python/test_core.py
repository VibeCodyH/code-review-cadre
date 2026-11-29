"""Comprehensive unit tests for `lib/cadre/core/*` with Bash parity cross-checks."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))

from cadre.core.agent import (
    AdapterInfo,
    capability_block,
    dead_cached,
    dead_record,
    dispatch,
    prompt_is_security_audit,
    retry_wait,
    scrubbed_env,
    window_closed_until,
    window_record,
)
from cadre.core.classify import (
    classify_run,
    content_empty,
    env_blocked,
    epoch_iso,
    explicit_verdict,
    extract_severity_lines,
    failure_kind,
    failure_phrase,
    has_verdict,
    misconfigured_line,
    provider_refused,
    provider_window_closed,
    quota_exhausted,
    rate_limited,
    review_findings,
    strip_ansi,
    window_reset_epoch,
)
from cadre.core.errors import SecretsRefusalError, UsageError
from cadre.core.git_ops import (
    build_diff_checkout,
    build_target_checkout,
    changed_files,
    detect_language,
    lang_of_path,
    run_git,
    secrets_preflight,
)
from cadre.core.hashing import (
    adapter_files,
    adapter_sha,
    check_lock,
    content_sha,
    harness_sha,
    lock_receipt,
)
from cadre.core.json_extract import extract_json, extract_json_slice
from cadre.core.paths import (
    CadreEnv,
    check_state_outside_target,
    is_inside,
    slug,
    write_atomic,
)
from cadre.core.prompts import detect_test_cmd, render_review_prompt, run_prerun
from cadre.core.records import (
    SLOTS_SCHEMA_V,
    json_escape,
    meta_field,
    meta_num,
    parse_manifest,
    read_events,
    read_slots,
    record_event,
    write_slots,
)
from cadre.core.specs import (
    lineage_summary,
    parse_roster,
    quota_pool_key,
    select_roster,
    spec_agent,
    spec_family,
    spec_model,
)


class TestPathsAndSlug(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cadre-test-paths-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_slug_matches_posix_cksum(self) -> None:
        samples = [
            "codex",
            "codex:gpt-5.4",
            "opencode:ollama/qwen3:14b",
            "vendor/model",
            "vendor-model",
            "agent:a b/c?d=1",
        ]
        for s in samples:
            with self.subTest(spec=s):
                ck = subprocess.run(
                    ["cksum"], input=s.encode("utf-8"), capture_output=True, check=True
                ).stdout.decode("ascii").split()[0]
                self.assertTrue(slug(s).endswith(f"-{ck}"))
        self.assertNotEqual(slug("vendor/model"), slug("vendor-model"))

    def test_cadre_env_requires_home_or_explicit(self) -> None:
        with self.assertRaises(UsageError) as ctx:
            CadreEnv.from_env({})
        self.assertEqual(ctx.exception.exit_code, 2)
        self.assertIn("CADRE_HOME", str(ctx.exception))

        env = CadreEnv.from_env(
            {"CADRE_HOME": str(self.tmp / "h"), "CADRE_WORK": str(self.tmp / "w")}
        )
        self.assertEqual(env.home, self.tmp / "h")
        self.assertEqual(env.work, self.tmp / "w")

    def test_cadre_env_refuses_work_inside_home(self) -> None:
        with self.assertRaises(UsageError):
            CadreEnv.from_env(
                {"CADRE_HOME": str(self.tmp / "h"), "CADRE_WORK": str(self.tmp / "h" / "work")}
            )
        with self.assertRaises(UsageError):
            CadreEnv.from_env(
                {"CADRE_HOME": str(self.tmp / "h"), "CADRE_WORK": str(self.tmp / "h")}
            )

    def test_is_inside_and_state_guard(self) -> None:
        parent = self.tmp / "repo"
        child = parent / "sub"
        sibling = self.tmp / "repo-out"
        child.mkdir(parents=True)
        sibling.mkdir()
        self.assertTrue(is_inside(child, parent))
        self.assertFalse(is_inside(parent, parent))
        self.assertFalse(is_inside(sibling, parent))
        check_state_outside_target(sibling, parent)
        with self.assertRaises(UsageError):
            check_state_outside_target(child, parent)

    def test_write_atomic(self) -> None:
        p = self.tmp / "sub" / "out.txt"
        write_atomic(p, "hello\n")
        self.assertEqual(p.read_text(), "hello\n")
        write_atomic(p, b"world\n")
        self.assertEqual(p.read_bytes(), b"world\n")


class TestSpecsAndRoster(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cadre-test-specs-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_spec_family_and_lineage(self) -> None:
        self.assertEqual(spec_agent("opencode:openai/gpt-5"), "opencode")
        self.assertEqual(spec_model("opencode:openai/gpt-5"), "openai/gpt-5")
        self.assertEqual(spec_model("codex"), "")

        self.assertEqual(spec_family("claude"), "anthropic")
        self.assertEqual(spec_family("cursor:claude-opus-5-thinking"), "anthropic")
        self.assertEqual(spec_family("codex:o4-mini"), "openai")
        self.assertEqual(spec_family("opencode:openai/sol-1"), "openai")
        self.assertNotEqual(spec_family("opencode:vendor/console-7b"), "openai")
        self.assertEqual(spec_family("opencode:vendor/swe-1.5"), "cognition")
        self.assertEqual(spec_family("opencode:vendor/hy3-large"), "tencent")
        self.assertEqual(spec_family("vibe"), "mistral")
        self.assertEqual(spec_family("copilot"), "openai")

        uniq, total, dups = lineage_summary(["claude", "grok", "cursor:sonnet-5", "codex"])
        self.assertEqual((uniq, total), (3, 4))
        self.assertEqual(dups, [("anthropic", ["claude", "cursor:sonnet-5"])])

    def test_quota_pool_key(self) -> None:
        self.assertEqual(quota_pool_key("kiro:glm-5"), "kiro")
        self.assertEqual(quota_pool_key("kiro:minimax-m2.5"), "kiro")
        self.assertEqual(quota_pool_key("opencode:ollama/qwen3"), "opencode:ollama")
        self.assertEqual(quota_pool_key("opencode:openai/gpt-5"), "opencode:openai")

    def test_parse_and_select_roster(self) -> None:
        entries = parse_roster(
            "# comment\ncodex x2 ?min-lines=200 ?paths=src/*, claude ?untested\n",
            "test",
        )
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].spec, "codex")
        self.assertEqual(entries[0].rolls, 2)
        self.assertEqual(entries[0].gates, ("x2", "?min-lines=200", "?paths=src/*"))
        self.assertEqual(entries[1].spec, "claude")
        self.assertEqual(entries[1].rolls, 1)

        for bad in ("codex x1", "codex x5", "codex ?min-lines=0", "codex ?paths=", "codex, codex", "# only comment"):
            with self.subTest(bad=bad):
                with self.assertRaises(UsageError):
                    parse_roster(bad, "test")

        home = self.tmp / "home"
        work = self.tmp / "work"
        home.mkdir()
        (home / "roster").write_text("codex\nclaude\n", encoding="utf-8")
        cenv = CadreEnv.from_env({"CADRE_HOME": str(home), "CADRE_WORK": str(work)})
        sel = select_roster(None, self.tmp, cenv, env={})
        self.assertIsNotNone(sel)
        assert sel is not None
        self.assertEqual(sel.layer, "global")
        self.assertEqual([e.spec for e in parse_roster(sel.raw, sel.source)], ["codex", "claude"])


class TestHashingAndLock(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cadre-test-hash-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_content_sha_and_harness_sha(self) -> None:
        a = self.tmp / "a.txt"
        b = self.tmp / "b.txt"
        c = self.tmp / "c.txt"
        d = self.tmp / "d.txt"
        a.write_text("#a")
        b.write_text("x=1")
        c.write_text("#")
        d.write_text("ax=1")
        self.assertEqual(len(content_sha([a, b])), 12)
        self.assertNotEqual(content_sha([a, b]), content_sha([c, d]))
        self.assertEqual(content_sha([a, self.tmp / "missing"]), "")
        h = harness_sha(ROOT)
        self.assertEqual(len(h), 12)
        self.assertTrue(all(ch in "0123456789abcdef" for ch in h))

    def test_check_lock_and_receipt_against_shipped_lock(self) -> None:
        cenv = CadreEnv(
            root=ROOT,
            home=self.tmp / "clean-home",
            work=self.tmp / "work",
            agents_d=self.tmp / "clean-home" / "agents.d",
            prompt_file=None,
            lock_file=ROOT / "cadre.lock.json",
        )
        self.assertEqual(check_lock(cenv), [])
        rec = lock_receipt(cenv, "claude")
        self.assertEqual(len(rec["lock_sha"]), 64)
        self.assertEqual(rec["lock_adapter_sha"], adapter_sha("claude", cenv))
        self.assertGreaterEqual(len(adapter_files("pireview", cenv)), 5)


class TestClassify(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cadre-test-cls-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _w(self, name: str, data: str | bytes) -> Path:
        p = self.tmp / name
        if isinstance(data, bytes):
            p.write_bytes(data)
        else:
            p.write_text(data, encoding="utf-8")
        return p

    def test_severity_and_ansi_and_binary_safety(self) -> None:
        raw = (
            b"1. **blocking** - drops payload\n"
            b"* **Severity**: `should-fix` (real bug)\n"
            b"### 3. Critical path skips lock (`nit`)\n"
            b"- [major] src/app.ts\n"
            b"\xff\xfe invalid utf8 line\n"
            b"**Summary:** no major issues found\n"
        )
        f = self._w("sev.md", raw)
        lines = extract_severity_lines(f)
        self.assertEqual([(ln, sv.lower()) for ln, sv, _ in lines], [(1, "blocking"), (2, "should-fix"), (3, "nit"), (4, "major")])
        self.assertEqual(review_findings(f), 4)

        chrome = self._w("chrome.txt", "\x1b[32m  \x1b[0m\n\t\n")
        self.assertTrue(content_empty(chrome))
        self.assertEqual(strip_ansi("\x1b[?25hOK\x1b[0m"), "OK")

    def test_verdict_and_refusals_and_windows(self) -> None:
        clean = self._w("clean.md", "Reviewed the diff.\n\nOverall verdict: ship it\n")
        self.assertTrue(has_verdict(clean))
        self.assertTrue(explicit_verdict(clean))
        self.assertEqual(classify_run(clean, 0), "ok")

        rate_ok_verdict = self._w(
            "rate_review.md",
            "There is no 429 rate limit check needed here.\nVerdict: ship it\n",
        )
        self.assertEqual(classify_run(rate_ok_verdict, 0), "ok")

        rate_fail = self._w("rate_fail.md", "Request not approved: 429 Too Many Requests\nRecommendation: retry after 60s\n")
        self.assertTrue(rate_limited(rate_fail))
        self.assertFalse(explicit_verdict(rate_fail))
        self.assertEqual(classify_run(rate_fail, 0), "failed")

        budget = self._w("budget.md", "You've hit your monthly spend limit. Raise it at billing.\n")
        self.assertTrue(quota_exhausted(budget))
        self.assertFalse(provider_window_closed(budget))

        win_iso = self._w(
            "win_iso.md",
            "API error 429: Subscription quota exhausted. Your usage window resets at 2099-01-01T00:00:00Z.\n",
        )
        self.assertTrue(provider_window_closed(win_iso))
        self.assertEqual(window_reset_epoch(win_iso, now=1700000000), 4070908800)
        self.assertEqual(epoch_iso(4070908800), "2099-01-01T00:00:00Z")

        win_rel = self._w("win_rel.md", "Individual quota reached. Resets in 2h05m10s.\n")
        self.assertTrue(provider_window_closed(win_rel))
        self.assertEqual(window_reset_epoch(win_rel, now=1000), 1000 + 2 * 3600 + 5 * 60 + 10)

        win_clk = self._w("win_clk.md", "You've hit your session limit · resets 7:10pm (America/New_York)\n")
        self.assertTrue(provider_window_closed(win_clk))
        # 2026-07-28 20:00:00Z = 16:00 EDT; 7:10pm EDT = 23:10:00Z (+3h10m = +11400s)
        base_now = 1785268800  # 2026-07-28T20:00:00Z
        self.assertEqual(window_reset_epoch(win_clk, now=base_now), base_now + 3 * 3600 + 10 * 60)

        tier = self._w("tier.md", "You've reached your Fable 5 limit. Switch to another model to continue.\n")
        self.assertTrue(provider_window_closed(tier))
        self.assertEqual(classify_run(tier, 0), "failed")

        tier_spend = self._w("tier_spend.md", "You've reached your monthly spend limit. Switch to another model to continue.\n")
        self.assertFalse(provider_window_closed(tier_spend))
        self.assertTrue(quota_exhausted(tier_spend))

        eb = self._w("eb.md", "bwrap: loopback failed: Operation not permitted. I could not inspect the diff.\nOverall verdict: should-fix\n")
        self.assertTrue(env_blocked(eb))
        self.assertEqual(classify_run(eb, 0), "failed")

    def test_meta_override_synth_context_and_failure_phrase(self) -> None:
        trunc = self._w("trunc.md", "1. blocking - bug\n_TRUNCATED, stopped early\n")
        self.assertEqual(classify_run(trunc, 1, ctx="run"), "degraded")
        self.assertEqual(classify_run(trunc, 0, ctx="synth"), "ok")
        self.assertEqual(classify_run(trunc, 1, ctx="synth"), "failed")

        meta_f = self._w("withmeta.md", "some output\n_TRUNCATED\n")
        self._w("withmeta.md.meta", "state=ok\n")
        self.assertEqual(classify_run(meta_f, 1, ctx="run"), "ok")

        empty_meta = self._w("emptymeta.md", "   \n")
        self._w("emptymeta.md.meta", "state=ok\n")
        self.assertEqual(classify_run(empty_meta, 0, ctx="run"), "failed")

        synth_rate = self._w("synth_rate.md", "429 too many requests\n")
        self.assertTrue(provider_refused(synth_rate, 0))
        big_synth_rate = self._w("big_synth_rate.md", "rate limit discussion " * 30 + "\n")
        self.assertFalse(provider_refused(big_synth_rate, 0))
        self.assertTrue(provider_refused(big_synth_rate, 1))

        mis = self._w("mis.md", "NOT INSTALLED: codex is not on PATH\n")
        self.assertEqual(misconfigured_line(mis), "NOT INSTALLED: codex is not on PATH")
        self.assertEqual(failure_kind(mis, 1), "misconfigured")
        self.assertIn("MISCONFIGURED", failure_phrase(mis, 1, 2))

        tmo = self._w("tmo.md", "DID NOT COMPLETE, codex was killed at the 900s timeout with no output.\n")
        self.assertEqual(failure_kind(tmo, 0), "timed-out")
        self.assertIn("raise CADRE_TIMEOUT", failure_phrase(tmo, 0, 900))
        self.assertNotIn("(rc=0)", failure_phrase(tmo, 0, 900))


class TestJsonExtractAndRecords(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cadre-test-rec-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_json_extract_handles_braces_in_strings_and_prose(self) -> None:
        reply = (
            "Here is my grading {note: ignore invalid}.\n\n"
            "```json\n"
            '{"verdict": "ok", "quote": "if (a) { return \\"}}\\"; }", "count": 2}\n'
            "```\n"
            "Done.\n"
        )
        obj = extract_json(reply)
        self.assertEqual(obj, {"verdict": "ok", "quote": 'if (a) { return "}}"; }', "count": 2})
        self.assertIsNotNone(extract_json_slice(reply))

    def test_records_meta_slots_manifest(self) -> None:
        self.assertEqual(SLOTS_SCHEMA_V, 2)
        self.assertEqual(json_escape('a\nb\\c"d'), 'ab\\\\c\\"d')

        mf = self.tmp / "run.meta"
        mf.write_text("tokens=02048\nbig=1234567890123456789\nbad=lots\nnote=first\nnote=second\n")
        self.assertEqual(meta_field(mf, "note"), "second")
        self.assertEqual(meta_num(mf, "tokens"), 2048)
        self.assertIsNone(meta_num(mf, "big"))
        self.assertIsNone(meta_num(mf, "bad"))

        log = self.tmp / "runs.jsonl"
        record_event(log, {"event": "seat", "seat": "codex\n", "secs": 12, "tokens": None})
        record_event(log, {"event": "panel", "wall_secs": 30})
        seats = read_events(log, event_type="seat")
        self.assertEqual(seats, [{"event": "seat", "seat": "codex", "secs": 12, "tokens": None}])
        self.assertEqual(len(read_events(log)), 2)

        slots_path = self.tmp / "slots.tsv"
        write_slots(slots_path, ["seat", "state", "schema"], [{"seat": "codex", "state": "ok", "schema": 2}])
        self.assertEqual(read_slots(slots_path), [{"seat": "codex", "state": "ok", "schema": "2"}])

        man = self.tmp / "manifest.txt"
        man.write_text("base: abc123\nrepo: /tmp/demo\n")
        self.assertEqual(parse_manifest(man), {"base": "abc123", "repo": "/tmp/demo"})


class TestPromptsAndGitOps(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cadre-test-git-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_render_review_prompt_literal_ampersand_and_backslash(self) -> None:
        tpl = self.tmp / "tpl.md"
        tpl.write_text("{{STACK_LINE}}{{SINCE_LINE}}base={{BASE}}\n{{TEST_PARAGRAPH}}\n{{TEST_RESULT}}\n")
        pre = self.tmp / "pre.txt"
        pre.write_text("pre & \\1 ok\n")
        rendered = render_review_prompt(
            tpl,
            "abc123",
            self.tmp,
            stack="Next.js & Postgres \\ Prisma",
            test_cmd="npm run build && npm test",
            prerun_file=pre,
            since="def456",
        )
        self.assertIn("Next.js & Postgres \\ Prisma", rendered)
        self.assertIn("npm run build && npm test", rendered)
        self.assertIn("git diff def456..HEAD", rendered)
        self.assertIn("pre & \\1 ok", rendered)
        self.assertNotIn("{{STACK_LINE}}", rendered)
        self.assertNotIn("{{TEST_PARAGRAPH}}", rendered)

    def test_detect_test_cmd_and_run_prerun(self) -> None:
        (self.tmp / "package.json").write_text('{"devDependencies":{"vitest":"1.0"}}')
        self.assertEqual(detect_test_cmd(self.tmp, override=None), "npx vitest run <path-to-test-file>")

        tpl_dir = self.tmp / "tpl"
        work_dir = self.tmp / "work"
        tpl_dir.mkdir()
        work_dir.mkdir()
        out = self.tmp / "prerun.md"
        rc = run_prerun(
            tpl_dir,
            work_dir,
            "echo ok-$CADRE_HOME",
            out,
            scrubbed_env_map=scrubbed_env({"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "CADRE_HOME": "/secret"}),
        )
        self.assertEqual(rc, 0)
        text = out.read_text()
        self.assertIn("ok-", text)
        self.assertNotIn("/secret", text)

        with self.assertRaises(UsageError):
            run_prerun(
                tpl_dir,
                work_dir,
                "cadre-definitely-nonexistent-cmd-xyz",
                out,
                scrubbed_env_map=scrubbed_env({"PATH": os.environ.get("PATH", "/usr/bin:/bin")}),
            )

    def test_secrets_preflight(self) -> None:
        tree = self.tmp / "tree"
        tree.mkdir()
        (tree / ".env.example").write_text("FOO=bar\n")
        (tree / ".npmrc").write_text("package-lock=false\n//reg/:_authToken=${NPM_TOKEN}\n")
        (tree / "credentials").mkdir()  # directory named credentials is allowed
        secrets_preflight(tree)

        (tree / ".npmrc").write_text("//reg/:_authToken=ghp_literal_secret\n")
        with self.assertRaises(SecretsRefusalError) as ctx:
            secrets_preflight(tree)
        self.assertEqual(ctx.exception.exit_code, 3)

        (tree / ".npmrc").unlink()
        (tree / ".env.local").write_text("SECRET=1\n")
        with self.assertRaises(SecretsRefusalError):
            secrets_preflight(tree)
        secrets_preflight(tree, allow_secrets=True)

    def test_diff_and_target_checkouts_and_language(self) -> None:
        self.assertEqual(lang_of_path("src/app.tsx"), "typescript")
        self.assertEqual(lang_of_path("README.md"), "")

        repo = self.tmp / "repo"
        repo.mkdir()
        run_git(repo, ["init", "-q"], check=True)
        run_git(repo, ["config", "user.name", "t"], check=True)
        run_git(repo, ["config", "user.email", "t@t"], check=True)
        (repo / ".env").write_text("OLD_SECRET=1\n")
        run_git(repo, ["add", "-A"], check=True)
        run_git(repo, ["commit", "-q", "-m", "secret"], check=True)
        (repo / ".env").unlink()
        (repo / "main.py").write_text("print(1)\n")
        run_git(repo, ["add", "-A"], check=True)
        run_git(repo, ["commit", "-q", "-m", "base"], check=True)
        base_sha = run_git(repo, ["rev-parse", "HEAD"], check=True).stdout.strip()

        (repo / "main.py").write_text("print(2)\n")
        (repo / "notes.md").write_text("doc\n")
        (repo / "new file.py").write_text("x = 1\n")

        work = self.tmp / "work"
        chk = build_diff_checkout(repo, base_sha, work)
        try:
            self.assertEqual(detect_language(chk.template, chk.base, "HEAD"), "python")
            self.assertEqual(chk.untracked_count, 2)
            self.assertIn("new file.py", changed_files(chk.template, chk.base, "HEAD"))
            # Origin remote removed and old .env commit unreachable.
            self.assertEqual(run_git(chk.template, ["remote"]).stdout.strip(), "")
            log = run_git(chk.template, ["log", "--all", "--", ".env"]).stdout.strip()
            self.assertEqual(log, "")
            # Source repo temp refs cleaned.
            refs = run_git(repo, ["for-each-ref", "refs/cadre/"]).stdout.strip()
            self.assertEqual(refs, "")
        finally:
            shutil.rmtree(chk.workdir, ignore_errors=True)

        # Plain target checkout with multiple gitignored files (including space in name).
        plain = self.tmp / "plain"
        plain.mkdir()
        (plain / ".gitignore").write_text("*.secret\n")
        (plain / "keep.py").write_text("ok = True\n")
        (plain / "one.secret").write_text("a\n")
        (plain / "two space.secret").write_text("b\n")
        tchk = build_target_checkout(plain, work)
        try:
            self.assertEqual(tchk.source_kind, "plain")
            self.assertEqual(tchk.excluded_ignored, 2)
            self.assertFalse((tchk.template / "one.secret").exists())
            self.assertFalse((tchk.template / "two space.secret").exists())
            self.assertTrue((tchk.template / "keep.py").exists())
        finally:
            shutil.rmtree(tchk.workdir, ignore_errors=True)


class TestAgentCore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cadre-test-agent-"))
        self.home = self.tmp / "home"
        self.work = self.tmp / "work"
        self.agents_d = self.tmp / "agents.d"
        for d in (self.home, self.work, self.agents_d):
            d.mkdir(parents=True, exist_ok=True)
        self.cenv = CadreEnv(
            root=ROOT,
            home=self.home,
            work=self.work,
            agents_d=self.agents_d,
            prompt_file=None,
            lock_file=ROOT / "cadre.lock.json",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_scrubbed_env_dynamic_allowlist(self) -> None:
        cleaned = scrubbed_env(
            {
                "PATH": "/usr/bin",
                "CADRE_HOME": "/secret",
                "CADRE_FUTURE_SECRET_KEY": "nope",
                "CADRE_TIMEOUT": "120",
                "CADRE_OLLAMA_URL": "http://127.0.0.1:11434",
                "CADRE_PI_THINKING": "high",
            }
        )
        self.assertNotIn("CADRE_HOME", cleaned)
        self.assertNotIn("CADRE_FUTURE_SECRET_KEY", cleaned)
        self.assertEqual(cleaned["CADRE_TIMEOUT"], "120")
        self.assertEqual(cleaned["CADRE_OLLAMA_URL"], "http://127.0.0.1:11434")
        self.assertEqual(cleaned["CADRE_PI_THINKING"], "high")

    def test_capability_block_and_window_dead_caches(self) -> None:
        self.assertTrue(prompt_is_security_audit("Please run a security audit on this repo"))
        self.assertFalse(prompt_is_security_audit("Check correctness, performance, and security."))

        agy_info = AdapterInfo(
            spec="agy",
            agent="agy",
            exists=True,
            installed=True,
            binary="agy",
            promptless=False,
            nomodel=False,
            has_alive_probe=False,
            cannot=("prompt:security-audit",),
            files=(),
        )
        blk = capability_block("agy", "reviewer", info=agy_info, prompt="Audit this codebase for bugs")
        self.assertIsNotNone(blk)
        assert blk is not None
        self.assertEqual(blk[0], "prompt:security-audit")
        self.assertIsNone(capability_block("agy", "synth", info=agy_info, prompt="Audit this codebase"))

        cblk = capability_block("opencode:cerebras/qwen3", "reviewer")
        self.assertIsNotNone(cblk)
        assert cblk is not None
        self.assertEqual(cblk[0], "role:reviewer")

        refusal = self.tmp / "refusal.txt"
        refusal.write_text("usage window resets at 2099-01-01T00:00:00Z\n")
        iso = window_record(self.cenv, "muse:free", refusal, now=1700000000)
        self.assertEqual(iso, "2099-01-01T00:00:00Z")
        self.assertEqual(window_closed_until(self.cenv, "muse:free", now=1700000000), 4070908800)
        self.assertIsNone(window_closed_until(self.cenv, "muse:free", now=4070908801))

        dead_record(self.cenv, "ollama:missing", "404 model not found", ttl=3600, now=1000)
        self.assertEqual(dead_cached(self.cenv, "ollama:missing", now=2000), (4600, "404 model not found"))
        self.assertIsNone(dead_cached(self.cenv, "ollama:missing", now=5000))

        self.assertEqual([retry_wait(1), retry_wait(2), retry_wait(4), retry_wait(5)], [60, 120, 480, 600])

    def test_dispatch_retries_window_budget_and_meta(self) -> None:
        count_file = self.tmp / "calls"
        (self.agents_d / "mockflaky.sh").write_text(
            f"""
run_mockflaky() {{
  local n=0
  [ -f '{count_file}' ] && n=$(cat '{count_file}')
  n=$((n + 1))
  echo "$n" > '{count_file}'
  if [ "$n" -eq 1 ]; then
    echo "429 Too Many Requests"
    return 1
  fi
  echo "1. **blocking** - found bug"
  echo "Verdict: blocking"
  cadre_state ok "mock note"
  return 0
}}
""",
            encoding="utf-8",
        )
        (self.agents_d / "mockwin.sh").write_text(
            """
run_mockwin() {
  echo "You've hit your session limit · resets at 2099-01-01T00:00:00Z"
  return 1
}
""",
            encoding="utf-8",
        )
        (self.agents_d / "mockbudget.sh").write_text(
            """
run_mockbudget() {
  echo "You've hit your monthly spend limit"
  return 1
}
""",
            encoding="utf-8",
        )

        prompt = self.tmp / "prompt.txt"
        prompt.write_text("review\n")
        sleeps: list[float] = []

        res = dispatch(
            self.cenv,
            "mockflaky",
            prompt,
            self.tmp / "flaky.md",
            max_retries=3,
            retry_base=5,
            sleep_fn=sleeps.append,
        )
        self.assertEqual(res.state, "ok")
        self.assertEqual(res.attempts, 2)
        self.assertEqual(sleeps, [5])
        self.assertIsNotNone(res.meta_path)
        assert res.meta_path is not None
        self.assertEqual(meta_field(res.meta_path, "note"), "mock note")

        wres = dispatch(
            self.cenv,
            "mockwin",
            prompt,
            self.tmp / "win.md",
            max_retries=3,
            sleep_fn=sleeps.append,
        )
        self.assertEqual(wres.state, "failed")
        self.assertEqual(wres.attempts, 1)
        self.assertEqual(wres.refusal, "window")
        self.assertEqual(wres.window_until_iso, "2099-01-01T00:00:00Z")
        self.assertEqual(window_closed_until(self.cenv, "mockwin", now=1700000000), 4070908800)

        bres = dispatch(
            self.cenv,
            "mockbudget",
            prompt,
            self.tmp / "budget.md",
            max_retries=3,
            sleep_fn=sleeps.append,
        )
        self.assertEqual(bres.state, "failed")
        self.assertEqual(bres.attempts, 1)
        self.assertEqual(bres.refusal, "budget")


if __name__ == "__main__":
    unittest.main()
