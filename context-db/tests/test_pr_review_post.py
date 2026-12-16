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
  repos/*/rules/branches/*) [ -n "${STUB_RULES_FAIL:-}" ] && { echo "gh: boom (HTTP 500)" >&2; exit 1; }; echo '[]'; exit 0 ;;
  repos/*/branches/*/protection) [ -n "${STUB_PROT_404:-}" ] && { echo '{"message":"Not Found"}'; echo "gh: Not Found (HTTP 404)" >&2; exit 1; }; cat "$STUB_DIR/protection.json"; exit 0 ;;
  repos/*/branches/*) cat "$STUB_DIR/branch.json"; exit 0 ;;
  repos/*/pulls/*/reviews)
    [ "$method" = POST ] || { echo "stub gh: unexpected non-POST" >&2; exit 9; }
    cat > "$STUB_DIR/posted.json"
    if [ "${STUB_POST:-ok}" = reject422 ]; then
      echo "gh: Unprocessable Entity (HTTP 422)" >&2; echo '{"message":"Unprocessable Entity","errors":["start_line must precede line"]}'; exit 1
    fi
    [ "${STUB_POST:-ok}" = bad502 ] && { echo "gh: Bad Gateway (HTTP 502)" >&2; exit 1; }
    printf '{"id": 501, "state": "COMMENTED", "html_url": "https://example.test/review/501"}\n'; exit 0 ;;
  */pulls/*/reviews\?per_page=100)
    if [ -f "$STUB_DIR/posted.json" ] && [ "${STUB_POST:-ok}" = ok ]; then
      jq -c --arg me "$ME" '[{id: 501, state: "COMMENTED", html_url: "https://example.test/review/501", user: {login: $me}, commit_id: .commit_id, body: .body}]' "$STUB_DIR/posted.json"
    else echo '[]'; fi; exit 0 ;;
  */pulls/*/comments\?per_page=100)
    if [ -f "$STUB_DIR/posted.json" ]; then jq -c '[.comments[] | {pull_request_review_id: 501}]' "$STUB_DIR/posted.json"; else echo '[]'; fi; exit 0 ;;
  */pulls/*/files\?per_page=100) cat "$STUB_DIR/files.json"
    # STUB_MOVE: the head moves right after the first file-list read (between the gate and the POST)
    if [ -n "${STUB_MOVE:-}" ] && [ ! -f "$STUB_DIR/moved" ]; then : > "$STUB_DIR/moved"; jq -c '.head.sha = "c" * 40' "$STUB_DIR/pr.json" > "$STUB_DIR/pr.tmp" && mv "$STUB_DIR/pr.tmp" "$STUB_DIR/pr.json"; fi
    exit 0 ;;
  */commits/*/check-runs\?per_page=100)
    [ -n "${STUB_CR_FAIL:-}" ] && { echo "gh: boom (HTTP 500)" >&2; exit 1; }
    if [ -n "${STUB_PENDING:-}" ]; then echo '{"check_runs":[{"name":"lint","status":"in_progress"}]}'
    else echo '{"check_runs":[{"name":"lint","status":"completed","conclusion":"success"}]}'; fi; exit 0 ;;
  */commits/*/status) echo '{"state":"success","total_count":0,"statuses":[]}'; exit 0 ;;
  */pulls/*) cat "$STUB_DIR/pr.json"; exit 0 ;;
  *) echo "stub gh: unhandled api path: $path" >&2; exit 9 ;;
esac
"""
CTX_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$STUB_CTX_LOG"
"""


# A no-op `sleep` first on the test's PATH keeps every call and its retry or poll, without the wait (the pattern of
# test_pr_review_voice.py); the shim run that justified it is in the PR body.
def no_wait(bin_dir: Path) -> None:
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "sleep").chmod(0o755)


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
        no_wait(self.tmp / "bin")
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
               files=None, draft_head=HEAD, kb=None):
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
                          ("request.draft.json", {"head": draft_head, "body": body, "comments": comments or []}),
                          ("kb.json", kb if kb is not None else {"bullets": ["- **tz trap** — check the zone. Verified on #9 (2026-12-04)."]})):
            (c / name).write_text(json.dumps(obj))
        (c / "skipped.tsv").write_text(rules_rows)

    def env(self, **extra):
        return {**{k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME", "XDG_RUNTIME_DIR")},
                "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.tmp / "home"),
                "TMPDIR": str(self.tmp / "t"), "CONTEXT_ROOT": str(self.root), "WORKSPACE_GITHUB_LOGIN": ME,
                "KIT_CTX": str(self.tmp / "bin" / "ctx"), "CTX_ADAPTER_NO_SYNC": "1",
                "STUB_LOG": str(self.tmp / "gh.log"), "STUB_DIR": str(self.stub), "STUB_CTX_LOG": str(self.tmp / "ctx.log"),
                **extra}

    def post(self, *args, waits=True, **extra):
        return subprocess.run(["bash", str(POST), str(self.ctx), *args, *(["--list-waits", "0"] if waits else [])],
                              env=self.env(**extra), capture_output=True, text=True, timeout=120)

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
        r = self.post(waits=False)  # as production calls it: no --list-waits (an empty array under set -u, bash < 4.4)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.one_line(r), "posted COMMENT 1 inline - https://example.test/review/501 - KB +1 - last hit +0, "
                         '1 hit(s) not marked: "tz" (no bullet named)')  # the stub ctx wrote no bullet to mark
        self.assertEqual(self.posted()["event"], "COMMENT")
        self.assertEqual(self.posted()["comments"][0]["line"], 2)
        self.assertEqual([(x["status"], x["head"]) for x in self.ledger()], [("auto_commented", HEAD), ("kb_flush", HEAD)])
        flushed = self.ledger()[1]  # #788: the review's counts live in the ledger, not in the KB file
        self.assertEqual((flushed["traps_hit"], flushed["kb_added"], flushed["event"], flushed["comments"]), (1, 1, "COMMENT", 1))
        self.assertFalse(self.ctx.exists(), "the bundle is removed after a post")
        writes = (self.tmp / "ctx.log").read_text()
        self.assertIn("**tz trap**", writes)                       # the KB bullet
        self.assertNotIn("traps hit, KB +", writes)                # no session-log line is written any more
        self.assertIn("self-assessment/inbox/", writes)            # the self-assessment line
        self.assertEqual([p.name for p in (self.tmp / "t").glob("tmp.*")], [], "no mktemp file is left behind")

    def test_every_array_expansion_survives_set_u_on_bash_3(self):
        # bash < 4.4 (macOS /bin/bash 3.2) aborts on "${a[@]}" of an empty array under set -u; Linux CI runs bash 5,
        # so the guard is pinned in the text: every "${name[@]}" is written ${name[@]+"${name[@]}"}
        import re
        for script in (POST, SUBMIT):
            text = script.read_text()
            bare = [m.group(0) for m in re.finditer(r'(?<!\+)"\$\{(\w+)\[@\]\}"', text)]
            self.assertEqual(bare, [], f"{script.name}: unguarded array expansion")

    def test_the_exit_codes_of_refusals_post_sh_makes_itself(self):
        # 14: refused before any post (mode off); 13: nothing posted and the held row not written
        self.config(mode="off")
        self.bundle(findings=self.WARN, comments=self.COMMENT)
        r = self.post()
        self.assertEqual(r.returncode, 14, r.stdout + r.stderr)
        self.assertIn("auto_comment.mode is off", self.one_line(r))
        if os.geteuid() != 0:
            self.config()
            self.bundle(findings=[{**self.WARN[0], "sev": "STOP"}], comments=self.COMMENT)
            self.state.chmod(0o555)
            try:
                r = self.post()
            finally:
                self.state.chmod(0o755)
            self.assertEqual(r.returncode, 13, r.stdout + r.stderr)
            line = self.one_line(r)
            self.assertTrue(line.startswith("refused (exit 13) - nothing posted, and the held row was not written"), line)
        self.assertEqual(self.gh_calls(), [])
        self.assertIsNone(self.posted())

    def test_a_shadow_flush_that_fails_says_nothing_was_sent(self):
        self.config(mode="shadow")
        self.bundle(findings=self.WARN, comments=self.COMMENT)
        (self.tmp / "bin" / "ctx").write_text("#!/usr/bin/env bash\nexit 3\n")
        r = self.post()
        self.assertEqual(r.returncode, 12, r.stdout + r.stderr)
        line = self.one_line(r)
        self.assertIn("nothing was sent to GitHub", line)
        self.assertNotIn("posted", line)
        self.assertEqual(self.gh_calls(), [])
        self.assertTrue(self.ctx.exists())

    def test_a_bare_empty_kb_list_is_no_bullet(self):
        self.bundle(findings=self.WARN, comments=self.COMMENT, kb=[])
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(" - KB +0 - last hit +0,", self.one_line(r))

    def test_a_draft_that_is_stale_or_disagrees_with_its_triage_is_refused_before_any_gh_call(self):
        cases = (
            (dict(findings=self.WARN, comments=self.COMMENT, draft_head="d" * 40), "request.draft.json is for head dddd"),
            (dict(findings=self.WARN, comments=self.COMMENT, draft_head=None), "request.draft.json is for head none"),
            (dict(findings=[], comments=self.COMMENT), "1 inline comment(s) and triage.json 0 anchored finding(s)"),
            (dict(findings=self.WARN, comments=[]), "0 inline comment(s) and triage.json 1 anchored finding(s)"),
            (dict(findings=self.WARN, comments=[{**self.COMMENT[0], "line": 3}]), "comment(s) at a.py:3 match no anchored finding"),
        )
        for kw, needle in cases:
            with self.subTest(needle=needle):
                self.bundle(**kw)
                r = self.post()
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(needle, self.one_line(r))
                self.assertEqual(self.gh_calls(), [])
                self.assertIsNone(self.posted())

    def test_only_the_bundles_own_files_are_removed_and_a_symlinked_owner_keeps_it(self):
        self.bundle(findings=self.WARN, comments=self.COMMENT)
        (self.ctx / "my-notes.md").write_text("mine")
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("directory kept for what is not the bundle's: my-notes.md", self.one_line(r))
        self.assertEqual(sorted(p.name for p in self.ctx.iterdir()), ["my-notes.md"])
        shutil.rmtree(self.ctx)
        shutil.rmtree(self.state / ".submitted")
        (self.stub / "posted.json").unlink()
        (self.state / "ledger.jsonl").unlink()
        self.bundle(findings=self.WARN, comments=self.COMMENT)
        owner = self.tmp / "owner.json"
        (self.ctx / ".bundle-owner").rename(owner)
        (self.ctx / ".bundle-owner").symlink_to(owner)
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("bundle kept (no .bundle-owner file", self.one_line(r))
        self.assertTrue((self.ctx / "triage.json").exists())

    def test_the_unattended_approve_body_obeys_the_scope_line_rule(self):
        self.config(approve_on_clean="live")
        self.bundle(body="Checked: a.py.\nline 2\nline 3\nline 4")
        r = self.post()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("a body over 3 lines", self.one_line(r))
        self.assertIsNone(self.posted())

    def test_dw2_an_anchor_not_in_diffs_is_refused_with_one_line_and_no_gh_call(self):
        for comments, needle in (([{**self.COMMENT[0], "line": 99}], "a.py:99"),
                                 ([{**self.COMMENT[0], "path": "b.py"}], "no diffs/b.py.patch")):
            with self.subTest(needle=needle):
                self.bundle(findings=[{**self.WARN[0], "path": comments[0]["path"], "line": comments[0]["line"]}], comments=comments)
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
        # the PR read: once at the start, once right before the POST (W6 of the pre-ready review)
        self.assertEqual(sum(c == f"api repos/{REPO}/pulls/{PR}" for c in calls), 2, calls)
        self.assertEqual([x["status"] for x in self.ledger()], ["auto_approved_clean", "kb_flush"])

    def test_an_unsettled_unreadable_file_turns_the_approve_into_the_one_line_comment(self):
        self.config(approve_on_clean="live")
        self.bundle(body="Checked: a.py, the y insert.", coverage={"unreadable": [{"path": "img.png", "reason": "no-patch"}]})
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        line = self.one_line(r)
        self.assertTrue(line.startswith("posted COMMENT 0 inline - "), line)
        self.assertIn("unreadable file(s) no one read: img.png", line)
        self.assertEqual(self.posted()["event"], "COMMENT")
        self.assertEqual(sum("/protection" in c for c in self.gh_calls()), 2)  # one gate, then the hold's own read of the required contexts (no second gate)

    def test_a_no_finding_comment_is_held_while_a_required_check_runs(self):
        # the approve path is off: a clean sheet would post a COMMENT; a pending required check holds it (exit 16, no row)
        self.bundle(body="Checked: a.py.")
        r = self.post(STUB_PENDING="1")
        self.assertEqual(r.returncode, 16, r.stdout + r.stderr)
        self.assertEqual(self.one_line(r), "pending: lint")
        self.assertIsNone(self.posted())
        self.assertEqual(self.ledger(), [])
        self.assertTrue(self.ctx.exists())
        r = self.post()  # the check finished: the same bundle posts
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.one_line(r).startswith("posted COMMENT 0 inline - "), r.stdout)

    def test_a_comment_with_findings_still_posts_while_a_check_runs(self):
        self.bundle(findings=self.WARN, comments=self.COMMENT)
        r = self.post(STUB_PENDING="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.one_line(r).startswith("posted COMMENT 1 inline - "), r.stdout)
        self.assertEqual(self.posted()["event"], "COMMENT")

    def test_an_unreadable_classic_protection_is_skipped_for_the_hold(self):
        # a reviewer without admin rights gets a 404 on /protection: the branch summary names the required context
        self.put_stub("branch.json", {"name": "main", "protected": True, "protection": {"required_status_checks": {"contexts": ["lint"]}}})
        self.bundle(body="Checked: a.py.")
        r = self.post(STUB_PENDING="1", STUB_PROT_404="1")
        self.assertEqual(r.returncode, 16, r.stdout + r.stderr)
        self.assertEqual(self.one_line(r), "pending: lint")
        self.assertIsNone(self.posted())
        r = self.post(STUB_PROT_404="1")  # the required context is green
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.posted()["event"], "COMMENT")

    def test_a_pending_check_that_is_not_required_does_not_hold_the_comment(self):
        self.put_stub("protection.json", {})
        self.bundle(body="Checked: a.py.")
        r = self.post(STUB_PENDING="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.posted()["event"], "COMMENT")

    def test_a_failed_rulesets_or_check_runs_read_is_exit_10_and_posts_nothing(self):
        self.bundle(body="Checked: a.py.")
        for extra in ({"STUB_RULES_FAIL": "1"}, {"STUB_CR_FAIL": "1"}):
            r = self.post(**extra)
            self.assertEqual(r.returncode, 10, (extra, r.stdout + r.stderr))
            self.assertIsNone(self.posted())
            self.assertEqual(self.ledger(), [])

    def test_the_approve_fallback_comment_is_held_while_a_check_runs_except_past_the_window(self):
        # approve_on_clean live, a permanent refusal (dismiss stale reviews off) while lint runs: the one-line COMMENT is held
        self.config(approve_on_clean="live")
        self.put_stub("protection.json", {"required_status_checks": {"contexts": ["lint"]}})
        self.bundle(body="Checked: a.py.")
        r = self.post(STUB_PENDING="1")
        self.assertEqual(r.returncode, 16, r.stdout + r.stderr)
        self.assertEqual(self.one_line(r), "pending: lint")
        self.assertIsNone(self.posted())
        # past approve_pending_hours the COMMENT is the bound of the approve path and posts (only pending left to refuse: dismiss stale on)
        self.put_stub("protection.json", {"required_status_checks": {"contexts": ["lint"]},
                                          "required_pull_request_reviews": {"dismiss_stale_reviews": True}})
        (self.state / "ledger.jsonl").write_text(json.dumps({"repo": REPO, "pr": PR, "head": HEAD, "status": "clean_pending",
                                                             "ts": "2020-01-01T00:00:00Z", "event": "APPROVE"}) + "\n")
        r = self.post(STUB_PENDING="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.one_line(r).startswith("posted COMMENT 0 inline - "), r.stdout)
        self.assertIn("checks still pending after", r.stdout)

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
        self.assertEqual(r.returncode, 14, r.stdout + r.stderr)
        self.assertIn("the ledger is unreadable", self.one_line(r))
        self.assertEqual(self.gh_calls(), [])

    def test_clean_pending_keeps_the_bundle_and_exit_7_is_passed_through(self):
        # #776's retry: checks still running -> the clean_pending row (written by submit-review.sh), exit 0, bundle kept
        self.config(approve_on_clean="live")
        self.bundle(body="Checked: a.py.")
        r = self.post(STUB_PENDING="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.one_line(r).startswith(f"pending APPROVE {REPO}#{PR}"), r.stdout)
        self.assertEqual([x["status"] for x in self.ledger()], ["clean_pending"])
        self.assertTrue(self.ctx.exists())
        self.assertNotIn("-X POST", " ".join(self.gh_calls()))
        # #801's exit 7: a POST with no answer and no review of ours listed -> the uncertain row, exit 7, bundle kept
        self.config()
        self.bundle(findings=self.WARN, comments=self.COMMENT)
        r = self.post(STUB_POST="bad502")
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)
        self.assertIn("status: uncertain", self.one_line(r))
        self.assertEqual([x["status"] for x in self.ledger()], ["clean_pending", "uncertain"])
        self.assertTrue(self.ctx.exists())

    def test_a_github_422_is_the_post_failed_row_and_exit_6_never_a_retry(self):
        # a range that crosses sides is not ordered by the shape check; GitHub refuses such a review whole (422)
        crossing = [{"path": "a.py", "line": 2, "side": "LEFT", "start_line": 3, "start_side": "RIGHT", "body": "range"}]
        self.bundle(findings=[{**self.WARN[0], "side": "LEFT"}], comments=crossing)
        r = self.post(STUB_POST="reject422")
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)
        self.assertIn("status: failed", self.one_line(r))
        self.assertEqual(sum("-X POST" in c for c in self.gh_calls()), 1)
        rows = self.ledger()
        self.assertEqual([x["status"] for x in rows], ["post_failed"])
        self.assertNotIn("transient", rows[0])
        self.assertTrue(self.ctx.exists())


class CheckMode(PostBase):
    """#954: `post.sh CTX --check` runs the file checks of a post and nothing else."""

    def check(self):
        r = self.post("--check", waits=False)
        self.assertEqual(self.gh_calls(), [], "--check makes no gh call")
        self.assertEqual(self.ledger(), [], "--check writes no ledger row")
        self.assertIsNone(self.posted(), "--check posts nothing")
        self.assertTrue(self.ctx.exists() and (self.ctx / "kb.json").exists(), "--check keeps the bundle")
        return r

    def test_a_bundle_the_post_accepts_passes_with_one_line(self):
        self.config(approve_on_clean="live")
        self.bundle(body="Checked: a.py, correctness.")
        r = self.check()
        self.assertEqual((r.returncode, self.one_line(r).split(" - ")[0]), (0, "check ok"), r.stdout + r.stderr)

    def test_a_kb_bullet_above_500_characters_exits_2_and_names_it(self):
        self.config(approve_on_clean="live")
        self.bundle(kb={"bullets": ["- **ok** — short.", "- **long** — " + "x" * 500]})
        r = self.check()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("at most 500 characters (bullet #2 has 513 characters", self.one_line(r))

    def test_an_approve_body_above_300_characters_or_3_lines_exits_2_and_names_it(self):
        self.config(approve_on_clean="live")
        for body, cause in (("Checked: " + "x" * 300, "a body over 300 characters"),
                            ("a\nb\nc\nd", "a body over 3 lines")):
            with self.subTest(cause=cause):
                self.bundle(body=body)
                r = self.check()
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(cause, self.one_line(r))

    def test_the_body_limit_applies_only_where_the_post_sends_an_approve(self):
        long = "Checked: " + "x" * 300
        unanchored = [{"n": 1, "sev": "WARN", "class": "correctness", "finding": "f", "evidence": "e", "comment": "c", "decision": None}]
        for aoc, findings in (("off", None), ("shadow", None), ("live", unanchored)):
            with self.subTest(approve_on_clean=aoc, findings=bool(findings)):
                self.config(approve_on_clean=aoc)
                self.bundle(body=long, findings=findings)
                r = self.check()
                self.assertEqual((r.returncode, self.one_line(r).split(" - ")[0]), (0, "check ok"), r.stdout + r.stderr)

    WARN = [{"n": 1, "sev": "WARN", "class": "correctness", "path": "a.py", "line": 2, "side": "RIGHT", "finding": "f",
             "evidence": "e", "comment": "Why `y` here?", "decision": None}]
    INLINE = [{"path": "a.py", "line": 2, "side": "RIGHT", "body": "Why `y` here?"}]
    # (name, approve_on_clean, findings, comments, body, a phrase of the one cause line): one case per wording rule (#969)
    WORDING = (("approve_attribution", "live", None, None, "auto-approved by a bot", "attribution wording"),
               ("empty_comment", "off", None, None, "", "empty COMMENT review"),
               ("checked_and_fine_approve", "live", None, None, "Checked and fine", "Checked and fine"),
               ("checked_and_fine_comment", "off", None, None, "Checked and fine", "Checked and fine"),
               ("not_checked_ci", "off", None, None, "Not checked: CI is still pending", "Not checked"),
               ("long_body_beside_inline", "off", WARN, INLINE, "Checked: " + "x" * 300, "beside 1 inline comment"))

    def test_a_body_the_post_refuses_for_its_wording_exits_2_and_names_the_cause(self):
        for name, aoc, findings, comments, body, cause in self.WORDING:
            with self.subTest(rule=name):
                self.config(approve_on_clean=aoc)
                self.bundle(findings=findings, comments=comments, body=body)
                r = self.check()
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(cause, self.one_line(r))

    def test_the_check_and_the_post_agree_on_each_wording_rule(self):
        for name, aoc, findings, comments, body, cause in self.WORDING:
            with self.subTest(rule=name):
                self.config(approve_on_clean=aoc)
                self.bundle(findings=findings, comments=comments, body=body)
                (self.tmp / "gh.log").unlink(missing_ok=True)  # the previous case's post made reads; the check makes none
                c = self.check()
                p = self.post(waits=False)
                self.assertEqual((c.returncode, p.returncode), (2, 2), c.stdout + c.stderr + p.stdout + p.stderr)
                self.assertIn(cause, p.stdout + p.stderr)
                self.assertIn(cause, c.stdout)

    def test_an_empty_body_fails_the_check_for_an_approve_too(self):
        # not a WORDING case: with a passing gate the post would send this APPROVE; the check cannot know the gate's verdict
        self.config(approve_on_clean="live")
        self.bundle(body="")
        r = self.check()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("empty COMMENT review", self.one_line(r))

    def test_the_wording_rules_that_bind_only_an_approve_do_not_bind_a_comment(self):
        self.config(approve_on_clean="off")
        self.bundle(body="auto-approved by a bot, a\nb\nc\nd")
        r = self.check()
        self.assertEqual((r.returncode, self.one_line(r).split(" - ")[0]), (0, "check ok"), r.stdout + r.stderr)

    def test_the_body_limit_needs_mode_live_as_the_post_does(self):
        for mode, rc in (("shadow", 0), ("live", 2)):
            with self.subTest(mode=mode):
                self.config(mode=mode, approve_on_clean="live")
                self.bundle(body="Checked: " + "x" * 300)
                self.assertEqual(self.check().returncode, rc)

    def test_a_config_value_the_post_refuses_is_refused_by_the_check(self):
        self.config(approve_on_clean="sometimes")
        self.bundle(body="Checked: a.py.")
        r = self.check()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("auto_comment.approve_on_clean is 'sometimes'", self.one_line(r))

    def test_the_old_checks_still_refuse_in_check_mode(self):
        self.bundle(draft_head="0" * 40)
        self.assertEqual(self.check().returncode, 2)

    def test_check_takes_no_other_mode(self):
        r = self.post("--check", "--interactive", waits=False)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)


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
        self.assertEqual([x["status"] for x in self.ledger()], ["reviewed", "kb_flush"])
        self.assertFalse(self.ctx.exists())

    def test_a_walked_range_keeps_its_start_line(self):
        self.bundle(findings=[{"n": 1, "sev": "NIT", "path": "a.py", "line": 3, "side": "RIGHT", "start_line": 2,
                               "start_side": "RIGHT", "comment": "suggestion: z", "decision": "post"}])
        (self.ctx / "walk.json").write_text(json.dumps({"event": "COMMENT", "body_draft": "", "ff_redirects": []}))
        r = self.post("--interactive")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("a.py:2[RIGHT]-3 [RIGHT]", r.stdout)
        c = json.loads((self.ctx / "request.json").read_text())["comments"][0]
        self.assertEqual((c["start_line"], c["start_side"]), (2, "RIGHT"))

    def test_post_records_body_for_an_unanchored_finding_and_posts_the_anchored_one(self):
        # walk.md § 5: `--post` records `post` for a finding with a path and line, `body` for one without (#783 fix 2)
        f1 = {"n": 1, "sev": "WARN", "path": "a.py", "line": 2, "side": "RIGHT", "comment": "Why y?", "decision": "post"}
        f2 = {"n": 2, "sev": "WARN", "comment": "The release note is missing.", "decision": "body"}
        self.bundle(findings=[f1, f2])
        (self.ctx / "walk.json").write_text(json.dumps({"event": "COMMENT", "body_draft": "The release note is missing.",
                                                        "ff_redirects": []}))
        r = self.post("--interactive")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        req = json.loads((self.ctx / "request.json").read_text())
        self.assertEqual([(c["path"], c["line"]) for c in req["comments"]], [("a.py", 2)])
        self.assertEqual(req["body"], "The release note is missing.")
        self.bundle(findings=[f1, {**f2, "decision": "post"}])  # the old `post for every finding` is still refused
        (self.ctx / "walk.json").write_text(json.dumps({"event": "COMMENT", "body_draft": "", "ff_redirects": []}))
        r = self.post("--interactive")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("#2 are to be posted but lack path, line or comment", self.one_line(r))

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
        for kw, needle in ((dict(coverage={"unreadable": None}), "coverage.unreadable is not a list"),
                           (dict(coverage={"unreadable": "big.sql"}), "coverage.unreadable is not a list")):
            with self.subTest(needle=needle, cov=kw):  # an unreadable record of an unknown shape fails closed
                self.bundle(**kw)
                self.assertEqual(self.preview("--auto").returncode, 8)
                r = self.gate()
                self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
                self.assertIn(needle, r.stderr)
                self.config()
        self.bundle()
        bj = json.loads((self.ctx / "bundle.json").read_text())
        (self.ctx / "bundle.json").write_text(json.dumps({k: v for k, v in bj.items() if k != "coverage"}))
        for flags in (("--auto",), None):  # no coverage record (an older fetch-context.sh) fails closed on both paths
            with self.subTest(no_coverage=flags):
                r = self.preview(*flags) if flags else self.gate()
                self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
                self.assertIn("bundle.json has no coverage record", r.stderr)
                self.config()
        for key, val in (("pr", PR + 1), ("head", "d" * 40), ("repo", "acme/other")):
            with self.subTest(foreign=key):  # a bundle.json of another PR or head shows nothing about this one
                (self.ctx / "bundle.json").write_text(json.dumps({**bj, "manifest": {**bj["manifest"], key: val}}))
                r = self.preview("--auto")
                self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
                self.assertIn("bundle.json is not this PR's bundle", r.stderr)
                r = self.gate()
                self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
                self.assertIn("bundle.json is not this PR's bundle", r.stderr)
                self.config()
        for bad in (["big.sql"], [{"reason": "too large"}], [{"path": ""}], [None]):
            with self.subTest(unreadable=bad):  # an entry that names no path fails closed, on both paths
                self.bundle(coverage={"unreadable": bad})
                r = self.preview("--auto")
                self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
                self.assertIn("that name no path", r.stderr)
                r = self.gate()
                self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
                self.assertIn("that name no path", r.stderr)
                self.config()
        (self.ctx / "bundle.json").unlink()
        r = self.preview("--auto")
        self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
        self.assertIn("no bundle.json beside the request", r.stderr)



class MovedHead(PostBase):
    """W6 of the pre-ready review: in one `post` run the head is read again right before every POST."""

    def kit_with_eligible_trivial_check(self):
        kit = self.tmp / "kit"
        scripts = kit / "skills" / "pr-review" / "scripts"
        scripts.mkdir(parents=True)
        (kit / "skills" / "_lib").symlink_to(KIT / "skills" / "_lib")
        (kit / "context-db").symlink_to(KIT / "context-db")
        for name in ("submit-review.sh", "ledger-append.sh"):
            (scripts / name).symlink_to(SCRIPTS / name)
        (scripts / "trivial-check.py").write_text('print(\'{"eligible": true, "class": "docs", "reasons": []}\')\n')
        return scripts / "submit-review.sh"

    def test_a_head_that_moves_after_the_gate_posts_nothing_on_any_route(self):
        submit = self.kit_with_eligible_trivial_check()
        for route in ("ac_off", "ac_shadow", "ac_live", "auto"):
            with self.subTest(route=route):
                for f in ("posted.json", "moved"):
                    (self.stub / f).unlink(missing_ok=True)
                led = self.state / "ledger.jsonl"
                led.unlink(missing_ok=True)
                self.put_stub("pr.json", {"head": {"sha": HEAD}, "base": {"sha": BASE, "ref": "main"}, "state": "open",
                                          "user": {"login": "alice"}, "draft": False, "mergeable_state": "clean"})
                self.config(approve_on_clean={"ac_off": "off", "ac_shadow": "shadow"}.get(route, "live"))
                self.bundle(body="Checked: a.py.")
                if route == "auto":
                    req = self.ctx / "request.json"
                    req.write_text(json.dumps({"event": "APPROVE", "body": "Checked: a.py.", "comments": []}))
                    r = subprocess.run(["bash", str(submit), "post", "--auto", "--repo", REPO, "--pr", str(PR), "--head", HEAD,
                                        "--request", str(req)], env=self.env(STUB_MOVE="1"), capture_output=True, text=True,
                                       timeout=120)
                else:
                    r = self.post(STUB_MOVE="1")
                self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
                self.assertIsNone(self.posted(), "nothing is posted on a moved head")
                self.assertIn("head moved", r.stdout + r.stderr)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash") and shutil.which("flock"), "jq, bash, flock needed")
class RealCtx(PostBase):
    """W1 of the pre-ready review: the flush against the ctx-store release the kit pins, in a temp store."""

    def setUp(self):
        super().setUp()
        import sys
        sys.path.insert(0, str(KIT / "context-db" / "bin"))
        import ctx_adapter
        self.real = ctx_adapter.pinned_dir() / "ctx"
        if not (self.real.is_file() and os.access(self.real, os.X_OK)):
            self.skipTest(f"the pinned ctx-store {ctx_adapter.CTX_VERSION} is not installed here (ctx_adapter.py install)")

    def test_the_flush_lands_in_a_store_with_the_kits_types(self):
        env = self.env(KIT_CTX=str(self.real))
        (self.root / "pr-reviews" / "widgets.md").unlink()  # created by the flush, as on a first review of the repo
        a = subprocess.run(["python3", str(KIT / "context-db" / "bin" / "ctx_adapter.py"), "adopt"], env=env,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(a.returncode, 0, a.stdout + a.stderr)
        self.bundle(findings=Unattended.WARN, comments=Unattended.COMMENT)
        (self.ctx / "traps.json").write_text(json.dumps([{"trap": "tz trap", "result": "hit"}]))  # names the bullet the flush adds
        r = self.post(KIT_CTX=str(self.real))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.one_line(r).endswith(" - KB +1 - last hit +1"), r.stdout)
        row = self.ledger()[-1]  # the review's record: the kb_flush row (N7)
        self.assertEqual((row["status"], row["traps_hit"], row["kb_added"], row["event"]), ("kb_flush", 1, 1, "COMMENT"))
        self.assertFalse(self.ctx.exists())
        sa = list((self.root / "self-assessment" / "inbox").glob("*--pr-reviews.md"))
        self.assertEqual(len(sa), 1)
        text = sa[0].read_text()
        self.assertIn("domain: self-assessment", text)
        self.assertIn(f"[{REPO}#{PR}](https://example.test/review/501) by alice: COMMENT, 1 inline, 1 WARN", text)
        kb = (self.root / "pr-reviews" / "widgets.md").read_text()
        self.assertIn("## Repo-specific traps\n\n- **tz trap**", kb)
        import datetime
        self.assertIn(f"(2026-12-04). [last hit: #{PR}, {datetime.datetime.now(datetime.timezone.utc):%Y-%m-%d}]\n", kb)
        self.assertNotIn("Session log", kb)


if __name__ == "__main__":
    unittest.main()
