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
q=""; bodyfile=""
shift
while [ $# -gt 0 ]; do
  case "$1" in
    -f) case "$2" in query=*) q=${2#query=} ;; esac; shift 2 ;;
    -F) case "$2" in b=@*) bodyfile=${2#b=@} ;; esac; shift 2 ;;
    *) shift ;;
  esac
done
case "$q" in
  *addPullRequestReviewThreadReply*) cp "$bodyfile" "$STUB_POSTED"; echo "https://example.test/o/r/pull/7#discussion_r1"; exit 0 ;;
  *resolveReviewThread*) echo resolved >> "$STUB_LOG"; exit 0 ;;
  *PullRequestReviewThread*) printf '%s\n' "$STUB_THREAD_TSV"; exit 0 ;;
esac
echo "stub gh: unhandled query" >&2; exit 9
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

    def run_reply(self, body: str, *, last: str = "reviewer", flags=(), root: str = "reviewer", session: bool = True):
        (self.scratch / "session-name").unlink(missing_ok=True)
        if session:
            (self.scratch / "session-name").write_text("tester-1\n")
        bodyf = self.tmp / "body.txt"
        bodyf.write_text(body)
        env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "WORKSPACE_GITHUB_LOGIN")}
        env.update(
            PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
            STUB_LOG=str(self.log), STUB_POSTED=str(self.posted),
            STUB_THREAD_TSV=f"false\t{root}\t{last}\thttps://example.test/c/9",
            PR_WATCH_SELF="tester", KIT_SCRATCH=str(self.scratch), TMPDIR=str(self.tmp),
        )
        return subprocess.run(["bash", str(SCRIPT), "o/r", "7", "PRRT_x", str(bodyf), *flags],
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


class BriefTemplate(unittest.TestCase):
    def setUp(self):
        self.text = BRIEF.read_text(encoding="utf-8")
        start = self.text.index("## Answer")
        self.template = self.text[start:self.text.index("```", self.text.index("```", start) + 3)]

    def test_threads_line_marks_ours_last(self):
        self.assertIn("(ours last)", self.template)

    def test_comments_line_in_template(self):
        self.assertRegex(self.template, r"(?m)^COMMENTS: ")

    def test_reply_action_in_template(self):
        action = next(l for l in self.template.splitlines() if l.startswith("ACTION:"))
        self.assertRegex(action, r"\bREPLY\b(?!\+)")


if __name__ == "__main__":
    unittest.main()
