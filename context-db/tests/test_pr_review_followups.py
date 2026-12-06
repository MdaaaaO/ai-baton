"""#909: small pr-review fixes, each against the real script and a stub `gh` on PATH (no network):
post.sh's bundle list names auto.json, submit-review.sh's "last row on this head" skips a kb_flush row,
`preview` and the POST order a range that crosses sides by its place in the hunk, reply-threads.sh refuses replies drafted on another head, security-surface.py names an infra path.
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

    def check(self, *after):
        h = self.h
        h.config("live")
        checks = {"check_runs": [{"name": "tests", "status": "completed", "conclusion": "success"}]}
        env = h.env(checks=checks, pr=clean_tests.pr_json(mergeable_state="blocked"))
        self.rows("clean_pending", *after)
        self.assertEqual(h.submit_refused(env).returncode, 8)
        self.assertEqual([x["status"] for x in h.ledger()], ["clean_pending", *after])   # no second clean_pending

    def test_no_row_after_clean_pending_hides_it(self):
        for after in (("kb_flush",), ("surfaced",), ("announced",), ("surfaced", "handed"), ("kb_flush", "surfaced", "handed")):
            with self.subTest(after=after):
                h = self.h
                h.ledger_path().unlink(missing_ok=True)
                self.check(*after)

    def test_a_head_without_a_clean_pending_row_gets_one(self):
        h = self.h
        h.config("live")
        checks = {"check_runs": [{"name": "tests", "status": "completed", "conclusion": "success"}]}
        self.rows("surfaced", "handed")
        self.assertEqual(h.submit_refused(h.env(checks=checks, pr=clean_tests.pr_json(mergeable_state="blocked"))).returncode, 8)
        self.assertEqual([x["status"] for x in h.ledger()], ["surfaced", "handed", "clean_pending"])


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


class Harness(unittest.TestCase):
    """A stub `gh` (the approve_on_clean one, its file list and thread state replaceable) for a plain submit and for reply-threads.sh."""
    def setUp(self):
        self.h = clean_tests.ApproveOnClean("test_a_required_check_not_reported_yet_is_pending_too")
        self.h.setUp()
        self.addCleanup(shutil.rmtree, self.h.tmp, True)
        self.h.config("live")
        gh = self.h.tmp / "bin" / "gh"
        text = clean_tests.GH_STUB
        old = '*/pulls/*/files\\?per_page=100)    printf \'%s\\n\' "[]"; exit 0 ;;'
        self.assertIn(old, text)
        gh.write_text(text.replace(old, '*/pulls/*/files\\?per_page=100)    printf \'%s\\n\' "${STUB_FILES_JSON:-[]}"; exit 0 ;;'))

    def run_script(self, script, cmd, req, extra_env=None, *flags):
        env = self.h.env(**(extra_env or {}))
        return subprocess.run(["bash", str(script), cmd, "--repo", clean_tests.REPO, "--pr", clean_tests.PR, "--head",
                               clean_tests.HEAD, "--request", str(req), *flags], env=env, capture_output=True, text=True, timeout=90)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class PostBodyOrder(Harness):
    def posted(self, comment):
        req = self.h.tmp / "req.json"
        req.write_text(json.dumps({"event": "COMMENT", "body": "", "comments": [dict(path="a.txt", body="x", **comment)]}))
        files = {"STUB_FILES_JSON": json.dumps([{"filename": "a.txt", "patch": PATCH}])}
        pv = self.run_script(base_tests.SUBMIT, "preview", req, files)
        self.assertEqual(pv.returncode, 0, pv.stdout + pv.stderr)
        digest = next(l.split()[-1] for l in pv.stdout.splitlines() if l.startswith("digest:"))
        self.h.post.unlink(missing_ok=True)
        sub = self.run_script(base_tests.SUBMIT, "submit", req, files, "--confirm", digest)
        self.assertTrue(self.h.post.exists(), sub.stdout + sub.stderr)
        body = json.loads(self.h.post.read_text())
        shown = [l for l in pv.stdout.splitlines() if l.startswith("  - a.txt")]
        return body["comments"][0], shown, digest

    def test_the_post_body_carries_the_hunk_order_the_preview_shows_for_both_orders(self):
        want = {"path": "a.txt", "line": 2, "side": "RIGHT", "body": "x", "start_line": 2, "start_side": "LEFT"}
        seen = []
        for order in ({"line": 2, "side": "LEFT", "start_line": 2, "start_side": "RIGHT"},
                      {"line": 2, "side": "RIGHT", "start_line": 2, "start_side": "LEFT"}):
            with self.subTest(order=order):
                self.h.ledger_path().unlink(missing_ok=True)
                shutil.rmtree(self.h.state_dir / ".submitted", ignore_errors=True)
                sent, shown, digest = self.posted(order)
                self.assertEqual(sent, want)
                self.assertEqual(shown, ["  - a.txt:2[LEFT]-2 [RIGHT]"])
                seen.append(digest)
        self.assertEqual(seen[0], seen[1])


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class RepliesHead(Harness):
    THREADS = {"data": {"repository": {"pullRequest": {"reviewThreads": {
        "pageInfo": {"hasNextPage": False, "endCursor": None},
        "nodes": [{"id": "PRRT_x", "isResolved": False, "path": "a.txt", "line": 1,
                   "root": {"nodes": [{"author": {"login": clean_tests.ME}}]}, "last": {"nodes": [{"author": {"login": "alice"}}]},
                   "recent": {"totalCount": 2, "nodes": [{"author": {"login": "alice"}, "body": "q"}]}}]}}}}}

    def go(self, cmd, doc, *flags):
        req = self.h.tmp / "replies.json"
        req.write_text(json.dumps(doc))
        return self.run_script(base_tests.REPLY, cmd, req, {"threads": self.THREADS}, *flags)

    def replies(self, **kw):
        return {**kw, "replies": [{"thread_id": "PRRT_x", "body": "fixed", "resolve": False}]}

    def sent(self):
        return "addPullRequestReviewThreadReply" in self.h.log.read_text() if self.h.log.exists() else False

    def test_replies_drafted_on_this_head_post(self):
        pv = self.go("preview", self.replies(head=clean_tests.HEAD))
        self.assertEqual(pv.returncode, 0, pv.stdout + pv.stderr)
        digest = next(l.split()[-1] for l in pv.stdout.splitlines() if l.startswith("digest:"))
        r = self.go("submit", self.replies(head=clean_tests.HEAD), "--confirm", digest)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.sent())

    def test_replies_drafted_on_another_head_exit_3_and_send_nothing(self):
        for cmd, flags in (("preview", ()), ("submit", ("--confirm", "x"))):
            with self.subTest(cmd=cmd):
                r = self.go(cmd, self.replies(head=clean_tests.MOVED), *flags)
                self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
                self.assertIn("drafted on head", r.stderr)
                self.assertFalse(self.sent())
                self.assertEqual(self.h.log.exists() and self.h.log.read_text(), False)   # refused before any gh call

    def test_a_file_without_a_head_posts_with_one_note(self):
        r = self.go("preview", self.replies())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("names no head", r.stderr)

    def test_a_head_that_is_not_a_string_is_refused(self):
        r = self.go("preview", self.replies(head=7))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)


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
        for name in ("infra/main.tf", "terraform/prod/vars.txt", "deploy/rbac.yaml", "k8s/clusterrole.yml", "k8s/role.yaml",
                     "deploy/k8s/ClusterRoleBinding.yaml", "k8s/serviceaccount.yaml", "k8s/networkpolicy.yaml",
                     "kubernetes/psp.yaml", "deploy/Kubernetes/x.yaml", "deploy/ClusterRole.yml"):
            with self.subTest(path=name):
                self.assertEqual(self.surface(name), "SURFACE infrastructure file")

    def surface_diff(self, name, line):
        d = Path(tempfile.mkdtemp(prefix="kit-surface-infra-test."))
        self.addCleanup(shutil.rmtree, d, True)
        d.joinpath("bundle.json").write_text(json.dumps({"files": [{"filename": name}]}))
        d.joinpath("diff.patch").write_text(f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n@@ -1,1 +1,1 @@\n+{line}\n")
        r = subprocess.run([sys.executable, str(SCRIPTS / "security-surface.py"), str(d)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_an_rbac_manifest_is_caught_by_its_content_wherever_it_lives(self):
        for kind in ("Role", "ClusterRole", "RoleBinding", "ClusterRoleBinding", "'ClusterRole'", "kind: role"):
            with self.subTest(kind=kind):
                line = kind if kind.startswith("kind") else f"kind: {kind}"
                self.assertEqual(self.surface_diff("charts/x/templates/access.yaml", line), "SURFACE permission or grant changes")

    def test_other_kinds_and_a_longer_word_are_none(self):
        for line in ("kind: Deployment", "kind: RoleDefinition", "kind: Service"):
            with self.subTest(line=line):
                self.assertEqual(self.surface_diff("charts/x/templates/app.yaml", line), "NONE")

    def test_a_plain_source_path_is_none(self):
        self.assertEqual(self.surface("src/app.py"), "NONE")


if __name__ == "__main__":
    unittest.main()
