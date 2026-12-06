"""#909: four small pr-review fixes, each against the real script and a stub `gh` on PATH (no network):
post.sh's bundle list names auto.json, submit-review.sh's "last row on this head" skips a kb_flush row,
`preview` orders a range that crosses sides by its place in the hunk, security-surface.py names an infra path.
Run: make -C context-db test T=test_pr_review_followups."""
from __future__ import annotations
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pr_review_approve_on_clean as clean_tests  # noqa: E402  (the module, so its own cases are not collected here)
import test_pr_review_scripts as base_tests  # noqa: E402

KIT = Path(__file__).resolve().parents[2]
SCRIPTS = KIT / "skills" / "pr-review" / "scripts"
PATCH = "@@ -1,3 +1,3 @@\n ctx\n-old\n+new\n tail"   # positions: ctx L1/R1, old L2, new R2, tail L3/R3


class BundleFileList(unittest.TestCase):
    def test_post_sh_removes_auto_json_with_the_rest_of_the_bundle(self):
        text = (SCRIPTS / "post.sh").read_text()
        listed = re.search(r'BUNDLE_FILES="(.*?)"', text, re.S).group(1).split()
        self.assertIn("auto.json", listed)
        self.assertIn("trivial.json", listed)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class LastRowSkipsKbFlush(unittest.TestCase):
    def setUp(self):
        self.h = clean_tests.ApproveOnClean("test_a_required_check_not_reported_yet_is_pending_too")
        self.h.setUp()
        self.addCleanup(shutil.rmtree, self.h.tmp, True)

    def rows(self, *statuses):
        with self.h.ledger_path().open("a") as f:
            for st in statuses:
                f.write(json.dumps({"repo": clean_tests.REPO, "pr": int(clean_tests.PR), "head": clean_tests.HEAD,
                                    "status": st, "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "event": "APPROVE"}) + "\n")

    def test_a_kb_flush_row_after_clean_pending_adds_no_second_clean_pending(self):
        h = self.h
        h.config("live")
        checks = {"check_runs": [{"name": "tests", "status": "completed", "conclusion": "success"}]}
        env = h.env(checks=checks, pr=clean_tests.pr_json(mergeable_state="blocked"))
        self.rows("clean_pending", "kb_flush")
        self.assertEqual(h.submit_refused(env).returncode, 8)
        self.assertEqual([x["status"] for x in h.ledger()], ["clean_pending", "kb_flush"])


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class PreviewRangeOrder(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prreview-rangeorder-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        state = self.tmp / "ws" / ".context" / "state" / "pr-review"
        state.mkdir(parents=True)
        state.joinpath("config.json").write_text(json.dumps(
            {"footer": "", "auto_approve": {"mode": "off"}, "submitted_retention_days": 14}))
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(base_tests.GH_STUB)
        gh.chmod(0o755)
        base_tests.no_wait(self.tmp / "bin")

    def preview(self, comment):
        req = self.tmp / "req.json"
        req.write_text(json.dumps({"event": "COMMENT", "body": "", "comments": [dict(path="a.txt", body="x", **comment)]}))
        env = {**{k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")},
               "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"), "WORKSPACE_GITHUB_LOGIN": "tester",
               "STUB_LOG": str(self.tmp / "gh.log"),
               "STUB_PR_JSON": json.dumps({"head": {"sha": base_tests.HEAD}, "base": {"sha": base_tests.BASE},
                                            "state": "open", "user": {"login": "author"}}),
               "STUB_FILES_JSON": json.dumps([{"filename": "a.txt", "patch": PATCH}]),
               "STUB_GRAPHQL_JSON": base_tests.EMPTY_THREADS_GRAPHQL}
        r = subprocess.run(["bash", str(base_tests.SUBMIT), "preview", "--repo", base_tests.REPO, "--pr", base_tests.PR,
                            "--head", base_tests.HEAD, "--request", str(req)], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def test_a_range_whose_start_comes_later_in_the_hunk_is_swapped(self):
        out = self.preview({"line": 2, "side": "LEFT", "start_line": 2, "start_side": "RIGHT"})
        self.assertIn("a.txt:2[LEFT]-2 [RIGHT]", out)   # the removed line first, then the added one

    def test_a_range_already_in_hunk_order_is_kept(self):
        out = self.preview({"line": 2, "side": "RIGHT", "start_line": 2, "start_side": "LEFT"})
        self.assertIn("a.txt:2[LEFT]-2 [RIGHT]", out)

    def test_a_same_side_range_is_not_touched(self):
        out = self.preview({"line": 3, "side": "RIGHT", "start_line": 1, "start_side": "RIGHT"})
        self.assertIn("a.txt:1[RIGHT]-3 [RIGHT]", out)

    def test_the_digest_is_the_same_for_both_orders_of_one_range(self):
        a = self.preview({"line": 2, "side": "LEFT", "start_line": 2, "start_side": "RIGHT"})
        b = self.preview({"line": 2, "side": "RIGHT", "start_line": 2, "start_side": "LEFT"})
        dig = lambda t: [l for l in t.splitlines() if l.startswith("digest:")]
        self.assertEqual(dig(a), dig(b))
        self.assertTrue(dig(a))


class InfraShape(unittest.TestCase):
    def surface(self, name):
        d = Path(tempfile.mkdtemp(prefix="kit-surface-infra-test."))
        self.addCleanup(shutil.rmtree, d, True)
        d.joinpath("bundle.json").write_text(json.dumps({"files": [{"filename": name}]}))
        d.joinpath("diff.patch").write_text(f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n@@ -1,1 +1,1 @@\n+x = 1\n")
        r = subprocess.run([sys.executable, str(SCRIPTS / "security-surface.py"), str(d)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_infra_paths_are_a_shape_of_their_own(self):
        for name in ("infra/main.tf", "terraform/prod/vars.txt", "deploy/rbac.yaml", "k8s/clusterrole.yml"):
            with self.subTest(path=name):
                self.assertEqual(self.surface(name), "SURFACE infrastructure file")

    def test_a_plain_source_path_is_none(self):
        self.assertEqual(self.surface("src/app.py"), "NONE")


if __name__ == "__main__":
    unittest.main()
