"""verified.py — pr-open's `## Verified` section (issue #100): `run` fills the block from a real command,
`check` refuses a bare claim and a stale recorded head, reusing evidence_check.py's evidence-shape checks.
Stdlib unittest; the env-key tests point kb/kit_profile at a mktemp store, never the live one.
Run: make -C .claude/context-db test."""
from __future__ import annotations
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
BIN = KIT / "context-db" / "bin"
SKILL = KIT / "skills" / "pr-open"
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(SKILL))

import kb  # noqa: E402
import kit_profile  # noqa: E402
import verified as v  # noqa: E402


# ── run: bound_tail / strip_ansi ────────────────────────────────────────────────────────────
class BoundTail(unittest.TestCase):
    def test_strips_ansi_colour_codes(self):
        self.assertEqual(v.strip_ansi("\x1b[32mgreen\x1b[0m\n"), "green\n")

    def test_keeps_short_output_whole(self):
        self.assertEqual(v.bound_tail("a\nb\nc\n"), "a\nb\nc")

    def test_bounds_to_the_last_15_lines(self):
        text = "\n".join(f"line{i}" for i in range(1, 21))  # 20 lines
        out = v.bound_tail(text)
        self.assertEqual(out.splitlines(), [f"line{i}" for i in range(6, 21)])  # last 15

    def test_bounds_to_1200_bytes_even_under_15_lines(self):
        text = "\n".join("x" * 200 for _ in range(10))  # 10 lines, 2000+ bytes
        out = v.bound_tail(text)
        self.assertLessEqual(len(out.encode("utf-8")), v.MAX_BYTES)

    def test_ansi_stripped_before_the_line_and_byte_bound(self):
        text = "\x1b[31m" + ("x" * 300 + "\n") * 10
        out = v.bound_tail(text)
        self.assertNotIn("\x1b", out)
        self.assertLessEqual(len(out.encode("utf-8")), v.MAX_BYTES)


# ── run: run_cmd ─────────────────────────────────────────────────────────────────────────────
class RunCmd(unittest.TestCase):
    def test_success_tail_and_exit_0(self):
        r = v.run_cmd(str(KIT), "printf 'alpha\\nbeta\\n'", timeout=5)
        self.assertEqual(r["exit"], 0)
        self.assertEqual(r["tail"], "alpha\nbeta")
        self.assertTrue(r["head"])  # a real sha from this checkout

    def test_failure_exit_is_reported_not_hidden(self):
        r = v.run_cmd(str(KIT), "echo boom; exit 7", timeout=5)
        self.assertEqual(r["exit"], 7)
        self.assertEqual(r["tail"], "boom")

    def test_timeout_reports_the_sentinel_not_a_number(self):
        r = v.run_cmd(str(KIT), "sleep 5", timeout=1)
        self.assertEqual(r["exit"], "timeout")

    def test_render_block_shape(self):
        r = {"command": "make test", "head": "abc1234de", "exit": 0, "tail": "ok"}
        block = v.render_block(r, 300)
        self.assertIn("Command: `make test` (timeout 300s)", block)
        self.assertIn("Head: `abc1234de`", block)
        self.assertIn("Exit: `0`", block)
        self.assertIn("```\nok\n```", block)

    def test_fence_for_picks_a_fence_longer_than_the_longest_run(self):
        self.assertEqual(v.fence_for("plain output"), "```")
        self.assertEqual(v.fence_for("a ``` line in the middle"), "````")
        self.assertEqual(v.fence_for("````already fenced````"), "`````")

    def test_render_block_tail_with_backticks_round_trips(self):
        r = {"command": "make test", "head": "abc1234de", "exit": 0,
             "tail": "before\n```\nnested fence\n```\nafter"}
        block = v.render_block(r, 300)
        # the chosen fence is longer than the ``` run in the tail, so it isn't closed early
        start, section = v.verified_section(f"## Verified\n{block}\n")
        self.assertEqual(v.bare_claims(start, section), [])


class RunCli(unittest.TestCase):
    def _run(self, *args):
        r = subprocess.run([sys.executable, str(SKILL / "verified.py"), "run", *args],
                            capture_output=True, text=True)
        return r.returncode, r.stdout, r.stderr

    def test_cli_prints_the_block(self):
        rc, out, err = self._run("--repo-dir", str(KIT), "--cmd", "echo hi", "--timeout", "5")
        self.assertEqual(rc, 0)
        self.assertIn("Exit: `0`", out)
        self.assertIn("hi", out)
        self.assertEqual(err, "")


