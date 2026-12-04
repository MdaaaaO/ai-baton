"""submit-review.sh and reply-threads.sh pass the bundle's files.json (beside --request) to the outbound lint as
`--pr-files`, so a `.claude/` path the PR itself changes passes, and the preview shows it unchanged with a note. The
list is taken only when the bundle's manifest.json names this repo, PR and head: a stale or foreign bundle exempts
nothing, and a path the PR does not change is still refused. Stub `gh` on PATH, temp dirs, no network.
Every path shape is assembled at run time. Run: make -C .claude/context-db test T=test_pr_review_lint_exempt."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_pr_review_scripts import (  # noqa: E402
    BASE, GH_STUB, HEAD, MATCHING_THREAD_GRAPHQL, PR, REPLY, REPO, SUBMIT)

SL = "/"
OWN = "." + "claude" + SL + "settings.json"  # a path the PR changes
OTHER = "." + "claude" + SL + "other.json"  # a path it does not


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class LintExemptFromTheBundle(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-lint-exempt-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        state = self.tmp / "ws" / ".context" / "state" / "pr-review"
        state.mkdir(parents=True)
        state.joinpath("config.json").write_text(json.dumps(
            {"footer": "", "auto_approve": {"mode": "off"}, "submitted_retention_days": 14}))
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        self.bundle = self.tmp / "bundle"
        self.bundle.mkdir()
        self.listing = [{"filename": OWN, "patch": "@@ -1,2 +1,3 @@\n a\n+b\n c"}]
        (self.bundle / "files.json").write_text(json.dumps(self.listing))
        self.write_manifest(HEAD)

    def write_manifest(self, head):
        (self.bundle / "manifest.json").write_text(json.dumps({"repo": REPO, "pr": int(PR), "head": head}))

    def run_preview(self, script, payload):
        req = self.bundle / "request.json"
        req.write_text(json.dumps(payload))
        env = {**{k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")},
               "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"), "WORKSPACE_GITHUB_LOGIN": "tester",
               "STUB_LOG": str(self.tmp / "gh.log"), "STUB_COUNTERS_DIR": str(self.tmp),
               "STUB_PR_JSON": json.dumps({"head": {"sha": HEAD}, "base": {"sha": BASE}, "state": "open",
                                           "user": {"login": "author"}}),
               "STUB_FILES_JSON": json.dumps(self.listing), "STUB_GRAPHQL_JSON": MATCHING_THREAD_GRAPHQL}
        return subprocess.run(["bash", str(script), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                               "--request", str(req)], env=env, capture_output=True, text=True, timeout=60)

    @staticmethod
    def review(text):
        return {"event": "COMMENT", "body": "", "comments": [{"path": OWN, "line": 2, "body": text}]}

    @staticmethod
    def replies(text):
        return {"replies": [{"thread_id": "PRRT_x", "body": text, "resolve": False}]}

    def test_both_previews_pass_a_changed_path_and_show_it_unchanged(self):
        text = f"this turns the hook off in `{OWN}`"
        for script, payload in ((SUBMIT, self.review(text)), (REPLY, self.replies(text))):
            with self.subTest(script=script.name):
                r = self.run_preview(script, payload)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(text, r.stdout)  # the preview prints the text that posts, path included
                self.assertIn(f"exempt local-path {'comments' if script == SUBMIT else 'replies'}[0] line 1: {OWN}",
                              r.stderr)

    def test_both_previews_still_refuse_a_path_the_pr_does_not_change(self):
        text = f"see {OTHER} and {OWN}"
        for script, payload in ((SUBMIT, self.review(text)), (REPLY, self.replies(text))):
            with self.subTest(script=script.name):
                r = self.run_preview(script, payload)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("block local-path", r.stderr)
                self.assertNotIn("digest:", r.stdout)

    def test_a_bundle_of_another_head_or_none_exempts_nothing(self):
        self.write_manifest("c" * 40)
        r = self.run_preview(SUBMIT, self.review(f"see {OWN}"))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("no changed path is exempt", r.stderr)
        (self.bundle / "files.json").unlink()
        r = self.run_preview(REPLY, self.replies(f"see {OWN}"))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("block local-path replies[0] line 1: ." + "claude" + SL, r.stderr)


if __name__ == "__main__":
    unittest.main()
