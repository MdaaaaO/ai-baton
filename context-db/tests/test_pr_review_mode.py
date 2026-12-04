"""`fetch-context.sh` review mode (#848): the mode reads our last review that carries the `pr-review:v1` marker
(`skills/pr-review/scripts/my-review.jq`): a marker counts only when the head it names is the commit its review sits on.
An empty-body review of ours (a thread reply shows up as one) and a DISMISSED one never count. Five runs of the script
against the stub `gh` of test_pr_review_scripts.py, no network.
Stdlib unittest. Run: make -C context-db test."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_pr_review_scripts import EMPTY_THREADS_GRAPHQL, FETCH, GH_STUB, HEAD, PR, PR_JSON, REPO

OLD = "c" * 40
ME = "tester"


def review(rid: int, state: str, commit: str, body: str, user: str = ME) -> dict:
    return {"id": rid, "user": {"login": user}, "state": state, "commit_id": commit, "body": body,
            "submitted_at": "2026-01-01T00:00:00Z", "html_url": f"https://example.test/r/{rid}"}


def marked(head: str) -> str:
    return f"looks fine\n<!-- pr-review:v1 head={head} base={'b' * 40} by={ME} -->"


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class ReviewMode(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-reviewmode-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        ctx = self.tmp / "ws" / ".context"
        (ctx / "reference" / "env").mkdir(parents=True)
        (ctx / "reference" / "env" / "config.json").write_text(json.dumps(
            {"github": {"review_bot": "", "sandbox_token_prefix": ""}}))
        (ctx / "state" / "pr-review").mkdir(parents=True)
        (ctx / "state" / "pr-review" / "config.json").write_text(json.dumps({"bundle_max_files": 60, "bundle_max_kb": 200}))
        (self.tmp / "counters").mkdir()

    def mode(self, reviews: list) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")}
        env.update(
            PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
            STUB_LOG=str(self.tmp / "gh.log"), STUB_PR_JSON=PR_JSON, STUB_FILES_JSON="[]",
            STUB_GRAPHQL_JSON=EMPTY_THREADS_GRAPHQL, STUB_COUNTERS_DIR=str(self.tmp / "counters"),
            STUB_REVIEWS_JSON=json.dumps(reviews), PR_REVIEW_FETCH_RETRY_DELAY="0", WORKSPACE_GITHUB_LOGIN=ME)
        out = self.tmp / "out"
        r = subprocess.run(["bash", str(FETCH), REPO, PR, "--out", str(out), "--no-bundle"],
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads((out / "manifest.json").read_text())

    def test_a_marker_review_on_an_old_head_then_an_empty_body_review_on_the_live_head_is_follow_up(self):
        m = self.mode([review(1, "COMMENTED", OLD, marked(OLD)), review(2, "COMMENTED", HEAD, "")])
        self.assertEqual(m["mode"], "follow_up", m)
        self.assertEqual((m["my_last_review"]["id"], m["my_last_review"]["marker_head"]), (1, OLD))

    def test_a_dismissed_marker_review_on_the_live_head_alone_is_full(self):
        m = self.mode([review(1, "DISMISSED", HEAD, marked(HEAD))])
        self.assertEqual(m["mode"], "full", m)
        self.assertIsNone(m["my_last_review"])

    def test_a_marker_review_then_empty_body_reviews_all_on_the_live_head_is_replies_only(self):
        """DW-3, a regression guard: origin/main gives replies_only here too."""
        m = self.mode([review(1, "COMMENTED", HEAD, marked(HEAD)), review(2, "COMMENTED", HEAD, ""),
                       review(3, "COMMENTED", HEAD, ""), review(4, "COMMENTED", HEAD, "x", user="someone")])
        self.assertEqual(m["mode"], "replies_only", m)
        self.assertEqual(m["my_last_review"]["id"], 1)

    def test_a_marker_naming_another_commit_than_its_review_makes_no_kit_review(self):
        """A quoted or copied marker on our review of the live head names an old head: no kit review, so full (origin/main: follow_up)."""
        m = self.mode([review(1, "COMMENTED", HEAD, "> quoting\n" + marked(OLD))])
        self.assertEqual(m["mode"], "full", m)
        self.assertIsNone(m["my_last_review"])

    def test_a_marker_review_on_an_old_head_alone_is_follow_up(self):
        self.assertEqual(self.mode([review(1, "COMMENTED", OLD, marked(OLD))])["mode"], "follow_up")


if __name__ == "__main__":
    unittest.main()