# ── check: bare claim ────────────────────────────────────────────────────────────────────────
class CheckBareClaim(unittest.TestCase):
    def test_no_verified_section_passes(self):
        body = "## What\nstuff\n"
        self.assertIsNone(v.verified_section(body))

    def test_eval_near_miss_tests_pass_with_no_output_is_refused(self):
        body = "## Verified\ntests pass\n\n## Machines\nnothing\n"
        start, section = v.verified_section(body)
        bad = v.bare_claims(start, section)
        self.assertEqual([c for _, c in bad], ["tests pass"])

    def test_cited_commands_list_passes(self):
        body = "## Verified\n- `pytest -q` → `12 passed`\n- `ruff check .` → `All checks passed!`\n"
        start, section = v.verified_section(body)
        self.assertEqual(v.bare_claims(start, section), [])

    def test_not_verified_locally_passes(self):
        body = "## Verified\nNot verified locally: no network access here\n"
        start, section = v.verified_section(body)
        self.assertEqual(v.bare_claims(start, section), [])

    def test_structured_run_block_with_output_passes(self):
        body = ("## Verified\nCommand: `make test` (timeout 300s)\nHead: `abc1234de`\nExit: `0`\n\n"
                 "```\nall good\n```\n")
        start, section = v.verified_section(body)
        self.assertEqual(v.bare_claims(start, section), [])

    def test_structured_run_block_with_empty_tail_is_bare(self):
        body = "## Verified\nCommand: `make test`\nExit: `0`\n\n```\n```\n"
        start, section = v.verified_section(body)
        bad = v.bare_claims(start, section)
        self.assertTrue(bad)
        self.assertIn("no pasted output", bad[0][1])

    def test_rendered_empty_tail_is_bare(self):
        """A block as render_block writes it with an empty tail (a blank line inside the fence) is bare —
        the fence itself must never count as output."""
        body = "## Verified\nCommand: `make test`\nExit: `0`\n\n```\n\n```\n"
        start, section = v.verified_section(body)
        bad = v.bare_claims(start, section)
        self.assertTrue(bad)
        self.assertIn("no pasted output", bad[0][1])

    def test_mixed_list_names_only_the_bare_line(self):
        body = "## Verified\n- `pytest -q` → `12 passed`\n- it works trust me\n"
        start, section = v.verified_section(body)
        bad = v.bare_claims(start, section)
        self.assertEqual([c for _, c in bad], ["it works trust me"])

    def test_cited_commands_body_ending_with_the_footer_passes(self):
        # ## Verified is the body's last heading — the footer must not land inside the section.
        body = "## Verified\n- `pytest -q` → `12 passed`\n\nsession `widget-session`\n"
        start, section = v.verified_section(body)
        self.assertEqual(v.bare_claims(start, section), [])
        self.assertNotIn("session", section)

    def test_cited_commands_body_with_diagram_marker_then_footer_passes(self):
        body = ("## Verified\n- `pytest -q` → `12 passed`\n\n"
                "<!-- diagram-plan: facets=skills dominant=skills -->\nsession `widget-session`\n")
        start, section = v.verified_section(body)
        self.assertEqual(v.bare_claims(start, section), [])
        self.assertNotIn("session", section)
        self.assertNotIn("diagram-plan", section)

    def test_heading_inside_a_fenced_tail_does_not_end_the_section_early(self):
        body = ("## Verified\nCommand: `make test`\nHead: `abc1234de`\nExit: `0`\n\n"
                 "````\n## not a heading\nsession `not-a-footer`\n````\n\nsession `widget-session`\n")
        start, section = v.verified_section(body)
        self.assertEqual(v.bare_claims(start, section), [])
        self.assertIn("## not a heading", section)
        self.assertNotIn("session `widget-session`", section)


