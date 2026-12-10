"""skills/pr-watch/reply.sh against a stub `gh` on PATH — no network — and the pr-event-brief template.
  - DW-1: a thread whose last comment is ours is refused (nothing posted); `--again` posts.
  - DW-2: a body over 60 words and a body with a diff fence are refused; `Fixed in abc1234.` posts with the footer
    as the last line, and `--resolve` also resolves.
  - DW-4: the brief's template carries `(ours last)`, a `COMMENTS:` line and the action `REPLY`.
Stdlib unittest, no network. Run: make -C context-db test."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SCRIPT = KIT / "skills" / "pr-watch" / "reply.sh"
BRIEF = KIT / "skills" / "pr-event-brief" / "SKILL.md"
FOOTER = "session `tester-1`"

GH_STUB = r"""#!/bin/bash
echo "$*" >> "$STUB_LOG"
[ "$1" = api ] || { echo "stub gh: unexpected call: $*" >&2; exit 9; }
q=""; bodyfile=""; path=""
shift
while [ $# -gt 0 ]; do
  case "$1" in
    -f) case "$2" in query=*) q=${2#query=} ;; esac; shift 2 ;;
    -F) case "$2" in b=@*) bodyfile=${2#b=@} ;; body=@*) bodyfile=${2#body=@} ;; esac; shift 2 ;;
    --jq|--paginate) [ "$1" = --jq ] && shift; shift ;;
    *) [ -z "$path" ] && path=$1; shift ;;
  esac
done
case "$path" in
  repos/o/r/issues/7/comments\?*) printf '%s\n' "$STUB_ISSUE_LOGINS"; exit 0 ;;
  repos/o/r/issues/7/comments) cp "$bodyfile" "$STUB_POSTED"; echo "https://example.test/o/r/pull/7#issuecomment-1"; exit 0 ;;
esac
case "$q" in
  *addPullRequestReviewThreadReply*) cp "$bodyfile" "$STUB_POSTED"; echo "https://example.test/o/r/pull/7#discussion_r1"; exit 0 ;;
  *resolveReviewThread*) [ -n "${STUB_RESOLVE_FAIL:-}" ] && { echo "stub gh: simulated resolve failure" >&2; exit 1; }
    echo resolved >> "$STUB_LOG"; exit 0 ;;
  *PullRequestReviewThread*) printf '%s\n%s\n' "$STUB_RESOLVED" "$STUB_LAST"; exit 0 ;;
