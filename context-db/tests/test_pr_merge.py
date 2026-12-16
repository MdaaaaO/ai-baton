"""pr-merge.sh's final gate against a stub `gh` (#89): a repo that requires no review reports `reviewDecision` as "",
which a space split lost (`set -u` then killed the script before any merge). With the `|` split, an empty decision
merges only when each reviewer's latest decisive review allows it (an APPROVED on the current head, no latest
CHANGES_REQUESTED); otherwise it stops for a human. No-bot mode (the env
store's `github.review_bot` is ""), a CLEAN PR, no open threads. Stdlib unittest, no network. Run: make -C
.claude/context-db test."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SCRIPT = KIT / "skills" / "pr-watch" / "pr-merge.sh"
FULL = "a" * 40

GH_STUB = r"""#!/bin/bash
# answers exactly the calls pr-merge.sh makes; every call is logged
echo "$*" >> "$STUB_LOG"
case "$*" in
  *"--json headRefOid,mergeStateStatus,reviewDecision"*)  # join with the separator the -q filter asks for, as gh would
    case "$*" in *'join("|")'*) sep='|' ;; *) sep=' ' ;; esac
    printf '%s%s%s%s%s\n' "${FULL:0:9}" "$sep" "${STUB_STATE:-CLEAN}" "$sep" "$STUB_RD" ;;
  *"--json headRefOid -q .headRefOid[0:9]"*) echo "${FULL:0:9}" ;;
  *"--json headRefOid -q .headRefOid"*) echo "$FULL" ;;
  *"--json mergeStateStatus"*) echo "${STUB_STATE:-CLEAN}" ;;
  "pr checks"*"--required"*)
    [ -n "${STUB_REQ_FAIL:-}" ] && { echo "$STUB_REQ_FAIL" >&2; exit 1; }
    echo "$STUB_REQ"; [ -n "${STUB_CHECKS_RC:-}" ] && exit "$STUB_CHECKS_RC"; exit 0 ;;
  "pr checks"*) echo "$STUB_ALL"; [ -n "${STUB_CHECKS_RC:-}" ] && exit "$STUB_CHECKS_RC"; exit 0 ;;
  *"api graphql"*) echo '{"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":false,"endCursor":null},"nodes":[]}}}}}' ;;
  *"--jq .merged_at"*) echo "${STUB_MERGED_AT:-null}" ;;
  *"/reviews"*) echo "$STUB_REVIEWS" ;;
  "pr merge"*)
    if [ -n "${STUB_MERGE_FAIL:-}" ]; then echo "gh: merge blocked (simulated)" >&2; exit 1; fi
    echo "merged" ;;
  *) echo "stub gh: unexpected call: $*" >&2; exit 9 ;;
esac
"""

# A stub whose mergeStateStatus starts BEHIND and flips to CLEAN once `update-branch` shows up in the call
# log (inspecting the stub's own log is simpler than a second temp file for a one-shot phase transition).
GH_STUB_BEHIND = r"""#!/bin/bash
echo "$*" >> "$STUB_LOG"
state() { grep -q "update-branch" "$STUB_LOG" && echo CLEAN || echo BEHIND; }
case "$*" in
  *"--json headRefOid,mergeStateStatus,reviewDecision"*)
    case "$*" in *'join("|")'*) sep='|' ;; *) sep=' ' ;; esac
    printf '%s%s%s%s%s\n' "${FULL:0:9}" "$sep" "$(state)" "$sep" "$STUB_RD" ;;
  *"--json headRefOid -q .headRefOid[0:9]"*) echo "${FULL:0:9}" ;;
  *"--json headRefOid -q .headRefOid"*) echo "$FULL" ;;
  *"--json mergeStateStatus"*) state ;;
  *"api graphql"*) echo '{"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":false,"endCursor":null},"nodes":[]}}}}}' ;;
  *"--jq .merged_at"*) echo "${STUB_MERGED_AT:-null}" ;;
  *"-X PUT"*"update-branch"*) exit 0 ;;
  *"-X DELETE"*"requested_reviewers"*) if [ -n "${STUB_DELETE_FAIL:-}" ]; then echo "gh: HTTP 422 simulated (bot login refused as reviewer)" >&2; exit 1; fi; exit 0 ;;
  *"-X POST"*"requested_reviewers"*) exit 0 ;;
  *"pulls/7/reviews?per_page=100"*) echo "$STUB_REVIEWS" ;;
  "pr merge"*) echo "merged" ;;
  *) echo "stub gh: unexpected call: $*" >&2; exit 9 ;;
