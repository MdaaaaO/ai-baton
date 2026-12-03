"""pr_body_check.py: the one PR-body check — footer last, a Closes/Refs line on a GitHub tracker, the
operator/verified/length checks, and with --pr the diagram marker, a label and the recorded Head.
Stdlib unittest; `gh` is a stub on PATH, never the network. Run: make -C context-db test."""
from __future__ import annotations
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SCRIPT = KIT / "skills" / "pr-open" / "pr_body_check.py"

HEAD = "abc1234de"
GOOD = f"""Closes #803

## Diagrams

SKIP, no diagram needed.

<!-- diagram-plan: facets=service dominant=service intent=feature where=service,runs=service -->

## For the operator

Can now: Nothing.
Do differently: Nothing.
Check with: Nothing.
Not covered: Nothing.

## Verified

Head: `{HEAD}`
- `make ci` → `Ran 10 tests OK`

session `kit-test`
"""

# A stub `gh`: answers by the arguments it is given, labels and head from the environment.
STUB = """#!/bin/sh
all="$*"
case "$all" in
  *"/files"*) printf 'a.py\\t3\\n' ;;
  *"labels: ["*) printf '{"labels": [%s], "body": "%s"}\\n' "$STUB_LABEL_JSON" "$STUB_BODY" ;;
  *"| length"*) [ -n "$STUB_FAIL_LABELS" ] && { echo "gh: HTTP 404" >&2; exit 1; }; printf '%s\\n' "$STUB_LABELS" ;;
  *".head.sha"*) printf '%s\\n' "$STUB_HEAD" ;;
  *) echo "stub gh: unexpected $all" >&2; exit 9 ;;
esac
"""


class PrBodyCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        gh = self.bin / "gh"
        gh.write_text(STUB)
        gh.chmod(0o755)

    def run_check(self, body, *extra, head=HEAD + "00000000000000000000000000000", labels="1", fail_labels=""):
        f = self.tmp / "body.md"
        f.write_text(body, encoding="utf-8")
        env = dict(os.environ)
        env["PATH"] = f"{self.bin}{os.pathsep}{env.get('PATH', '')}"
        env.update(STUB_FAIL_LABELS=fail_labels, STUB_HEAD=head, STUB_LABELS=labels,
                   STUB_LABEL_JSON='"enhancement"' if labels != "0" else "",
                   STUB_BODY=body.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n"))
        env.pop("XDG_RUNTIME_DIR", None)
        return subprocess.run([sys.executable, str(SCRIPT), str(f), "--tracker-kind", "github", "--footer", "session `kit-test`", *extra],
                              capture_output=True, text=True, env=env)

    def test_a_clean_body_exits_0(self):
        r = self.run_check(GOOD)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK FOOTER", r.stdout)
        self.assertIn("LENGTH: ok", r.stdout)

    def test_dw1_footer_not_last_exits_3_and_names_the_rule(self):
        r = self.run_check(GOOD + "\nExtra trailing line.\n")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("FOOTER:", r.stdout)

    def test_footer_followed_by_only_a_comment_is_last(self):
        r = self.run_check(GOOD + "\n<!-- a marker -->\n")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_dw1_no_closes_or_refs_on_github_exits_3_and_names_the_rule(self):
        r = self.run_check(GOOD.replace("Closes #803\n", "Overview.\n"))
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("CLOSES:", r.stdout)

    def test_refs_line_passes_and_other_tracker_needs_none(self):
        self.assertEqual(self.run_check(GOOD.replace("Closes #803", "Refs #803")).returncode, 0)
        f = self.tmp / "b.md"
        f.write_text(GOOD.replace("Closes #803\n", "Overview.\n"))
        r = subprocess.run([sys.executable, str(SCRIPT), str(f), "--tracker-kind", "jira", "--footer", "session `kit-test`"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_missing_file_and_empty_tracker_kind_exit_2(self):
        r = subprocess.run([sys.executable, str(SCRIPT), str(self.tmp / "none.md"), "--tracker-kind", "github"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        f = self.tmp / "b.md"
        f.write_text(GOOD)
        r = subprocess.run([sys.executable, str(SCRIPT), str(f), "--tracker-kind", " "], capture_output=True, text=True)
        self.assertIn("--tracker-kind needs a value", r.stdout)
        self.assertEqual(r.returncode, 2)

    def test_dw2_stale_head_prints_stale_and_exits_3(self):
        r = self.run_check(GOOD, "--pr", "o/r", "7", head="deadbeef9" + "0" * 31)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("STALE abc1234de → deadbeef9", r.stdout)

    def test_dw2_pr_with_no_label_exits_3(self):
        r = self.run_check(GOOD, "--pr", "o/r", "7", labels="0")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("LABELS:", r.stdout)

    def test_with_pr_a_matching_head_and_a_label_is_clean(self):
        r = self.run_check(GOOD, "--pr", "o/r", "7")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK LABELS", r.stdout)

    def test_dw3_over_length_but_clean_exits_0_and_prints_the_length_line(self):
        long = GOOD.replace("SKIP, no diagram needed.", "SKIP, no diagram needed. " + "word " * 1100)
        r = self.run_check(long)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("LENGTH: over", r.stdout)

    # ── fix round 1 ──
    def test_an_operator_brief_warning_exits_3(self):
        r = self.run_check(GOOD.replace("Check with: Nothing.\n", ""))
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("FIX OPERATOR:", r.stdout)

    def test_a_gh_failure_on_labels_exits_2(self):
        r = self.run_check(GOOD, "--pr", "o/r", "7", fail_labels="1")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("COULD NOT CHECK LABELS", r.stdout)

    def test_a_refusal_wins_over_could_not_check(self):
        r = self.run_check(GOOD + "\nTrailing.\n", "--pr", "o/r", "7", fail_labels="1")
        self.assertEqual(r.returncode, 3, r.stdout)

    def _profile_run(self, config, *extra, body=GOOD):
        """Run without --tracker-kind against a temp store; `config` is config.json's text, None for no store."""
        root = self.tmp / "ctx"
        if config is not None:
            (root / "reference" / "env").mkdir(parents=True)
            (root / "reference" / "env" / "config.json").write_text(config)
        f = self.tmp / "b.md"
        f.write_text(body)
        env = dict(os.environ, CONTEXT_ROOT=str(root))
        env.pop("XDG_RUNTIME_DIR", None)
        return subprocess.run([sys.executable, str(SCRIPT), str(f), "--footer", "session `kit-test`", *extra],
                              capture_output=True, text=True, env=env)

    def test_an_absent_tracker_key_means_no_tracker_not_could_not_check(self):
        for config in (None, "{}"):
            r = self._profile_run(config, body=GOOD.replace("Closes #803\n", "Overview.\n"))
            self.assertEqual(r.returncode, 0, f"{config!r}: {r.stdout}{r.stderr}")
            self.assertIn("OK CLOSES (no tracker)", r.stdout)

    def test_an_unreadable_store_exits_2_naming_tracker_kind(self):
        r = self._profile_run("{not json")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("tracker.kind", r.stdout)

    def test_an_empty_session_footer_skips_the_rule(self):
        no_footer = GOOD.replace("\nsession `kit-test`\n", "\n")
        r = self.run_check(no_footer, "--footer", "")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK FOOTER (no session footer)", r.stdout)
        self.assertEqual(self.run_check(no_footer).returncode, 3)  # a registered footer still must be last

    def test_the_default_footer_read_of_an_empty_store_skips_the_rule(self):
        f = self.tmp / "b.md"
        f.write_text(GOOD.replace("\nsession `kit-test`\n", "\n"))
        env = dict(os.environ, CONTEXT_ROOT=str(self.tmp / "ctx2"), KIT_SCRATCH=str(self.tmp / "scr"))
        env.pop("XDG_RUNTIME_DIR", None)
        r = subprocess.run([sys.executable, str(SCRIPT), str(f), "--tracker-kind", "github"],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK FOOTER (no session footer)", r.stdout)

    def test_repo_reaches_length_check_and_is_validated(self):
        self.assertEqual(self.run_check(GOOD, "--repo", "o/r").returncode, 0)
        r = self.run_check(GOOD, "--repo", "nope")
        self.assertEqual((r.returncode, "'nope'" in r.stderr), (2, True))
        r = self.run_check(GOOD, "--repo", "x/y", "--pr", "o/r", "7")
        self.assertEqual(r.returncode, 2)
        self.assertIn("differs", r.stderr)
        # the override applies: a budget of 5 words makes the body over
        root = self.tmp / "ctx3"
        (root / "reference" / "env").mkdir(parents=True)
        (root / "reference" / "env" / "config.json").write_text('{"length": {"repos": {"o/r": {"pr_words": 5}}}}')
        f = self.tmp / "b.md"
        f.write_text(GOOD)
        env = dict(os.environ, CONTEXT_ROOT=str(root))
        env.pop("XDG_RUNTIME_DIR", None)
        base = [sys.executable, str(SCRIPT), str(f), "--tracker-kind", "github", "--footer", "session `kit-test`"]
        over = subprocess.run(base + ["--repo", "o/r"], capture_output=True, text=True, env=env)
        self.assertIn("LENGTH: over", over.stdout)
        plain = subprocess.run(base, capture_output=True, text=True, env=env)
        self.assertIn("LENGTH: ok", plain.stdout)

    def test_a_bad_repo_slug_exits_2_and_names_it(self):
        r = self.run_check(GOOD, "--pr", "7", "o/r")
        self.assertEqual(r.returncode, 2)
        self.assertIn("'7'", r.stderr)

    def test_allow_failed_passes_a_failed_run_and_is_refused_with_pr(self):
        failed = GOOD.replace("- `make ci` → `Ran 10 tests OK`", "Command: `make ci`\nExit: `1`\n\n```\nboom\n```")
        r = self.run_check(failed)
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("FAILED EXIT 1", r.stdout)
        r = self.run_check(failed, "--allow-failed")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.run_check(failed, "--allow-failed", "--pr", "o/r", "7")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--allow-failed", r.stderr)

    def test_short_and_uppercase_heads_are_not_stale_but_another_sha_is(self):
        full = HEAD + "0" * 31
        for spelling in ("abc1234", HEAD.upper(), full.upper()):
            r = self.run_check(GOOD.replace(HEAD, spelling), "--pr", "o/r", "7", head=full)
            self.assertEqual(r.returncode, 0, spelling + r.stdout + r.stderr)
        r = self.run_check(GOOD.replace(HEAD, "abc1234"), "--pr", "o/r", "7", head="abd9999" + "0" * 33)
        self.assertEqual(r.returncode, 3)
        self.assertIn("STALE", r.stdout)

    def test_with_pr_two_head_lines_refuse_but_none_is_fine(self):
        two = GOOD.replace(f"Head: `{HEAD}`\n", f"Head: `{HEAD}`\nHead: `{HEAD}`\n")
        r = self.run_check(two, "--pr", "o/r", "7")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("FIX HEAD:", r.stdout)
        shape2 = GOOD.replace(f"Head: `{HEAD}`\n", "")  # `cmd` -> `output` lines, no declared command
        self.assertEqual(self.run_check(shape2, "--pr", "o/r", "7").returncode, 0)
        shape3 = shape2.replace("- `make ci` → `Ran 10 tests OK`", "Not verified locally: docs only")
        r = self.run_check(shape3, "--pr", "o/r", "7")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_head_line_inside_a_tilde_fence_is_not_counted(self):
        fenced = GOOD.replace(f"Head: `{HEAD}`\n", f"Head: `{HEAD}`\n~~~\nHead: `{HEAD}`\n~~~\n")
        r = self.run_check(fenced, "--pr", "o/r", "7")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_an_empty_pr_head_is_could_not_check(self):
        r = self.run_check(GOOD, "--pr", "o/r", "7", head="")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("could not read the PR head", r.stdout)

    def test_diagram_marker_drift_exits_3_and_a_lint_warning_stays_exit_0(self):
        r = self.run_check(GOOD.replace("facets=service", "facets=docs"), "--pr", "o/r", "7")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("DIAGRAMS:", r.stdout)
        lint = GOOD.replace("SKIP, no diagram needed.", "```mermaid\nflowchart LR\n  A --> B\n```")
        r = self.run_check(lint, "--pr", "o/r", "7")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("LINT: warn", r.stdout)


if __name__ == "__main__":
    unittest.main()
