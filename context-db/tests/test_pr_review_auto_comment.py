"""submit-review.sh's `--auto-comment` flag — the unattended auto-COMMENT path for direct review
requests (`pr-review/SKILL.md` § "Unattended auto-COMMENT path for direct review requests"): opt-in via
`auto_comment.mode` (default `off`), COMMENT-only, refused on the user's own PR unless PR_REVIEW_ALLOW_OWN=1
(then COMMENT only, #657). Mirrors the existing
`--auto` (trivial-approve) gate shape but for this new path.

Against a stub `gh` on PATH — no network. Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SUBMIT = KIT / "skills" / "pr-review" / "scripts" / "submit-review.sh"
RUNNER_REF = KIT / "skills" / "pr-review" / "reference" / "runner.md"
REPO = "acme/widgets"
PR = "9"
HEAD = "a" * 40
BASE = "b" * 40
ME = "tester"
REVIEW_ID = 555001

GH_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
[ "$1" = api ] || { echo "stub gh: unexpected call: $*" >&2; exit 9; }
shift
path=""; method=""; accept=""
while [ $# -gt 0 ]; do
  case "$1" in
    -X) method=$2; shift 2 ;;
    --paginate) shift ;;
    -H) accept=$2; shift 2 ;;
    -f|-F) shift 2 ;;
    --input) shift 2 ;;
    *) [ -z "$path" ] && path=$1; shift ;;
  esac
done
case "$path" in
  repos/*/pulls/*/reviews)
    if [ "$method" = "POST" ]; then
      cat >/dev/null   # consume the --input - payload
      printf '{"id": %s, "state": "COMMENTED", "html_url": "%s"}\n' "$STUB_REVIEW_ID" "$STUB_REVIEW_URL"
      exit 0
    fi
    echo "stub gh: unexpected non-POST on $path" >&2; exit 9 ;;
  */pulls/*/reviews\?per_page=100)
    printf '%s\n' "${STUB_REVIEWS_JSON:-[]}"
    exit 0 ;;
  */pulls/*/comments\?per_page=100)
    printf '%s\n' "${STUB_REVIEW_COMMENTS_JSON:-[]}"
    exit 0 ;;
  */pulls/*/files\?per_page=100)
    printf '%s\n' "${STUB_FILES_JSON:-[]}"
    exit 0 ;;
  */pulls/*)
    printf '%s\n' "$STUB_PR_JSON"
    exit 0 ;;
  *) echo "stub gh: unhandled api path: $path" >&2; exit 9 ;;
esac
"""