esac
"""

# Bot mode, CLEAN + APPROVED, for phase 1's request: STUB_PENDING is the requested_reviewers listing (one login per line),
# STUB_PENDING_FAIL fails that read, STUB_POST_FAIL refuses the POST. The verdict comes from STUB_REVIEWS; the counters
# count the reviews reads (= phase 1 polls): STUB_GREEN_AT=n posts a green verdict from poll n on, STUB_PENDING_AT=n lists
# the bot as pending from poll n on, STUB_MOVE_AT=n moves the head from poll n on.
GH_STUB_BOT = r"""#!/bin/bash
echo "$*" >> "$STUB_LOG"
case "$*" in
  *"--json mergeStateStatus"*) echo CLEAN ;;
  *"--json headRefOid,mergeStateStatus,reviewDecision"*)
    printf '%s|CLEAN|APPROVED\n' "${FULL:0:9}" ;;
  *"--json headRefOid -q .headRefOid[0:9]"*)
    polls=$(grep -c "reviews?per_page=100" "$STUB_LOG")
    if [ -n "${STUB_MOVE_AT:-}" ] && [ "$polls" -ge "$STUB_MOVE_AT" ]; then echo "bbbbbbbbb"; else echo "${FULL:0:9}"; fi ;;
  *"--json headRefOid -q .headRefOid"*) echo "$FULL" ;;
  *"api graphql"*) echo '{"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":false,"endCursor":null},"nodes":[]}}}}}' ;;
  *"--jq .merged_at"*) echo "2026-01-01T12:00:00Z" ;;
  *"-X DELETE"*"requested_reviewers"*) exit 0 ;;
  *"-X POST"*"requested_reviewers"*) if [ -n "${STUB_POST_FAIL:-}" ]; then echo "gh: HTTP 422 simulated" >&2; exit 1; fi; exit 0 ;;
  *"pulls/7/requested_reviewers"*)
    [ -n "${STUB_PENDING_FAIL:-}" ] && { echo "gh: HTTP 500 simulated" >&2; exit 1; }
    polls=$(grep -c "reviews?per_page=100" "$STUB_LOG")
    if [ -n "${STUB_PENDING_AT:-}" ] && [ "$polls" -ge "$STUB_PENDING_AT" ]; then echo "test-review-bot"; else printf '%s' "${STUB_PENDING:-}"; fi ;;
  *"pulls/7/reviews?per_page=100"*)
    polls=$(grep -c "reviews?per_page=100" "$STUB_LOG")
    if [ -n "${STUB_GREEN_AT:-}" ] && [ "$polls" -ge "$STUB_GREEN_AT" ]; then echo "$STUB_GREEN"; else echo "$STUB_REVIEWS"; fi ;;
  "pr merge"*) echo "merged" ;;
  *) echo "stub gh: unexpected call: $*" >&2; exit 9 ;;
