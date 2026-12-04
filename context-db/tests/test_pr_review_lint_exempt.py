"""submit-review.sh and reply-threads.sh pass the bundle's files.json (beside --request) to the outbound lint as
`--pr-files`, so a `.claude/` file the PR itself changes passes, and the preview shows it unchanged with a note. The
list is a hint only: taken when the plain lint refused on local paths alone, neither file is a symlink and
manifest.json is one document naming this repo, PR and head; every exempted path must then be in GitHub's live file
list (the stub's) or nothing posts. Stub `gh` on PATH, temp dirs, no network.
Every path shape is assembled at run time. Run: make -C .claude/context-db test T=test_pr_review_lint_exempt."""
from __future__ import annotations
import hashlib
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

    def run_preview(self, script, payload, live=None, cmd=("preview",), extra_env=None):
        req = self.bundle / "request.json"
        req.write_text(json.dumps(payload))
        env = {**{k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")},
               "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"), "WORKSPACE_GITHUB_LOGIN": "tester",
               "STUB_LOG": str(self.tmp / "gh.log"), "STUB_COUNTERS_DIR": str(self.tmp),
               "STUB_PR_JSON": json.dumps({"head": {"sha": HEAD}, "base": {"sha": BASE}, "state": "open",
                                           "user": {"login": "author"}}),
               "STUB_FILES_JSON": json.dumps(self.listing if live is None else live),
               "STUB_GRAPHQL_JSON": MATCHING_THREAD_GRAPHQL, **(extra_env or {})}
        return subprocess.run(["bash", str(script), *cmd, "--repo", REPO, "--pr", PR, "--head", HEAD,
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
                if script == SUBMIT:  # the digest submit --confirm checks is that of the payload holding it unchanged
                    marker = f"<!-- pr-review:v1 head={HEAD} base={BASE} by=tester -->"
                    payload = json.dumps({"commit_id": HEAD, "event": "COMMENT", "body": "\n\n" + marker,
                                          "comments": [{"path": OWN, "line": 2, "side": "RIGHT", "body": text}]},
                                         separators=(",", ":"), ensure_ascii=False)
                    self.assertIn(f"digest: {hashlib.sha256(payload.encode()).hexdigest()}", r.stdout)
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

    def test_a_bundle_that_is_not_this_prs_exempts_nothing(self):
        # another head, another PR at the same head, a manifest naming the head only, two JSON documents (a foreign
        # one first), a missing manifest beside a files.json, and a files.json that is a symlink: all refused
        good = {"repo": REPO, "pr": int(PR), "head": HEAD}
        man = self.bundle / "manifest.json"
        cases = [
            (SUBMIT, json.dumps({**good, "head": "c" * 40})), (REPLY, json.dumps({**good, "head": "c" * 40})),
            (SUBMIT, json.dumps({**good, "pr": int(PR) + 1})), (REPLY, json.dumps({**good, "pr": int(PR) + 1})),
            (REPLY, json.dumps({"head": HEAD})),
            (SUBMIT, json.dumps({**good, "pr": int(PR) + 1}) + "\n" + json.dumps(good)),
            (REPLY, None), ("symlink", json.dumps(good)), ("symlink-reply", json.dumps(good)),
            ("manifest-symlink", json.dumps(good)),
        ]
        for script, manifest in cases:
            with self.subTest(script=getattr(script, "name", script), manifest=manifest):
                (self.bundle / "files.json").unlink(missing_ok=True)
                if script in ("symlink", "symlink-reply"):
                    script = SUBMIT if script == "symlink" else REPLY
                    elsewhere = self.tmp / "elsewhere.json"
                    elsewhere.write_text(json.dumps(self.listing))
                    (self.bundle / "files.json").symlink_to(elsewhere)
                else:
                    (self.bundle / "files.json").write_text(json.dumps(self.listing))
                man.unlink(missing_ok=True)
                if script == "manifest-symlink":
                    script = SUBMIT
                    (self.tmp / "elsewhere-manifest.json").write_text(manifest)
                    man.symlink_to(self.tmp / "elsewhere-manifest.json")
                elif manifest is not None:
                    man.write_text(manifest)
                payload = self.review(f"see {OWN}") if script == SUBMIT else self.replies(f"see {OWN}")
                r = self.run_preview(script, payload)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("no changed path is exempt", r.stderr)
                self.assertIn("block local-path", r.stderr)

    def test_a_forged_list_is_refused_by_the_live_list_on_both_scripts_and_unattended(self):
        # the bundle's files.json adds a path GitHub's live list does not hold: the lint exempts it, the live
        # check refuses before anything posts, also under --auto-comment on a submit
        forged = "." + "context" + SL + "state" + SL + "x.md"
        (self.bundle / "files.json").write_text(json.dumps(self.listing + [{"filename": forged}]))
        text = f"see {forged}"
        runs = [(SUBMIT, self.review(text), ("preview",), None), (REPLY, self.replies(text), ("preview",), None),
                (SUBMIT, self.review(text), ("submit", "--auto-comment", "--confirm", "0" * 64), "live")]
        for script, payload, cmd, mode in runs:
            with self.subTest(script=script.name, cmd=cmd):
                if mode:
                    cfg = self.tmp / "ws" / ".context" / "state" / "pr-review" / "config.json"
                    cfg.write_text(json.dumps({"footer": "", "auto_approve": {"mode": "off"},
                                               "auto_comment": {"mode": mode}, "submitted_retention_days": 14}))
                (self.tmp / "gh.log").unlink(missing_ok=True)
                r = self.run_preview(script, payload, cmd=cmd)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(f"GitHub's file list for this PR does not hold: {forged}", r.stderr)
                self.assertNotIn("digest:", r.stdout)
                log = (self.tmp / "gh.log").read_text()
                self.assertIn("/files?per_page=100", log)  # the live list was read
                self.assertNotIn("-X POST", log)
                self.assertNotIn("mutation", log)

    def test_a_request_with_no_local_path_never_reads_the_list(self):
        # NIT-4: an unreadable files.json beside a matching manifest does not refuse a request that names no path
        (self.bundle / "files.json").write_text("{}")
        for script, payload in ((SUBMIT, self.review("a plain finding")), (REPLY, self.replies("a plain reply"))):
            with self.subTest(script=script.name):
                r = self.run_preview(script, payload)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertNotIn("outbound lint", r.stderr)
                self.assertNotIn("no changed path", r.stderr)
        # a refusal that is not about local paths alone (an attribution line beside the path) never reads it either:
        # the refusal names the hits, never "did not check" for the list
        attribution = "Co-Authored-" + "By: Claude <noreply" + "@anthropic.com>"
        text = f"see {OWN}\n{attribution}"
        for script, payload in ((SUBMIT, self.review(text)), (REPLY, self.replies(text))):
            with self.subTest(script=script.name, refusal="attribution"):
                r = self.run_preview(script, payload)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("block attribution", r.stderr)
                self.assertNotIn("did not check", r.stderr)


if __name__ == "__main__":
    unittest.main()
