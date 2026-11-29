"""Tests for `bin/agentcall --inspect`, `$prompt_file` transport, and hardened adapter exit codes."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))

from cadre.core.agent import inspect_adapters
from cadre.core.paths import CadreEnv


def _make_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class TestAgentcallInspectAndPromptFile(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cadre-test-ac-"))
        self.home = self.tmp / "home"
        self.work = self.tmp / "work"
        self.agents_d = self.tmp / "agents.d"
        self.fake_bin = self.tmp / "bin"
        for d in (self.home, self.work, self.agents_d, self.fake_bin):
            d.mkdir(parents=True, exist_ok=True)
        self.cadre_env = CadreEnv(
            root=ROOT,
            home=self.home,
            work=self.work,
            agents_d=self.agents_d,
            prompt_file=None,
            lock_file=ROOT / "cadre.lock.json",
        )

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_inspect_all_shipped_adapters(self) -> None:
        info = inspect_adapters(self.cadre_env)
        self.assertIn("claude", info)
        self.assertIn("claudecr", info)
        self.assertIn("coderabbit", info)
        self.assertIn("dsh", info)
        self.assertIn("ollama", info)
        self.assertIn("pireview", info)

        self.assertTrue(info["claudecr"].promptless)
        self.assertIn("role:synth", info["claudecr"].cannot)
        self.assertTrue(info["coderabbit"].promptless)
        self.assertTrue(info["coderabbit"].nomodel)
        self.assertTrue(info["dsh"].nomodel)
        self.assertTrue(info["ollama"].has_alive_probe)
        self.assertEqual(len(info["pireview"].files), 5)

    def test_inspect_named_specs_model_aware_and_deduped(self) -> None:
        info = inspect_adapters(
            self.cadre_env,
            ["ollama:host/m", "ollama", "unknown:x", "ollama"],
        )
        self.assertEqual(set(info.keys()), {"ollama:host/m", "ollama", "unknown:x"})
        self.assertEqual(info["ollama:host/m"].binary, "curl")
        self.assertEqual(info["ollama"].binary, "cadre-ollama-no-host-configured")
        self.assertFalse(info["unknown:x"].exists)
        self.assertEqual(info["unknown:x"].files, ())

    def test_inspect_same_user_dir_does_not_duplicate_files(self) -> None:
        same_env = CadreEnv(
            root=ROOT,
            home=self.home,
            work=self.work,
            agents_d=ROOT / "agents.d",
            prompt_file=None,
            lock_file=ROOT / "cadre.lock.json",
        )
        info = inspect_adapters(same_env, ["claude", "pireview"])
        self.assertEqual(len(info["claude"].files), 1)
        self.assertEqual(len(info["pireview"].files), 5)

    def test_prompt_file_prevents_sigpipe_on_large_prompt_fast_fail(self) -> None:
        # Simulate a CLI that exits 42 immediately without reading stdin, fed a 256KB prompt.
        _make_executable(self.fake_bin / "claude", "#!/usr/bin/env bash\necho 'auth error'\nexit 42\n")
        env = dict(os.environ)
        env["PATH"] = f"{self.fake_bin}:{env.get('PATH', '/usr/bin:/bin')}"
        env["CADRE_HOME"] = str(self.home)
        env["CADRE_AGENTS_D"] = str(self.agents_d)

        big_prompt = "X" * (256 * 1024)
        proc = subprocess.run(
            [str(ROOT / "bin" / "agentcall"), "claude", "-d", str(self.work), "-m", "ro"],
            input=big_prompt,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 42, f"expected real exit 42 (not SIGPIPE 141), got {proc.returncode}")
        self.assertIn("auth error", proc.stdout)

    def test_hardened_adapters_propagate_timeout_and_error_exit_codes(self) -> None:
        # Verify muse, coderabbit, grok, cursor, qwen propagate rc=124 (timeout) instead of 0.
        _make_executable(self.fake_bin / "muse", "#!/usr/bin/env bash\nexit 124\n")
        _make_executable(self.fake_bin / "coderabbit", "#!/usr/bin/env bash\necho 'plain stderr crash'\nexit 124\n")
        _make_executable(self.fake_bin / "grok", "#!/usr/bin/env bash\nexit 124\n")
        _make_executable(self.fake_bin / "agent", "#!/usr/bin/env bash\nexit 124\n")
        _make_executable(self.fake_bin / "qwen", "#!/usr/bin/env bash\nexit 124\n")

        env = dict(os.environ)
        env["PATH"] = f"{self.fake_bin}:{env.get('PATH', '/usr/bin:/bin')}"
        env["CADRE_HOME"] = str(self.home)
        env["CADRE_AGENTS_D"] = str(self.agents_d)

        for adapter in ("muse", "coderabbit", "grok", "cursor", "qwen"):
            with self.subTest(adapter=adapter):
                proc = subprocess.run(
                    [str(ROOT / "bin" / "agentcall"), adapter, "-d", str(self.work), "-m", "ro"],
                    input="review this diff\n",
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 124, f"{adapter} dropped rc=124: stdout={proc.stdout!r}")
                if adapter == "coderabbit":
                    self.assertIn("DID NOT RUN", proc.stdout)
                    self.assertIn("plain stderr crash", proc.stdout)

    def test_muse_help_dump_exits_nonzero(self) -> None:
        _make_executable(
            self.fake_bin / "muse",
            "#!/usr/bin/env bash\necho 'Usage: muse exec [options]'\nexit 0\n",
        )
        env = dict(os.environ)
        env["PATH"] = f"{self.fake_bin}:{env.get('PATH', '/usr/bin:/bin')}"
        env["CADRE_HOME"] = str(self.home)
        env["CADRE_AGENTS_D"] = str(self.agents_d)

        proc = subprocess.run(
            [str(ROOT / "bin" / "agentcall"), "muse", "-d", str(self.work), "-m", "ro"],
            input="hello\n",
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("DID NOT RUN, CLI dumped help text", proc.stdout)


if __name__ == "__main__":
    unittest.main()