esac
"""


# A no-op `sleep` first on the test's PATH keeps every call and its retry or poll, without the wait (the pattern of
# test_pr_review_voice.py); the shim run that justified it is in the PR body.
def no_wait(bin_dir: Path) -> None:
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "sleep").chmod(0o755)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class EmptyReviewDecision(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prmerge-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"
        env_dir.mkdir(parents=True)
        (env_dir / "config.json").write_text(json.dumps({"github": {"review_bot": "", "sandbox_token_prefix": ""}}))
        self.log = self.tmp / "gh.log"

    def run_merge(self, rd: str, reviews: list | None = None, *, merge_fail: bool = False,
                  extra: dict | None = None, merged_at: str | None = "2026-01-01T12:00:00Z",
                  repo: str = "o/r") -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k not in ("PR_WATCH_BOT_LOGIN", "GH_TOKEN")}
        env.update(PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                   STUB_LOG=str(self.log), STUB_RD=rd, STUB_REVIEWS=json.dumps(reviews or []), FULL=FULL,
                   STUB_MERGED_AT=merged_at or "null", STUB_MERGE_FAIL="1" if merge_fail else "")
        env.update(extra or {})
        return subprocess.run(["bash", str(SCRIPT), repo, "7"], env=env, capture_output=True, text=True, timeout=60)

    def test_the_bot_is_off_for_one_repo_and_on_for_a_second(self):
        # fails on origin/main: the machine-wide github.review_bot decided for every repo, so o/r waited for a verdict
        (self.tmp / "ws" / ".context" / "reference" / "env" / "config.json").write_text(json.dumps(
            {"github": {"review_bot": "test-review-bot", "review_bots": {"o/r": ""}, "sandbox_token_prefix": ""}}))
        approval = [self.review("ann", "APPROVED", "2026-01-01T10:00:00Z")]
        off = self.run_merge("APPROVED", approval)
        self.assert_merged(off)
        self.assertIn("no-bot mode", off.stdout)
        self.assertNotIn("test-review-bot", off.stdout)
        green = {"user": {"login": "test-review-bot"}, "commit_id": FULL, "body": "### Assessment: 🟢 fine"}
        on = self.run_merge("APPROVED", approval + [green], repo="o/second")
        self.assert_merged(on)
        self.assertIn("bot mode — gating on test-review-bot", on.stdout)

    def test_a_bad_review_bots_entry_is_an_error_line_never_no_bot_mode(self):
        (self.tmp / "ws" / ".context" / "reference" / "env" / "config.json").write_text(json.dumps(
            {"github": {"review_bot": "", "review_bots": {"o/r": 5}, "sandbox_token_prefix": ""}}))
        r = self.run_merge("APPROVED", [self.review("ann", "APPROVED", "2026-01-01T10:00:00Z")])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("ERROR o/r#7", r.stdout)
        self.assertNotIn("no-bot mode", r.stdout)
        self.assertNotIn("pr merge", self.calls())

    def test_a_repo_with_no_entry_uses_the_machine_wide_bot(self):
        (self.tmp / "ws" / ".context" / "reference" / "env" / "config.json").write_text(json.dumps(
            {"github": {"review_bot": "test-review-bot", "review_bots": {"o/other": ""}, "sandbox_token_prefix": ""}}))
        green = {"user": {"login": "test-review-bot"}, "commit_id": FULL, "body": "### Assessment: 🟢 fine"}
        r = self.run_merge("APPROVED", [self.review("ann", "APPROVED", "2026-01-01T10:00:00Z"), green])
        self.assert_merged(r)
        self.assertIn("bot mode — gating on test-review-bot", r.stdout)

    @staticmethod
    def review(user: str, state: str, at: str, commit: str = FULL) -> dict:
        return {"user": {"login": user}, "state": state, "submitted_at": at, "commit_id": commit}

    def calls(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def assert_merged(self, r):
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("MERGED on", r.stdout)
        self.assertIn("pr merge 7", self.calls())
        self.assertIn("--jq .merged_at", self.calls())

    def assert_stopped(self, r, decision: str):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"decision '{decision}'", r.stdout)
        self.assertNotIn("pr merge", self.calls())

    def test_empty_decision_with_an_approval_on_head_merges(self):
        r = self.run_merge("", [self.review("ann", "APPROVED", "2026-01-01T10:00:00Z"),
                                self.review("ann", "COMMENTED", "2026-01-01T11:00:00Z")])  # a later comment decides nothing
        self.assert_merged(r)
        self.assertNotIn("unbound variable", r.stderr)

    def test_empty_decision_without_an_approval_needs_a_human(self):
        self.assert_stopped(self.run_merge("", []), "NONE")

    def test_an_approval_on_an_older_head_does_not_count(self):
        self.assert_stopped(self.run_merge("", [self.review("ann", "APPROVED", "2026-01-01T10:00:00Z", "b" * 40)]), "NONE")

    def test_a_reviewers_later_change_request_on_the_same_head_blocks(self):
        # review of #108: counting APPROVED objects merged a PR its reviewer had just rejected without a new push
        r = self.run_merge("", [self.review("ann", "APPROVED", "2026-01-01T10:00:00Z"),
                                self.review("ann", "CHANGES_REQUESTED", "2026-01-01T11:00:00Z"),
                                self.review("bob", "APPROVED", "2026-01-01T12:00:00Z")])
        self.assert_stopped(r, "CHANGES_REQUESTED")

    # #950: UNSTABLE + APPROVED merges on the required checks alone. `gh pr checks` exits 8 while a check is pending,
    # so the stub does too: the JSON decides, not the exit status. Each test below fails on the script before #950.
    def unstable(self, req, allc, **kw):
        self.no_wait()
        return self.run_merge("APPROVED", extra=dict(
            STUB_STATE="UNSTABLE", STUB_REQ=json.dumps(req), STUB_ALL=json.dumps(allc), STUB_CHECKS_RC="8", **kw))

    def no_wait(self):
        no_wait(self.tmp / "bin")

    def test_unstable_with_green_required_checks_merges_and_names_the_rest(self):
        req = [{"name": "ci", "bucket": "pass"}]
        r = self.unstable(req, req + [{"name": "visual-review", "bucket": "pending"}, {"name": "lint", "bucket": "pass"}])
        self.assert_merged(r)
        self.assertIn("visual-review (pending)", r.stdout)
        self.assertNotIn("lint", r.stdout)

    def test_unstable_with_a_failed_required_check_does_not_merge(self):
        req = [{"name": "ci", "bucket": "fail"}]
        r = self.unstable(req, req)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("required check failed", r.stdout)
        self.assertNotIn("pr merge", self.calls())

    def test_unstable_with_a_pending_required_check_keeps_waiting_and_does_not_merge(self):
        req = [{"name": "ci", "bucket": "pending"}]
        r = self.unstable(req, req)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("not green yet"), 1)  # once, not on each of the 60 passes
        self.assertNotIn("pr merge", self.calls())

    def test_unstable_with_a_failed_read_says_so_and_does_not_merge(self):
        r = self.unstable([], [], STUB_REQ_FAIL="gh: unknown flag: --json")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)  # polls on to the deadline, as before
        self.assertEqual(r.stdout.count("required-checks read failed"), 1)  # printed once, not per pass
        self.assertIn("unknown flag", r.stdout)
        self.assertNotIn("pr merge", self.calls())

    def test_unstable_without_required_checks_waits_for_clean_and_never_merges(self):
        r = self.unstable([], [], STUB_REQ_FAIL="no required checks reported on the 'b' branch")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("no required checks are configured: waiting for CLEAN"), 1)
        self.assertNotIn("pr merge", self.calls())

    def test_it_states_that_it_counts_as_the_watch_for_the_pr(self):
        # #351: session-register step 4 skips the separate watcher for a PR driven to merge here
        r = self.run_merge("APPROVED")
        self.assert_merged(r)
        self.assertIn("pr-merge: watching o/r#7 until merge \u2014 no separate pr-watch needed", r.stdout)
        self.assertNotIn("watch ends", r.stdout + r.stderr)  # a merged PR needs no re-arm

    def test_required_review_approved_merges_without_the_lookup(self):
        r = self.run_merge("APPROVED")
        self.assert_merged(r)
        self.assertNotIn("/reviews", self.calls())

    def test_a_failed_merge_call_exits_nonzero_not_zero(self):
        # `gh pr merge`'s own exit status decides this, not the exit status of a `tail` piped after it — the
        # piped form reported "MERGE ATTEMPTED" and exited 0 whether or not the merge actually went through.
        r = self.run_merge("APPROVED", merge_fail=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("MERGE FAILED", r.stdout)
        self.assertNotIn("MERGED on", r.stdout)
        # #351: no watcher is left behind silently, and the line is on stdout (what the Monitor reads)
        self.assertIn("pr-merge: watch ends (exit 1) \u2014 re-arm pr-watch", r.stdout)
        self.assertNotIn("watch ends", r.stderr)

    def test_a_reported_success_without_merged_at_is_not_read_as_merged(self):
        r = self.run_merge("APPROVED", merged_at=None)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("merged_at is still unset", r.stdout)
        self.assertNotIn("MERGED on", r.stdout)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class ForceReviewOnBehind(unittest.TestCase):
    """The BEHIND path: once `update-branch` has run, re-requesting the bot's review removes then
    re-adds it as a requested reviewer (DELETE, then POST `pulls/N/requested_reviewers`) instead of flipping
    the PR to draft and back (`gh pr ready --undo` / `gh pr ready`) — that toggle is visible to every other
    reviewer and cancels a `ready_for_review`-triggered run for no benefit here. Exercises the real BEHIND ->
    update-branch -> re-request -> CLEAN sequence, so its stub PATH holds a no-op `sleep` for the script's one
    `sleep 30` between the update-branch call and the re-check."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prmerge-behind-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB_BEHIND)
        gh.chmod(0o755)
        no_wait(self.tmp / "bin")
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"
        env_dir.mkdir(parents=True)
        (env_dir / "config.json").write_text(json.dumps({"github": {"review_bot": "test-review-bot", "sandbox_token_prefix": ""}}))
        self.log = self.tmp / "gh.log"

    def calls(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def test_behind_re_requests_the_bot_instead_of_toggling_draft(self):
        reviews = json.dumps([{"user": {"login": "test-review-bot"}, "commit_id": FULL,
                               "body": "### Assessment: 🟢 looks good"}])
        env = {k: v for k, v in os.environ.items() if k not in ("PR_WATCH_BOT_LOGIN", "GH_TOKEN")}
        env.update(PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                   STUB_LOG=str(self.log), STUB_REVIEWS=reviews, FULL=FULL, STUB_RD="APPROVED",
                   STUB_MERGED_AT="2026-01-01T12:00:00Z")
        r = subprocess.run(["bash", str(SCRIPT), "o/r", "7"], env=env, capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("MERGED on", r.stdout)
        calls = self.calls()
        self.assertIn("update-branch", calls)
        self.assertIn("-X DELETE repos/o/r/pulls/7/requested_reviewers", calls)
        self.assertIn("-X POST repos/o/r/pulls/7/requested_reviewers", calls)
        self.assertNotIn("pr ready", calls)

    def test_a_refused_re_request_stops_instead_of_waiting_out_the_verdict_timeout(self):
        # `force_review` used to ignore both `gh api` calls' exit status, so a refused
        # (DELETE 422) re-request went unreported and the script sat in `wait_verdict`'s up-to-40-minute
        # loop before giving up with exit 3. The guard is the asserts below: the `reviews` call count and
        # no POST (the `sleep` is a no-op here, so the loop is bounded by its 40 tries, not by a clock).
        reviews = json.dumps([{"user": {"login": "test-review-bot"}, "commit_id": FULL,
                               "body": "### Assessment: 🟢 looks good"}])
        env = {k: v for k, v in os.environ.items() if k not in ("PR_WATCH_BOT_LOGIN", "GH_TOKEN")}
        env.update(PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                   STUB_LOG=str(self.log), STUB_REVIEWS=reviews, FULL=FULL, STUB_RD="APPROVED",
                   STUB_MERGED_AT="2026-01-01T12:00:00Z", STUB_DELETE_FAIL="1")
        # the script's one `sleep 30` is a no-op here (BEHIND -> update-branch -> re-check) like the sibling test above;
        # the `timeout=` is only a backstop against a hang.
        r = subprocess.run(["bash", str(SCRIPT), "o/r", "7"], env=env, capture_output=True, text=True, timeout=45)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("ERROR o/r#7", r.stdout)
        self.assertIn("re-request to test-review-bot failed", r.stdout)
        self.assertNotIn("MERGED", r.stdout)
        calls = self.calls()
        # phase 1's wait_verdict runs once; a fixed force_review returns before phase 2 ever calls wait_verdict again
        self.assertEqual(calls.count("pulls/7/reviews?per_page=100"), 1, calls)
        self.assertNotIn("-X POST repos/o/r/pulls/7/requested_reviewers", calls)  # DELETE failed — POST never attempted


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class Phase1BotRequest(unittest.TestCase):
    """Phase 1 asks for the bot's review once when the head has no verdict and no pending request."""
    GREEN = [{"user": {"login": "test-review-bot"}, "commit_id": FULL, "body": "### Assessment: 🟢 fine"}]

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prmerge-p1-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB_BOT)
        gh.chmod(0o755)
        no_wait(self.tmp / "bin")
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"
        env_dir.mkdir(parents=True)
        (env_dir / "config.json").write_text(json.dumps({"github": {"review_bot": "test-review-bot", "sandbox_token_prefix": ""}}))
        self.log = self.tmp / "gh.log"

    def run_merge(self, reviews, pin=None, **extra):
        env = {k: v for k, v in os.environ.items() if k not in ("PR_WATCH_BOT_LOGIN", "GH_TOKEN")}
        env.update(PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                   STUB_LOG=str(self.log), STUB_REVIEWS=json.dumps(reviews), FULL=FULL)
        env.update(extra)
        args = ["bash", str(SCRIPT), "o/r", "7"] + ([pin] if pin else [])
        return subprocess.run(args, env=env, capture_output=True, text=True, timeout=60)

    def calls(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def polls(self) -> int:
        return self.calls().count("pulls/7/reviews?per_page=100")

    def test_dw1_after_the_grace_period_with_no_verdict_and_no_pending_request_requests_once(self):
        # fails on origin/main: phase 1 only waited, so no DELETE/POST was ever sent and the wait ran its 40 tries
        r = self.run_merge([], STUB_PENDING="")
        calls = self.calls()
        self.assertEqual(calls.count("-X DELETE repos/o/r/pulls/7/requested_reviewers"), 1, calls)
        self.assertEqual(calls.count("-X POST repos/o/r/pulls/7/requested_reviewers"), 1, calls)
        self.assertEqual(r.stdout.count(f"phase 1: no bot request on {FULL[:9]} — re-requested"), 1, r.stdout)
        self.assertIn("TIMEOUT", r.stdout)  # the stub never posts a verdict: the wait itself is unchanged
        self.assertEqual(self.polls(), 40, calls)  # the grace polls count against the 40 tries
        # the request came after the 11th poll: ten polls of looking only
        before = calls.split("-X DELETE")[0]
        self.assertEqual(before.count("pulls/7/reviews?per_page=100"), 11, before)

    def test_dw2_a_pending_request_gets_no_re_request_and_the_wait_goes_on(self):
        r = self.run_merge([], STUB_PENDING="other\nTest-Review-Bot\n")
        calls = self.calls()
        self.assertNotIn("-X DELETE", calls)
        self.assertNotIn("-X POST", calls)
        self.assertNotIn("re-requested", r.stdout)
        self.assertIn("TIMEOUT", r.stdout)
        self.assertEqual(self.polls(), 40, calls)

    def test_a_verdict_on_the_third_poll_gets_no_request(self):
        green = json.dumps(self.GREEN)
        r = self.run_merge([], STUB_GREEN_AT="3", STUB_GREEN=green)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("-X DELETE", self.calls())
        self.assertNotIn("re-requested", r.stdout)

    def test_a_bot_pending_during_the_grace_period_gets_no_request(self):
        r = self.run_merge([], STUB_PENDING_AT="4")
        self.assertNotIn("-X DELETE", self.calls())
        self.assertNotIn("re-requested", r.stdout)
        self.assertEqual(self.polls(), 40)

    def test_a_head_that_moves_during_the_grace_period_ends_the_run(self):
        r = self.run_merge([], STUB_MOVE_AT="3")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("HEAD MOVED to bbbbbbbbb while waiting on", r.stdout)
        self.assertNotIn("-X DELETE", self.calls())

    def test_a_failed_read_of_the_pending_requests_is_an_error_line_not_a_wait(self):
        r = self.run_merge([], STUB_PENDING_FAIL="1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("ERROR o/r#7", r.stdout)
        self.assertNotIn("-X DELETE", self.calls())

    def test_a_refused_request_is_printed_and_the_wait_goes_on(self):
        # Decided: some bots review by a workflow and cannot be requested; the refusal must not end a run that waited before
        r = self.run_merge([], STUB_POST_FAIL="1")
        self.assertFalse([l for l in r.stdout.splitlines() if l.startswith("ERROR")], r.stdout)
        self.assertIn("was refused (gh: HTTP 422 simulated) — waiting for a review as before", r.stdout)
        self.assertNotIn("re-requested", r.stdout)
        self.assertIn("TIMEOUT", r.stdout)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)

    def test_a_pinned_head_allows_the_request(self):
        r = self.run_merge([], pin=FULL[:12], STUB_PENDING="")
        self.assertIn("re-requested", r.stdout)
        self.assertEqual(self.calls().count("-X POST"), 1)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class HeadPin(unittest.TestCase):
    """The optional third argument pins the run to the head a READY line named: a different head refuses before
    anything is changed, a BEHIND PR stops instead of running update-branch, and the merge carries
    `--match-head-commit`. Without the pin the run is what it always was."""

    OTHER = "b" * 40

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prmerge-pin-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        no_wait(self.tmp / "bin")
        self.log = self.tmp / "gh.log"
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"
        env_dir.mkdir(parents=True)
        (env_dir / "config.json").write_text(json.dumps({"github": {"review_bot": "", "sandbox_token_prefix": ""}}))

    def run_merge(self, stub: str, *pin: str) -> subprocess.CompletedProcess:
        gh = self.tmp / "bin" / "gh"
        gh.write_text(stub)
        gh.chmod(0o755)
        env = {k: v for k, v in os.environ.items() if k not in ("PR_WATCH_BOT_LOGIN", "GH_TOKEN")}
        env.update(PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                   STUB_LOG=str(self.log), STUB_RD="APPROVED", STUB_REVIEWS="[]", FULL=FULL,
                   STUB_MERGED_AT="2026-01-01T12:00:00Z")
        return subprocess.run(["bash", str(SCRIPT), "o/r", "7", *pin], env=env, capture_output=True, text=True, timeout=60)

    def calls(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def test_dw4_a_different_head_refuses_before_any_update_branch_or_merge(self):
        r = self.run_merge(GH_STUB_BEHIND, self.OTHER)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("HEAD differs from the pinned", r.stdout)
        self.assertNotIn("update-branch", self.calls())
        self.assertNotIn("pr merge", self.calls())

    def test_an_empty_pin_refuses_before_any_write(self):
        r = self.run_merge(GH_STUB_BEHIND, "")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("expected head argument is empty", r.stdout)
        self.assertNotIn("update-branch", self.calls())
        self.assertNotIn("pr merge", self.calls())

    def test_dw4_a_malformed_pin_refuses_too(self):
        r = self.run_merge(GH_STUB, "not-a-sha")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("is not a hex sha", r.stdout)
        self.assertNotIn("pr merge", self.calls())

    def test_dw5_a_pinned_behind_pr_stops_without_update_branch(self):
        r = self.run_merge(GH_STUB_BEHIND, FULL[:12])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("BEHIND with the head pinned", r.stdout)
        self.assertNotIn("update-branch", self.calls())
        self.assertNotIn("pr merge", self.calls())

    def test_dw5_a_pinned_clean_pr_merges_with_match_head_commit(self):
        r = self.run_merge(GH_STUB, FULL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("MERGED on", r.stdout)
        self.assertIn(f"pr merge 7 --repo o/r --squash --match-head-commit {FULL}", self.calls())

    def test_a_plain_call_without_the_pin_merges_without_a_head_match(self):
        r = self.run_merge(GH_STUB)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("match-head-commit", self.calls())
        self.assertNotIn("pinned", r.stdout)


if __name__ == "__main__":
    unittest.main()