class CheckCli(unittest.TestCase):
    def _run(self, path, *args):
        r = subprocess.run([sys.executable, str(SKILL / "verified.py"), "check", path, *args],
                            capture_output=True, text=True)
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    def _write(self, text: str) -> str:
        f = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False)
        f.write(text)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_exit_3_on_a_bare_claim(self):
        path = self._write("## Verified\ntests pass\n")
        rc, out, err = self._run(path)
        self.assertEqual(rc, 3)
        self.assertIn("tests pass", err)

    def test_exit_0_on_cited_commands(self):
        path = self._write("## Verified\n- `pytest -q` → `ok`\n")
        rc, out, err = self._run(path)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")

    # ── #794: a bare claim is refused in every shape ──
    BLOCK = "Command: `make test`\nHead: `abc1234de`\nExit: `{x}`\n\n```\nok\n```\n"

    def test_dw1_claim_with_an_issue_ref_inside_is_still_bare(self):
        rc, out, err = self._run(self._write("## Verified\n- tests pass for #790\n"))
        self.assertEqual(rc, 3)
        self.assertIn("tests pass for #790", err)

    def test_dw1_not_verified_line_exempts_only_itself(self):
        rc, out, err = self._run(self._write("## Verified\nNot verified locally: no network\n- all tests pass\n"))
        self.assertEqual(rc, 3)
        self.assertIn("all tests pass", err)
        self.assertNotIn("no network", err)

    def test_dw1_block_exempts_only_its_own_lines(self):
        rc, out, err = self._run(self._write("## Verified\n" + self.BLOCK.format(x=0) + "\n- everything else is fine\n"))
        self.assertEqual(rc, 3)
        self.assertIn("everything else is fine", err)

    def test_dw2_near_miss_heading_is_refused_and_named(self):
        rc, out, err = self._run(self._write("## Verified how\n- tests pass\n"))
        self.assertEqual(rc, 3)
        self.assertIn("## Verified how", err)

    def test_dw3_cmd_output_and_claim_url_lines_pass(self):
        rc, out, err = self._run(self._write(
            "## Verified\n- `pytest -q` → `12 passed`\n- builds · https://example.com/run/1\n"))
        self.assertEqual((rc, err), (0, ""))

    def test_dw4_failed_exit_needs_allow_failed(self):
        for x in ("1", "timeout"):
            path = self._write("## Verified\n" + self.BLOCK.format(x=x))
            rc, out, err = self._run(path)
            self.assertEqual(rc, 3)
            self.assertIn(f"FAILED EXIT {x}", out)
            rc, out, err = self._run(path, "--allow-failed")
            self.assertEqual(rc, 0)

    def test_dw4_exit_0_passes(self):
        rc, out, err = self._run(self._write("## Verified\n" + self.BLOCK.format(x=0)))
        self.assertEqual(rc, 0)

    def _bad(self, body, needle, rc=3):
        r, out, err = self._run(self._write(body))
        self.assertEqual(r, rc, (out, err))
        if needle:
            self.assertIn(needle, out + err)

    def test_794_lookalike_block_lines_are_judged_as_claims(self):
        ok = self.BLOCK.format(x=0)
        for line in ("Head: all other suites pass", "Exit: everything else passes", "Command: and lint, all green"):
            self._bad("## Verified\n" + ok + line + "\n", line.split(": ", 1)[1])

    def test_794_exit_with_trailing_prose_is_a_failed_exit(self):
        for ex in ("`1` — flaky, rerun green", "`exit 1`", "1 but fine"):
            body = "## Verified\nCommand: `make test`\nExit: " + ex + "\n\n```\nok\n```\n"
            path = self._write(body)
            r, out, err = self._run(path)
            self.assertEqual(r, 3, ex)
            self.assertIn("FAILED EXIT", out)
            r, out, err = self._run(path, "--allow-failed")
            self.assertNotIn("FAILED EXIT", out)

    def test_794_second_fence_unclosed_fence_and_second_empty_block_are_refused(self):
        ok = self.BLOCK.format(x=0)
        self._bad("## Verified\n" + ok + "\n```\nall tests pass\n```\n", "all tests pass")
        self._bad("## Verified\n" + ok + "\n```\n- all tests pass\n", "all tests pass")
        self._bad("## Verified\n" + ok + "\n" + self.BLOCK.format(x=0).replace("ok\n", "\n"), "no pasted output")

    def test_794_paren_between_cmd_and_arrow_and_head_line_pass(self):
        self._bad("## Verified\n- `make ci` (on 35c30b2, `main` merged in) → `Ran 3542 tests`\n"
                  "Head: 35c30b2\nHead: `35c30b2de1`.\n", None, rc=0)
        self._bad("## Verified\nHead `35c30b2`.\n", "Head `35c30b2`.")

    def _stub_gh(self, sha):
        fake_bin = tempfile.mkdtemp()
        gh_path = Path(fake_bin) / "gh"
        gh_path.write_text(f"#!/bin/sh\necho {sha}\n")
        gh_path.chmod(0o755)
        env = dict(os.environ)
        env["PATH"] = f"{fake_bin}{os.pathsep}{env.get('PATH', '')}"
        return env

    def test_794_bare_head_line_is_compared_with_the_pr_head(self):
        for spelling in ("Head: 1234567abc", "Head: `1234567abc`.", "Head: 1234567abc."):
            path = self._write("## Verified\n" + spelling + "\n- `pytest -q` → `ok`\n")
            r = subprocess.run([sys.executable, str(SKILL / "verified.py"), "check", path, "--pr", "a/b", "1"],
                               capture_output=True, text=True, env=self._stub_gh("deadbeef99" * 4))
            self.assertEqual(r.returncode, 3, spelling)
            self.assertIn("STALE 1234567ab → deadbeef9", r.stdout)
            r = subprocess.run([sys.executable, str(SKILL / "verified.py"), "check", path, "--pr", "a/b", "1"],
                               capture_output=True, text=True, env=self._stub_gh("1234567abc" * 4))
            self.assertEqual(r.returncode, 0, spelling)

    def test_794_unreadable_head_line_with_pr_is_named(self):
        path = self._write("## Verified\nHead: `1234567abc` (the worktree)\n- `pytest -q` → `ok`\n")
        r = subprocess.run([sys.executable, str(SKILL / "verified.py"), "check", path, "--pr", "a/b", "1"],
                           capture_output=True, text=True, env=self._stub_gh("1234567abc" * 4))
        self.assertEqual(r.returncode, 3)
        self.assertIn("unreadable Head line", r.stderr)

    def test_794_run_block_for_a_command_with_a_backtick_passes_check(self):
        r = v.run_cmd(str(KIT), "echo `echo hi`", timeout=5)
        body = "## Verified\n" + v.render_block(r, 5) + "\n"
        rc, out, err = self._run(self._write(body))
        self.assertEqual((rc, err), (0, ""), out)

    def test_stale_head_via_a_stubbed_gh_on_path(self):
        path = self._write("## Verified\nCommand: `make test`\nHead: `abc1234de`\nExit: `0`\n\n```\nok\n```\n")
        fake_bin = tempfile.mkdtemp()
        gh_path = Path(fake_bin) / "gh"
        gh_path.write_text("#!/bin/sh\necho deadbeef99999999999999999999999999999999\n")
        gh_path.chmod(0o755)
        env = dict(os.environ)
        env["PATH"] = f"{fake_bin}{os.pathsep}{env.get('PATH', '')}"
        r = subprocess.run([sys.executable, str(SKILL / "verified.py"), "check", path,
                            "--pr", "acme/widgets", "12"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 3)
        self.assertIn("STALE abc1234de → deadbeef9", r.stdout)

    def test_matching_head_is_not_stale(self):
        path = self._write("## Verified\nCommand: `make test`\nHead: `abc1234de`\nExit: `0`\n\n```\nok\n```\n")
        fake_bin = tempfile.mkdtemp()
        gh_path = Path(fake_bin) / "gh"
        gh_path.write_text("#!/bin/sh\necho abc1234de00000000000000000000000000\n")
        gh_path.chmod(0o755)
        env = dict(os.environ)
        env["PATH"] = f"{fake_bin}{os.pathsep}{env.get('PATH', '')}"
        r = subprocess.run([sys.executable, str(SKILL / "verified.py"), "check", path,
                            "--pr", "acme/widgets", "12"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0)
        self.assertNotIn("STALE", r.stdout)


# ── env key: verify.repos.<owner/repo>.cmd / .timeout ───────────────────────────────────────
class EnvKey(unittest.TestCase):
    """Points kb/kit_profile at a throw-away store (never .context/, per the worker brief's hard rules)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = Path(self.tmp.name) / "reference" / "env"
        self._saved = (kb.ENV, kb.CTX, kb.ROOT, kit_profile.ENV_DIR)
        kb.ENV = self.env
        kb.CTX = Path(self.tmp.name)
        kb.ROOT = Path(self.tmp.name).parent
        kit_profile.ENV_DIR = self.env
        kb.init_blank()
        kit_profile.env_config.cache_clear()
        kit_profile.load.cache_clear()

    def tearDown(self):
        kb.ENV, kb.CTX, kb.ROOT, kit_profile.ENV_DIR = self._saved
        kit_profile.env_config.cache_clear()
        kit_profile.load.cache_clear()
        self.tmp.cleanup()

    def cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = kb.main(["kb.py", *args]) or 0
            except SystemExit as e:
                rc = e.code if isinstance(e.code, int) else 1
        return rc, out.getvalue(), err.getvalue()

    def test_absent_is_a_valid_empty_map(self):
        self.assertEqual(kit_profile.get("verify.repos", {}), {})

    def test_present_round_trips_cmd_and_timeout(self):
        slug = "acme/widgets"
        rc, _out, err = self.cli("config-set", "verify", f'{{"repos": {{"{slug}": {{"cmd": "make test", "timeout": 120}}}}}}')
        self.assertEqual(rc, 0, err)
        kit_profile.env_config.cache_clear()
        kit_profile.load.cache_clear()
        repos = kit_profile.get("verify.repos", {})
        self.assertEqual(repos[slug]["cmd"], "make test")
        self.assertEqual(repos[slug]["timeout"], 120)

    def test_blank_store_satisfies_kit_verify_config_key_drift(self):
        self.assertEqual(kb.config_key_drift(), [])


if __name__ == "__main__":
    unittest.main()