esac
echo "stub gh: unhandled call" >&2; exit 9
"""


class ReplyStub(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-reply-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"
        env_dir.mkdir(parents=True)
        (env_dir / "config.json").write_text(json.dumps({
            "github": {"review_bot": "", "sandbox_token_prefix": "", "bots": []},
            "tracker": {"repos": ["o/r"]}}))  # an own tracker repo: public-text-check does not scan it
        ctx = self.tmp / "ws" / ".context"
        (ctx / "sessions").mkdir()
        (ctx / "sessions" / "tester-1.md").write_text("---\nstatus: active\n---\n")
        self.scratch = self.tmp / "scratch"
        self.scratch.mkdir()
        self.log = self.tmp / "gh.log"
        self.posted = self.tmp / "posted.txt"

    def run_reply(self, body: str | None, *, last: str = "reviewer", flags=(), session: bool = True,
                  me: str | None = "tester", resolved: bool = False, comment: bool = False, issue_logins: str = "reviewer", extra_env: dict | None = None):
        (self.scratch / "session-name").unlink(missing_ok=True)
        if session:
            (self.scratch / "session-name").write_text("tester-1\n")
        env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "WORKSPACE_GITHUB_LOGIN")}
        env.update(
            PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
            STUB_LOG=str(self.log), STUB_POSTED=str(self.posted),
            STUB_RESOLVED="true" if resolved else "false", STUB_LAST=last, STUB_ISSUE_LOGINS=issue_logins,
            KIT_SCRATCH=str(self.scratch), TMPDIR=str(self.tmp),
        )
        env.pop("PR_WATCH_SELF", None)
        if me is not None:
            env["PR_WATCH_SELF"] = me
        env.update(extra_env or {})
        args = ["o/r", "7"]
        if body is not None:
            bodyf = self.tmp / "body.txt"
            bodyf.write_text(body)
        if comment:
            args += ["--comment", str(bodyf)]
        elif body is not None:
            args += ["PRRT_x", str(bodyf)]
        else:
            args += ["PRRT_x"]
        return subprocess.run(["bash", str(SCRIPT), *args, *flags],
                              env=env, capture_output=True, text=True, timeout=60)

    def calls(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def test_refuses_when_last_comment_is_ours(self):
        r = self.run_reply("Fixed in abc1234.", last="tester")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("ours", r.stderr)
        self.assertFalse(self.posted.exists())
        self.assertNotIn("addPullRequestReviewThreadReply", self.calls())

    def test_again_posts_when_last_comment_is_ours(self):
        r = self.run_reply("Fixed in abc1234.", last="tester", flags=("--again",))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.posted.exists())
        self.assertIn("https://example.test/o/r/pull/7#discussion_r1", r.stdout)

    def test_refuses_body_over_60_words(self):
        r = self.run_reply(" ".join(["word"] * 61))
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("61 words", r.stderr)
        self.assertFalse(self.posted.exists())
        self.assertEqual(self.calls(), "")  # refused before any gh call

    def test_sixty_words_pass(self):
        r = self.run_reply(" ".join(["word"] * 60))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_refuses_diff_fence(self):
        r = self.run_reply("Changed it:\n```diff\n- a\n+ b\n```\n")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("diff", r.stderr)
        self.assertFalse(self.posted.exists())

    def test_posts_fixed_in_with_footer_last(self):
        r = self.run_reply("Fixed in abc1234.", flags=("--resolve",))
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = self.posted.read_text().rstrip("\n").split("\n")
        self.assertEqual(lines[0], "Fixed in abc1234.")
        self.assertEqual(lines[-1], FOOTER)
        self.assertIn("resolved", self.calls())

    def test_no_resolve_without_flag(self):
        r = self.run_reply("Fixed in abc1234.")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("resolved", self.calls())

    def test_missing_footer_is_exit_2(self):
        r = self.run_reply("Fixed in abc1234.", session=False)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertFalse(self.posted.exists())

    def test_resolve_only_posts_nothing_and_resolves(self):
        r = self.run_reply(None, last="tester", flags=("--resolve-only",))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.posted.exists())
        self.assertIn("resolved", self.calls())

    def test_resolve_only_on_resolved_thread_is_a_noop(self):
        r = self.run_reply(None, flags=("--resolve-only",), resolved=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("resolveReviewThread", self.calls())

    def test_null_last_author_is_not_ours(self):
        r = self.run_reply("Fixed in abc1234.", last="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.posted.exists())

    def test_login_compare_is_case_insensitive_and_ignores_bot_suffix(self):
        r = self.run_reply("Fixed in abc1234.", last="Tester", me="tester[bot]")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertFalse(self.posted.exists())

    def test_refuses_empty_body(self):
        r = self.run_reply("  \n\t\n")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("empty", r.stderr)
        self.assertFalse(self.posted.exists())

    def test_refuses_resolved_thread(self):
        r = self.run_reply("Fixed in abc1234.", resolved=True)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertFalse(self.posted.exists())

    def test_url_is_alone_on_stdout(self):
        r = self.run_reply("Fixed in abc1234.")
        self.assertEqual(r.stdout.strip(), "https://example.test/o/r/pull/7#discussion_r1")

    def test_thread_id_is_a_string_never_a_file(self):
        self.run_reply("Fixed in abc1234.")
        self.assertIn("-f t=PRRT_x", self.calls())
        self.assertNotIn("-F t=", self.calls())

    def test_public_text_check_hit_refuses(self):
        org = "acme" + "corp"  # assembled at run time: the file holds no environment-specific literal
        (self.tmp / "ws" / ".context" / "reference" / "env" / "config.json").write_text(json.dumps({
            "github": {"org": org, "review_bot": "", "sandbox_token_prefix": "", "bots": [], "display_names": {}},
            "tracker": {"repos": [org + "/widgets" + "-app"]}}))
        r = self.run_reply(f"Fixed in abc1234, see {org}/widgets-app.")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("public-text-check hits", r.stderr)
        self.assertFalse(self.posted.exists())
        self.assertNotIn("addPullRequestReviewThreadReply", self.calls())

    def test_comment_mode_refuses_when_last_is_ours_and_posts_otherwise(self):
        r = self.run_reply("Fixed in abc1234.", comment=True, issue_logins="reviewer\ntester")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertFalse(self.posted.exists())
        r = self.run_reply("Fixed in abc1234.", comment=True, issue_logins="tester\nreviewer")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.posted.read_text().rstrip("\n").split("\n")[-1], FOOTER)
        self.assertEqual(r.stdout.strip(), "https://example.test/o/r/pull/7#issuecomment-1")
        r = self.run_reply("Fixed in abc1234.", comment=True, issue_logins="tester", flags=("--again",))
        self.assertEqual(r.returncode, 0, r.stderr)

    def write_bots(self, **github) -> None:
        (self.tmp / "ws" / ".context" / "reference" / "env" / "config.json").write_text(json.dumps({
            "github": {"sandbox_token_prefix": "", "bots": [], **github}, "tracker": {"repos": ["o/r"]}}))

    def test_the_review_bot_is_skipped_only_in_a_repo_where_it_is_on(self):
        # reply.sh resolves the bot for THIS repo: off for o/r, `rbot` is a person's login and its comment is the last one
        self.write_bots(review_bot="rbot", review_bots={"o/r": ""})
        r = self.run_reply("Fixed in abc1234.", comment=True, issue_logins="tester\nrbot")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.write_bots(review_bot="rbot", review_bots={"o/other": ""})  # no entry for o/r: the machine bot, skipped as before
        r = self.run_reply("Fixed in abc1234.", comment=True, issue_logins="tester\nrbot")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.write_bots(review_bot="", review_bots={"o/r": "rbot"})
        r = self.run_reply("Fixed in abc1234.", comment=True, issue_logins="tester\nrbot")
        self.assertEqual(r.returncode, 1, r.stderr)

    def test_a_bad_review_bots_entry_is_exit_2_not_no_bot(self):
        self.write_bots(review_bot="", review_bots={"o/r": 5})
        r = self.run_reply("Fixed in abc1234.", comment=True, issue_logins="tester\nrbot")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("cannot read the review bot", r.stderr)
        self.assertFalse(self.posted.exists())

    def test_comment_mode_refuses_long_body(self):
        r = self.run_reply(" ".join(["w"] * 61), comment=True)
        self.assertEqual(r.returncode, 1, r.stderr)

    def test_comment_mode_skips_bot_comments_after_ours(self):
        r = self.run_reply("Fixed in abc1234.", comment=True, issue_logins="reviewer\ntester\nsomebot[bot]")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertFalse(self.posted.exists())

    def test_comment_mode_skips_configured_bots_after_ours(self):
        (self.tmp / "ws" / ".context" / "reference" / "env" / "config.json").write_text(json.dumps({
            "github": {"review_bot": "rbot", "sandbox_token_prefix": "", "bots": ["ci-helper"]},
            "tracker": {"repos": ["o/r"]}}))
        r = self.run_reply("Fixed in abc1234.", comment=True, issue_logins="tester\nCI-Helper\nrbot")
        self.assertEqual(r.returncode, 1, r.stderr)
        r = self.run_reply("Fixed in abc1234.", comment=True, issue_logins="tester\nsomeone")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_failed_resolve_says_posted_and_exits_2_with_url(self):
        r = self.run_reply("Fixed in abc1234.", flags=("--resolve",), extra_env={"STUB_RESOLVE_FAIL": "1"})
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("posted, but resolve failed", r.stderr)
        self.assertIn("discussion_r1", r.stdout)
        self.assertTrue(self.posted.exists())

    def test_resolve_only_needs_no_identity(self):
        r = self.run_reply(None, last="tester", flags=("--resolve-only",), me=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("api user", self.calls())

    def test_resolve_only_on_resolved_thread_says_so_on_stderr(self):
        r = self.run_reply(None, flags=("--resolve-only",), resolved=True)
        self.assertIn("already resolved", r.stderr)
        self.assertEqual(r.stdout, "")


class BriefTemplate(unittest.TestCase):
    def setUp(self):
        self.text = BRIEF.read_text(encoding="utf-8")
        start = self.text.index("## Answer")
        self.template = self.text[start:self.text.index("```", self.text.index("```", start) + 3)]

    def test_threads_line_marks_ours_last(self):
        self.assertIn("(ours last)", self.template)

    def test_comments_line_in_template(self):
        self.assertRegex(self.template, r"(?m)^COMMENTS: ")

    def test_reply_resolve_never_for_ours_last(self):
        self.assertRegex(self.text, r"REPLY\+RESOLVE` when unresolved threads are the only gate, never for a thread marked `\(ours last\)`: that thread is `RESOLVE`")

    def test_resolve_action_for_approved_ours_last(self):
        action = next(l for l in self.template.splitlines() if l.startswith("ACTION:"))
        self.assertRegex(action, r"(?<!\+)\bRESOLVE\b")

    def test_reply_action_in_template(self):
        action = next(l for l in self.template.splitlines() if l.startswith("ACTION:"))
        self.assertRegex(action, r"\bREPLY\b(?!\+)")


if __name__ == "__main__":
    unittest.main()