def pr_json(author: str) -> dict:
    return {"head": {"sha": HEAD}, "base": {"sha": BASE}, "state": "open", "user": {"login": author}}


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class AutoCommentSubmit(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prreview-autocomment-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        self.env_dir = self.tmp / "ws" / ".context" / "reference" / "env"
        self.env_dir.mkdir(parents=True)
        self.env_dir.joinpath("config.json").write_text(json.dumps(
            {"github": {"review_bot": "", "sandbox_token_prefix": ""}}))
        self.state_dir = self.tmp / "ws" / ".context" / "state" / "pr-review"
        self.state_dir.mkdir(parents=True)
        self.log = self.tmp / "gh.log"

    def write_config(self, auto_comment_mode: str, approve_on_clean: str | None = None) -> None:
        auto_comment = {"mode": auto_comment_mode, "prios": [1], "max_per_tick": 3}
        if approve_on_clean is not None:
            auto_comment["approve_on_clean"] = approve_on_clean
        self.state_dir.joinpath("config.json").write_text(json.dumps({
            "footer": "", "submitted_retention_days": 14,
            "auto_approve": {"mode": "off"},
            "auto_comment": auto_comment,
        }))

    def base_env(self, pr_author: str = "alice") -> dict:
        return {
            **{k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")},
            "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"), "WORKSPACE_GITHUB_LOGIN": ME,
            "STUB_LOG": str(self.log),
            "STUB_PR_JSON": json.dumps(pr_json(pr_author)),
            "STUB_REVIEW_ID": str(REVIEW_ID),
            "STUB_REVIEW_URL": f"https://example.test/{REPO}/pull/{PR}#review-{REVIEW_ID}",
            # the post-submit verification GET must already see the review it just POSTed
            "STUB_REVIEWS_JSON": json.dumps([{"id": REVIEW_ID, "state": "COMMENTED",
                                               "html_url": f"https://example.test/{REPO}/pull/{PR}#review-{REVIEW_ID}"}]),
        }

    def write_request(self, name: str, payload: dict) -> str:
        p = self.tmp / name
        p.write_text(json.dumps(payload))
        return str(p)

    def ledger_rows(self) -> list[dict]:
        ledger = self.state_dir / "ledger.jsonl"
        if not ledger.exists():
            return []
        return [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()]

    def posted_reviews(self) -> int:
        """How many review POSTs the stub `gh` saw — what would actually have reached GitHub."""
        if not self.log.exists():
            return 0
        return sum(1 for line in self.log.read_text().splitlines() if "POST" in line and "/reviews" in line)

    def preview(self, req: str, env: dict, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                               "--request", req, "--auto-comment", *extra], env=env,
                              capture_output=True, text=True, timeout=30)

    # --- refusal when mode != live: the default `shadow` mode must never let a post through ---

    def test_refuses_when_auto_comment_mode_is_shadow(self):
        self.write_config(auto_comment_mode="shadow")
        req = self.write_request("req.json", {"event": "COMMENT", "body": "Checked: looks fine.", "comments": []})
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                             "--request", req, "--auto-comment"], env=self.base_env(),
                            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
        self.assertIn("auto_comment.mode", r.stderr)
        self.assertIn("shadow", r.stderr)
        self.assertNotIn("digest:", r.stdout)
        self.assertEqual(self.log.read_text() if self.log.exists() else "", "")  # never even reached `gh`

    # --- refusal when mode is the kit default (off) too ---

    def test_refuses_when_auto_comment_mode_is_off(self):
        self.write_config(auto_comment_mode="off")
        req = self.write_request("req.json", {"event": "COMMENT", "body": "Checked: looks fine.", "comments": []})
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                             "--request", req, "--auto-comment"], env=self.base_env(),
                            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
        self.assertIn("not 'live'", r.stderr)

    # --- --auto-comment never posts REQUEST_CHANGES, whatever mode says (APPROVE is the clean-sheet gate,
    # tested in test_pr_review_approve_on_clean.py) ---

    def test_refuses_a_non_comment_event(self):
        self.write_config(auto_comment_mode="live")
        req = self.write_request("req.json", {"event": "REQUEST_CHANGES", "body": "no", "comments": []})
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                             "--request", req, "--auto-comment"], env=self.base_env(),
                            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("only for COMMENT", r.stderr)

    # --- #777: "Checked and fine" is never posted (review-writing.md § Body, rule 6) ---

    def test_refuses_a_body_with_checked_and_fine(self):
        self.write_config(auto_comment_mode="live")
        req = self.write_request("req.json", {"event": "COMMENT", "body": "Checked and fine: the migration.",
                                              "comments": [{"path": "a.txt", "line": 1, "body": "why?"}]})
        r = self.preview(req, self.base_env())
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("Checked and fine", r.stderr)
        self.assertIn("review-writing.md", r.stderr)
        self.assertNotIn("digest:", r.stdout)
        self.assertEqual(self.log.read_text() if self.log.exists() else "", "")  # refused before `gh`

    def test_auto_comment_refuses_a_long_body_and_not_checked_ci_beside_inline_comments(self):
        self.write_config(auto_comment_mode="live")
        cm = [{"path": "a.txt", "line": 1, "body": "why?"}]
        for body, part in (("x" * 301, "301 characters"), ("Not checked: the tests are pending.", "Not checked")):
            req = self.write_request("req.json", {"event": "COMMENT", "body": body, "comments": cm})
            r = self.preview(req, self.base_env())
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn(part, r.stderr)
            self.assertIn("review-writing.md", r.stderr)
        self.assertEqual(self.log.read_text() if self.log.exists() else "", "")

    def test_a_zero_finding_clean_sheet_posts_its_scope_line_with_approve_on_clean_off(self):
        self.write_config(auto_comment_mode="live", approve_on_clean="off")
        env = self.base_env()
        empty = self.write_request("empty.json", {"event": "COMMENT", "body": "", "comments": []})
        self.assertEqual(self.preview(empty, env).returncode, 2)  # an empty COMMENT is refused, hence the scope line
        req = self.write_request("req.json", {"event": "COMMENT", "body": "Checked: docs only, links resolve.", "comments": []})
        preview = self.preview(req, env)
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        digest = next(l.split()[-1] for l in preview.stdout.splitlines() if l.startswith("digest:"))
        submit = subprocess.run(["bash", str(SUBMIT), "submit", "--repo", REPO, "--pr", PR, "--head", HEAD,
                                 "--request", req, "--auto-comment", "--confirm", digest], env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(submit.returncode, 0, submit.stdout + submit.stderr)
        self.assertEqual(self.posted_reviews(), 1)

    # --- #847: a long inline comment is a preview warning, never a refusal of the unattended path ---

    def test_a_long_inline_comment_is_not_refused_under_auto_comment(self):
        self.write_config(auto_comment_mode="live")
        env = dict(self.base_env(), STUB_FILES_JSON=json.dumps(
            [{"filename": "a.txt", "status": "modified", "patch": "@@ -1,2 +1,3 @@\n a\n+b\n c"}]))
        req = self.write_request("req.json", {"event": "COMMENT", "body": "", "comments": [
            {"path": "a.txt", "line": 2, "body": "y" * 700}]})
        r = self.preview(req, env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("700 characters", r.stderr)
        self.assertIn("digest:", r.stdout)

    # --- never the user's own PR, even in live mode with a clean COMMENT request ---

    def test_refuses_the_users_own_pr(self):
        self.write_config(auto_comment_mode="live")
        req = self.write_request("req.json", {"event": "COMMENT", "body": "Checked: looks fine.", "comments": []})
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                             "--request", req, "--auto-comment"], env=self.base_env(pr_author=ME),
                            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
        self.assertIn("own PR", r.stderr)
        self.assertIn("PR_REVIEW_ALLOW_OWN", r.stderr)  # the refusal names the opt-in
        self.assertEqual(self.posted_reviews(), 0)

    # --- the opt-in (#657): PR_REVIEW_ALLOW_OWN=1 lets a COMMENT through on the user's own PR — noted on
    # stderr, ledgered `auto_commented` like any other auto-COMMENT ---

    def test_allow_own_posts_a_comment_on_the_users_own_pr(self):
        self.write_config(auto_comment_mode="live")
        req = self.write_request("req.json", {"event": "COMMENT", "body": "Checked: looks fine.", "comments": []})
        env = dict(self.base_env(pr_author=ME), PR_REVIEW_ALLOW_OWN="1")
        preview = self.preview(req, env)
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn("own PR", preview.stderr)
        self.assertIn("PR_REVIEW_ALLOW_OWN=1", preview.stderr)
        digest = next(l.split()[-1] for l in preview.stdout.splitlines() if l.startswith("digest:"))
        submit = subprocess.run(["bash", str(SUBMIT), "submit", "--repo", REPO, "--pr", PR, "--head", HEAD,
                                  "--request", req, "--auto-comment", "--confirm", digest], env=env,
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(submit.returncode, 0, submit.stdout + submit.stderr)
        self.assertIn("status: submitted", submit.stdout)
        self.assertEqual(self.posted_reviews(), 1)
        rows = self.ledger_rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["status"], "auto_commented")
        self.assertEqual(rows[0]["event"], "COMMENT")

    # --- the opt-in permits COMMENT only: APPROVE and REQUEST_CHANGES on the user's own PR never post ---

    def test_allow_own_never_approves_or_requests_changes(self):
        """An APPROVE reaches the own-PR gate only once the clean-sheet gates let it through (approve_on_clean
        live, a triage file given) — exit 8, COMMENT only; under the kit default (approve_on_clean off) the
        clean-sheet gate refuses it first, exit 8 as well. A REQUEST_CHANGES is never valid on this path, own PR
        or not: the event gate refuses it before the live PR is even read (exit 2). Nothing is posted either way."""
        env = dict(self.base_env(pr_author=ME), PR_REVIEW_ALLOW_OWN="1")
        approve = self.write_request("approve.json", {"event": "APPROVE", "body": "LGTM", "comments": []})
        self.write_config(auto_comment_mode="live", approve_on_clean="live")
        triage = self.write_request("triage.json", {"verdict": "clean"})
        r = self.preview(approve, env, "--triage", triage)
        self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
        self.assertIn("COMMENT only", r.stderr)
        self.write_config(auto_comment_mode="live")
        r = self.preview(approve, env)
        self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
        self.assertNotIn("digest:", r.stdout)
        changes = self.write_request("changes.json", {"event": "REQUEST_CHANGES", "body": "no", "comments": []})
        r = self.preview(changes, env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("never REQUEST_CHANGES", r.stderr)
        self.assertEqual(self.posted_reviews(), 0)
        self.assertEqual(self.ledger_rows(), [])

    # --- --auto and --auto-comment are mutually exclusive ---

    def test_auto_and_auto_comment_are_mutually_exclusive(self):
        self.write_config(auto_comment_mode="live")
        req = self.write_request("req.json", {"event": "COMMENT", "body": "x", "comments": []})
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                             "--request", req, "--auto", "--auto-comment"], env=self.base_env(),
                            capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("mutually exclusive", r.stderr)

    # --- ledger status: a live, clean --auto-comment submit writes status "auto_commented" ---

    def test_live_submit_writes_auto_commented_ledger_status(self):
        self.write_config(auto_comment_mode="live")
        req = self.write_request("req.json", {"event": "COMMENT", "body": "Checked: looks fine.", "comments": []})
        env = self.base_env(pr_author="alice")
        preview = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                                   "--request", req, "--auto-comment"], env=env,
                                  capture_output=True, text=True, timeout=30)
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        digest = next(l.split()[-1] for l in preview.stdout.splitlines() if l.startswith("digest:"))
        submit = subprocess.run(["bash", str(SUBMIT), "submit", "--repo", REPO, "--pr", PR, "--head", HEAD,
                                  "--request", req, "--auto-comment", "--confirm", digest], env=env,
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(submit.returncode, 0, submit.stdout + submit.stderr)
        self.assertIn("status: submitted", submit.stdout)
        rows = self.ledger_rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["status"], "auto_commented")
        self.assertEqual(rows[0]["event"], "COMMENT")
        self.assertEqual(rows[0]["repo"], REPO)
        self.assertEqual(rows[0]["pr"], int(PR))

    # --- an ordinary (non --auto-comment) submit keeps writing "reviewed", never "auto_commented" ---

    def test_plain_submit_still_writes_reviewed(self):
        self.write_config(auto_comment_mode="live")
        req = self.write_request("req.json", {"event": "COMMENT", "body": "Checked: looks fine.", "comments": []})
        env = self.base_env(pr_author="alice")
        preview = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                                   "--request", req], env=env, capture_output=True, text=True, timeout=30)
        digest = next(l.split()[-1] for l in preview.stdout.splitlines() if l.startswith("digest:"))
        submit = subprocess.run(["bash", str(SUBMIT), "submit", "--repo", REPO, "--pr", PR, "--head", HEAD,
                                  "--request", req, "--confirm", digest], env=env,
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(submit.returncode, 0, submit.stdout + submit.stderr)
        rows = self.ledger_rows()
        self.assertEqual(rows[0]["status"], "reviewed")


def norm(text: str) -> str:
    """Collapse whitespace (including line wraps) so a search string does not depend on exactly where the
    prose happens to wrap."""
    return re.sub(r"\s+", " ", text)


class HeldLedgerStatus(unittest.TestCase):
    """`reference/runner.md` § `--unattended`: an `on_stop: hold` decision (in either mode) must write a
    `held` ledger row for the head, the same append path `shadow_comment` uses — otherwise a held PR gets
    `C` again on every tick and the main session re-spawns a full review-runner on the same head every
    tick until it changes (PR#373 review). Text-shape checks only (no model judgement, no script: the
    write itself happens in the main session, not in a script this test can stub)."""

    def setUp(self):
        self.runner = norm(RUNNER_REF.read_text(encoding="utf-8"))

    def test_on_stop_hold_writes_a_held_ledger_row(self):
        self.assertIn("status `held`", self.runner,
                      "runner.md's `on_stop: hold` step no longer says it writes a `held` ledger status "
                      "for the head — a held PR would get `C` again on the next tick")
        self.assertNotIn("no ledger write", self.runner,
                          "runner.md still says the hold path makes no ledger write")

    def test_shadow_mode_hold_also_logs_held(self):
        self.assertNotIn("mode logs nothing (same as live's hold)", self.runner,
                          "runner.md's shadow-mode note still says an on_stop: hold decision logs "
                          "nothing — it must log `held` too, the same as live's hold")

    def test_step_1_skip_list_includes_held(self):
        skip_list = self.runner.split("Skip a row whose ledger already carries", 1)[1].split(".", 1)[0]
        self.assertIn("`held`", skip_list,
                      "runner.md step 1's skip list does not name `held` — a held row would be "
                      "re-flagged `C` and get a new runner spawned on every tick")

    def test_logging_schema_lists_held(self):
        self.assertIn('"shadow_comment"|"shadow_approve_clean"|"held"', self.runner,
                      "runner.md § Logging does not list `held` among the ledger statuses this path writes")


if __name__ == "__main__":
    unittest.main()
