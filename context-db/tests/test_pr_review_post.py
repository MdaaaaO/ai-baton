"""post.sh (#783): one runner bundle in, one posted review out — the unattended policy as a script, and the interactive
walk's post step. Also the coverage and rule-file reads submit-review.sh's unattended APPROVE paths now make from the
local bundle (`--auto`, and the approve_on_clean gate under `--auto-comment`).

Against a stub `gh` and a stub `ctx` on PATH in a temp dir (HOME and TMPDIR inside it), never GitHub or a real ledger.
Few subprocess runs per test: each post.sh run is one preview + submit pass. Stdlib unittest."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SCRIPTS = KIT / "skills" / "pr-review" / "scripts"
POST = SCRIPTS / "post.sh"
SUBMIT = SCRIPTS / "submit-review.sh"
REPO = "acme/widgets"
PR = 9
HEAD = "a" * 40
BASE = "b" * 40
ME = "tester"
PATCH = "@@ -1,3 +1,4 @@\n x\n+y\n z\n w\n"

# One file per GitHub read; POST answers STUB_POST: ok (a review id) | reject422 (HTTP 422, the cross-side range case).
GH_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
[ "$1" = api ] || { echo "stub gh: unexpected call: $*" >&2; exit 9; }
shift
path=""; method=""
while [ $# -gt 0 ]; do case "$1" in -X) method=$2; shift 2;; --paginate) shift;; -H|-f|-F|--input) shift 2;; *) [ -z "$path" ] && path=$1; shift;; esac; done
case "$path" in
  graphql) cat "$STUB_DIR/threads.json"; exit 0 ;;
  repos/*/rules/branches/*) echo '[]'; exit 0 ;;
  repos/*/branches/*/protection) cat "$STUB_DIR/protection.json"; exit 0 ;;
  repos/*/branches/*) cat "$STUB_DIR/branch.json"; exit 0 ;;
  repos/*/pulls/*/reviews)
    [ "$method" = POST ] || { echo "stub gh: unexpected non-POST" >&2; exit 9; }
    cat > "$STUB_DIR/posted.json"
    if [ "${STUB_POST:-ok}" = reject422 ]; then
      echo "gh: Unprocessable Entity (HTTP 422)" >&2; echo '{"message":"Unprocessable Entity","errors":["start_line must precede line"]}'; exit 1
    fi
    printf '{"id": 501, "state": "COMMENTED", "html_url": "https://example.test/review/501"}\n'; exit 0 ;;
  */pulls/*/reviews\?per_page=100)
    if [ -f "$STUB_DIR/posted.json" ] && [ "${STUB_POST:-ok}" = ok ]; then
      jq -c --arg me "$ME" '[{id: 501, state: "COMMENTED", html_url: "https://example.test/review/501", user: {login: $me}, commit_id: .commit_id, body: .body}]' "$STUB_DIR/posted.json"
    else echo '[]'; fi; exit 0 ;;
  */pulls/*/comments\?per_page=100)
    if [ -f "$STUB_DIR/posted.json" ]; then jq -c '[.comments[] | {pull_request_review_id: 501}]' "$STUB_DIR/posted.json"; else echo '[]'; fi; exit 0 ;;
  */pulls/*/files\?per_page=100) cat "$STUB_DIR/files.json"; exit 0 ;;
  */commits/*/check-runs\?per_page=100) echo '{"check_runs":[{"name":"lint","status":"completed","conclusion":"success"}]}'; exit 0 ;;
  */commits/*/status) echo '{"state":"success","total_count":0,"statuses":[]}'; exit 0 ;;
  */pulls/*) cat "$STUB_DIR/pr.json"; exit 0 ;;
  *) echo "stub gh: unhandled api path: $path" >&2; exit 9 ;;
esac
"""
CTX_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$STUB_CTX_LOG"
"""


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash") and shutil.which("flock"), "jq, bash, flock needed")
class PostBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prreview-post-test.")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for d in ("bin", "stub", "home", "t"):
            (self.tmp / d).mkdir()
        for name, text in (("gh", GH_STUB), ("ctx", CTX_STUB)):
            f = self.tmp / "bin" / name
            f.write_text(text)
            f.chmod(0o755)
        self.root = self.tmp / "ws" / ".context"
        (self.root / "reference" / "env").mkdir(parents=True)
        (self.root / "reference" / "env" / "config.json").write_text(json.dumps({"github": {"review_bot": "", "sandbox_token_prefix": ""}}))
        self.state = self.root / "state" / "pr-review"
        self.state.mkdir(parents=True)
        self.config()
        kb = self.root / "pr-reviews"
        kb.mkdir()
        (kb / "widgets.md").write_text("---\ntitle: acme/widgets\n---\n\n# acme/widgets\n\n## Repo-specific traps\n\n## Session log\n")
        self.stub = self.tmp / "stub"
        self.put_stub("pr.json", {"head": {"sha": HEAD}, "base": {"sha": BASE, "ref": "main"}, "state": "open",
                                  "user": {"login": "alice"}, "draft": False, "mergeable_state": "clean"})
        self.put_stub("files.json", [{"filename": "a.py", "patch": PATCH}])
        self.put_stub("threads.json", {"data": {"repository": {"pullRequest": {"reviewThreads": {
            "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}}}}})
        self.put_stub("branch.json", {"name": "main", "protected": True})
        self.put_stub("protection.json", {"required_status_checks": {"contexts": ["lint"]},
                                          "required_pull_request_reviews": {"dismiss_stale_reviews": True}})
        self.ctx = self.tmp / "bundle"
        self.bundle()

    def put_stub(self, name, obj):
        (self.stub / name).write_text(json.dumps(obj))

    def config(self, mode="live", approve_on_clean="off", on_stop=None):
        ac = {"mode": mode, "approve_on_clean": approve_on_clean}
        if on_stop:
            ac["on_stop"] = on_stop
        (self.state / "config.json").write_text(json.dumps({"footer": "", "auto_approve": {"mode": "live"}, "auto_comment": ac}))

    def bundle(self, findings=None, comments=None, body="", coverage=None, settled=(), rules_rows="", sheet_extra=None,
               files=None):
        c = self.ctx
        c.mkdir(exist_ok=True)
        (c / "diffs").mkdir(exist_ok=True)
        (c / "diffs" / "a.py.patch").write_text(PATCH)
        manifest = {"repo": REPO, "pr": PR, "head": HEAD, "pr_meta": {"title": "Fix it", "author": "alice",
                                                                    "html_url": f"https://example.test/{REPO}/pull/{PR}"}}
        cov = {"files_listed": 1, "changed_files": 1, "files_complete": True, "unlisted": 0, "unreadable": [], "no_content": []}
        if coverage is not None:
            cov = {**cov, **coverage}
        files = files if files is not None else [{"filename": "a.py", "status": "modified", "base": "base/a.py", "diff": "diffs/a.py.patch"}]
        for name, obj in ((".bundle-owner", {"repo": REPO, "pr": PR}), ("manifest.json", manifest),
                          ("bundle.json", {"manifest": manifest, "files": files, "coverage": cov}),
                          ("sheet.json", {"repo": REPO, "pr": PR, "head": HEAD, "recommend": "APPROVE-if-user-agrees",
                                          "needs": "nothing", "unverified_traps": [], "demoted": [],
                                          "settled_unreadable": list(settled), "note": [], "wbd": "covered", "lenses": [],
                                          **(sheet_extra or {})}),
                          ("triage.json", findings or []), ("traps.json", [{"trap": "tz", "result": "hit"}]),
                          ("request.draft.json", {"body": body, "comments": comments or []}),
                          ("kb.json", {"bullets": ["- **tz trap** — check the zone. Verified on #9 (2026-12-04)."]})):
            (c / name).write_text(json.dumps(obj))
        (c / "skipped.tsv").write_text(rules_rows)

    def env(self, **extra):
        return {**{k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME", "XDG_RUNTIME_DIR")},
                "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.tmp / "home"),
                "TMPDIR": str(self.tmp / "t"), "CONTEXT_ROOT": str(self.root), "WORKSPACE_GITHUB_LOGIN": ME,
                "KIT_CTX": str(self.tmp / "bin" / "ctx"), "CTX_ADAPTER_NO_SYNC": "1",
                "STUB_LOG": str(self.tmp / "gh.log"), "STUB_DIR": str(self.stub), "STUB_CTX_LOG": str(self.tmp / "ctx.log"),
                **extra}

    def post(self, *args, **extra):
        return subprocess.run(["bash", str(POST), str(self.ctx), *args, "--list-waits", "0"], env=self.env(**extra),
                              capture_output=True, text=True, timeout=120)

    def ledger(self):
        f = self.state / "ledger.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines() if x.strip()] if f.exists() else []

    def gh_calls(self):
        f = self.tmp / "gh.log"
        return f.read_text().splitlines() if f.exists() else []

    def posted(self):
        f = self.stub / "posted.json"
        return json.loads(f.read_text()) if f.exists() else None

    def one_line(self, r):
        self.assertEqual(len(r.stdout.splitlines()), 1, r.stdout + r.stderr)
        return r.stdout.strip()


class Unattended(PostBase):
    COMMENT = [{"path": "a.py", "line": 2, "side": "RIGHT", "body": "Why `y` here?"}]
    WARN = [{"n": 1, "sev": "WARN", "class": "correctness", "path": "a.py", "line": 2, "side": "RIGHT", "finding": "f",
             "evidence": "e", "comment": "Why `y` here?", "decision": None}]

    def test_dw1_posts_a_fixture_comment_appends_the_ledger_and_removes_the_bundle(self):
        self.bundle(findings=self.WARN, comments=self.COMMENT)
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.one_line(r), "posted COMMENT 1 inline - https://example.test/review/501 - KB +1")
        self.assertEqual(self.posted()["event"], "COMMENT")
        self.assertEqual(self.posted()["comments"][0]["line"], 2)
        self.assertEqual([(x["status"], x["head"]) for x in self.ledger()], [("auto_commented", HEAD)])
        self.assertFalse(self.ctx.exists(), "the bundle is removed after a post")
        writes = (self.tmp / "ctx.log").read_text()
        self.assertIn("**tz trap**", writes)                       # the KB bullet
        self.assertIn("COMMENT, 1 inline, 1 traps hit, KB +1", writes)  # the session-log line
        self.assertIn("self-assessment/inbox/", writes)            # the self-assessment line

    def test_dw2_an_anchor_not_in_diffs_is_refused_with_one_line_and_no_gh_call(self):
        for comments, needle in (([{**self.COMMENT[0], "line": 99}], "a.py:99"),
                                 ([{**self.COMMENT[0], "path": "b.py"}], "no diffs/b.py.patch")):
            with self.subTest(needle=needle):
                self.bundle(findings=self.WARN, comments=comments)
                r = self.post()
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                line = self.one_line(r)
                self.assertTrue(line.startswith("refused (exit 2) - error: inline anchor not in the bundle's diffs/"), line)
                self.assertIn(needle, line)
                self.assertEqual(self.gh_calls(), [])
                self.assertEqual(self.ledger(), [])
                self.assertTrue(self.ctx.exists())

    def test_dw5_one_unattended_approve_runs_the_clean_gate_once(self):
        self.config(approve_on_clean="live")
        self.bundle(body="Checked: a.py, the y insert.")
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.one_line(r).startswith("posted APPROVE 0 inline - "), r.stdout)
        calls = self.gh_calls()
        for gate_read in ("graphql", "/protection", "/check-runs", "/status"):
            self.assertEqual(sum(gate_read in c for c in calls), 1, (gate_read, calls))
        self.assertEqual(sum("-X POST" in c for c in calls), 1, calls)
        self.assertEqual([x["status"] for x in self.ledger()], ["auto_approved_clean"])

    def test_an_unsettled_unreadable_file_turns_the_approve_into_the_one_line_comment(self):
        self.config(approve_on_clean="live")
        self.bundle(body="Checked: a.py, the y insert.", coverage={"unreadable": [{"path": "img.png", "reason": "no-patch"}]})
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        line = self.one_line(r)
        self.assertTrue(line.startswith("posted COMMENT 0 inline - "), line)
        self.assertIn("unreadable file(s) no one read: img.png", line)
        self.assertEqual(self.posted()["event"], "COMMENT")
        self.assertEqual(sum("/protection" in c for c in self.gh_calls()), 1)  # the fallback runs no second gate

    def test_a_stop_finding_is_held_without_a_gh_call(self):
        self.bundle(findings=[{**self.WARN[0], "sev": "STOP"}], comments=self.COMMENT)
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.one_line(r).startswith(f"held {REPO}#{PR} @{HEAD[:7]} - STOP finding(s) #1"), r.stdout)
        self.assertEqual([x["status"] for x in self.ledger()], ["held"])
        self.assertEqual(self.gh_calls(), [])
        self.assertTrue(self.ctx.exists())

    def test_an_unreadable_ledger_stops_the_post(self):
        (self.state / "ledger.jsonl").write_text('{"repo": "acme/widgets", "pr": 9, "head": "x"}\nnot json\n')
        self.bundle(findings=self.WARN, comments=self.COMMENT)
        r = self.post()
        self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
        self.assertIn("the ledger is unreadable", self.one_line(r))
        self.assertEqual(self.gh_calls(), [])

    def test_a_github_422_is_the_post_failed_row_and_exit_6_never_a_retry(self):
        # a range that crosses sides is not ordered by the shape check; GitHub refuses such a review whole (422)
        crossing = [{"path": "a.py", "line": 2, "side": "LEFT", "start_line": 3, "start_side": "RIGHT", "body": "range"}]
        self.bundle(findings=self.WARN, comments=crossing)
        r = self.post(STUB_POST="reject422")
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)
        self.assertIn("status: failed", self.one_line(r))
        self.assertEqual(sum("-X POST" in c for c in self.gh_calls()), 1)
        rows = self.ledger()
        self.assertEqual([x["status"] for x in rows], ["post_failed"])
        self.assertNotIn("transient", rows[0])
        self.assertTrue(self.ctx.exists())


class Interactive(PostBase):
    def test_the_request_is_built_from_the_walked_decisions_previewed_then_submitted(self):
        findings = [{"n": 1, "sev": "WARN", "class": "c", "path": "a.py", "line": 2, "side": "RIGHT", "finding": "f",
                     "evidence": "e", "comment": "Why y?", "decision": "post", "v": 2},
                    {"n": 2, "sev": "NIT", "class": "c", "path": "a.py", "line": 3, "side": "RIGHT", "finding": "f",
                     "evidence": "e", "comment": "nit: z", "decision": "skip", "deep_dive": "fine"}]
        self.bundle(findings=findings)
        (self.ctx / "walk.json").write_text(json.dumps({"event": "COMMENT", "body_draft": "", "ff_redirects": []}))
        pv = subprocess.run(["bash", str(POST), str(self.ctx), "--interactive"], env=self.env(), capture_output=True,
                            text=True, timeout=120)
        self.assertEqual(pv.returncode, 0, pv.stdout + pv.stderr)
        self.assertIn("      Why y?", pv.stdout)
        self.assertNotIn("nit: z", pv.stdout)
        digest = next(x.split()[-1] for x in pv.stdout.splitlines() if x.startswith("digest:"))
        self.assertIsNone(self.posted(), "a preview posts nothing")
        r = self.post("--interactive", "--confirm", digest)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.strip().splitlines()[-1].startswith("posted COMMENT 1 inline - "), r.stdout)
        self.assertEqual([x["status"] for x in self.ledger()], ["reviewed"])
        self.assertFalse(self.ctx.exists())

    def test_a_finding_not_walked_is_refused(self):
        self.bundle(findings=[{"n": 3, "sev": "WARN", "path": "a.py", "line": 2, "comment": "x", "decision": None}])
        (self.ctx / "walk.json").write_text(json.dumps({"event": "COMMENT", "body_draft": "", "ff_redirects": []}))
        r = self.post("--interactive")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("#3 not walked yet", self.one_line(r))


class CoverageGate(PostBase):
    """submit-review.sh refuses an unattended APPROVE over what the bundle could not show (#783, carried item 1)."""

    def preview(self, *flags):
        req = self.ctx / "request.json"
        req.write_text(json.dumps({"event": "APPROVE", "body": "Checked: a.py.", "comments": []}))
        return subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", str(PR), "--head", HEAD,
                               "--request", str(req), *flags], env=self.env(), capture_output=True, text=True, timeout=120)

    def gate(self):
        self.config(approve_on_clean="live")
        return self.preview("--auto-comment", "--triage", str(self.ctx / "triage.json"))

    def test_the_clean_gate_refuses_each_unread_case_and_passes_full_or_settled_coverage(self):
        unr = {"unreadable": [{"path": "img.png", "reason": "no-patch"}]}
        cases = (
            (dict(coverage={"files_complete": False, "unlisted": 2}), "coverage.files_complete is not true"),
            (dict(coverage=unr), "unreadable file(s) no one read: img.png"),
            (dict(rules_rows="repo-rules/CLAUDE.md\tsize: 900 bytes > bundle_blob_max_kb=1\n"), "rule file(s) not read: repo-rules/CLAUDE.md"),
            (dict(files=[{"filename": "AGENTS.md", "status": "modified", "base": "base/AGENTS.md", "diff": "diffs/AGENTS.md.patch"}]),
             "touched rule file(s) with no baseline copy: base/AGENTS.md"),
            (dict(sheet_extra={"settled_unreadable": None}), "no settled_unreadable list"),
            (dict(sheet_extra={"settled_unreadable": None}, coverage={"unreadable": [{"path": "i.png", "reason": "r"}]}),
             "no settled_unreadable list"),
        )
        for kw, needle in cases:
            with self.subTest(needle=needle):
                self.bundle(**kw)
                r = self.gate()
                self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
                self.assertIn(needle, r.stderr)
        for kw in (dict(), dict(coverage=unr, settled=["img.png"]),
                   dict(rules_rows="repo-rules/AGENTS.md\tabsent: not at the baseline ref\n")):
            with self.subTest(passes=kw):
                self.bundle(**kw)
                r = self.gate()
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("approve_on_clean gate passed", r.stderr)

    def test_auto_refuses_the_approve_over_a_bundle_that_cannot_show_every_file(self):
        for kw, needle in ((dict(coverage={"unreadable": [{"path": "x.bin", "reason": "no-patch"}]}), "x.bin"),
                           (dict(coverage={"files_complete": False}), "files_complete")):
            with self.subTest(needle=needle):
                self.bundle(**kw)
                r = self.preview("--auto")
                self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
                self.assertIn("--auto refuses the APPROVE", r.stderr)
                self.assertIn(needle, r.stderr)
                self.assertEqual(self.gh_calls(), [], "the coverage read is local: no gh call before it refuses")
        (self.ctx / "bundle.json").unlink()
        r = self.preview("--auto")
        self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
        self.assertIn("no bundle.json beside the request", r.stderr)


if __name__ == "__main__":
    unittest.main()
