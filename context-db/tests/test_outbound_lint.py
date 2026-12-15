"""outbound_lint.py (#799): the one lint for every outgoing text. Each local-path shape gets the same verdict from every
caller (submit-review.sh preview, reply-threads.sh preview, the retro's leak finder, the self-assessment `check`); the
chat surface flags Markdown and typed mentions; a secret and an attribution line block on every surface and a
secret is named by its kind only; the exit codes are 0 clean, 1 warn, 2 block, 3 not checked.
Every path, token and trailer shape here is assembled at run time, so none sits in the repo as a literal.
Stdlib unittest, no network. Run: make -C .claude/context-db test T=test_outbound_lint."""
from __future__ import annotations
import importlib.util
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
BIN = KIT / "context-db" / "bin"
sys.path.insert(0, str(BIN))

import outbound_lint as ol  # noqa: E402
import session_retro as sr  # noqa: E402

LINT = BIN / "outbound_lint.py"
SUBMIT = KIT / "skills" / "pr-review" / "scripts" / "submit-review.sh"
REPLY = KIT / "skills" / "pr-review" / "scripts" / "reply-threads.sh"
_spec = importlib.util.spec_from_file_location("ledger_for_lint", KIT / "skills" / "self-assessment" / "ledger.py")
LEDGER = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(LEDGER)  # type: ignore[union-attr]

HEAD = "a" * 40
SL = "/"
# (shape, should a local-path lint flag it) — every shape the four old regexes disagreed on, and near misses
PATH_CASES = [
    ("see ." + "context/notes.md", True),
    ("in ." + "worktrees/kit_1/", True),
    ("under ." + "claude/context-db", True),
    ("the scratch" + "pad file", True),
    # the bare word stays refused: origin/main's review and reply scripts refused it, not only a path
    ("reworked the scratch" + "pad flow", True),
    ("notes in scratch" + "pad" + SL + "x.md", True),
    ("log at " + SL + "tmp" + SL + "out.txt", True),
    ("in ~" + SL + ".cache" + SL + "tmp", True),
    ("in .cache" + SL + "tmp-x", True),
    ("ai-baton-kit-2" + SL + "x", True),
    ("claude-kit" + SL + "x", True),
    ("sock at " + SL + "run" + SL + "user" + SL + "1000" + SL, True),
    ("from " + SL + "home" + SL + "someone" + SL + "proj", True),
    ("from " + SL + "Users" + SL + "someone" + SL + "proj", True),
    ("open ~" + SL + "notes.txt", True),
    ("see " + SL + "mnt" + SL + "c" + SL + "Users" + SL + "someone" + SL + "proj", True),
    ("see " + SL + "var" + SL + "home" + SL + "someone" + SL, True),
    ("see " + SL + "System" + SL + "Volumes" + SL + "Data" + SL + "Users" + SL + "someone" + SL, True),
    ("see ..claude" + SL + "x", True),
    ("see \u00e9.context" + SL + "x", True),
    ("from " + SL + "mnt" + SL + "c" + SL + "users" + SL + "someone", True),
    ("from " + SL + "HOME" + SL + "someone", True),
    ("in ." + "WORKTREES/x", True),
    ("from C:" + SL + "Users" + SL + "someone", True),
    # a scheme other than http(s), or text glued after a web URL, is a local path again
    ("file:" + SL * 3 + "home" + SL + "alice" + SL + "secret.txt", True),
    ("x:" + SL * 3 + "home" + SL + "hank" + SL + ".ssh", True),
    ("ssh:" + SL * 2 + "host" + SL + "home" + SL + "carol" + SL + "repo", True),
    ("a span `ssh:" + SL * 2 + "h" + SL + "home" + SL + "frank" + SL + "y`", True),
    ("[my notes](https:" + SL * 2 + "example.com)" + SL + "home" + SL + "dave" + SL + "x", True),
    ("see https:" + SL * 2 + "example.com," + SL + "home" + SL + "gina" + SL + "x", True),
    ("[" + SL + "home" + SL + "erin" + SL + "x](https:" + SL * 2 + "e.com)", True),
    ("see http:" + SL * 2 + "x " + SL + "home" + SL + "bob", True),
    ("see https://example.test" + SL + "home" + SL + "x", False),
    ("fixed in #12", False),
    ("the context" + SL + " folder", False),
    ("see https://example.test" + SL + "users" + SL + "x", False),
    ("src" + SL + "tmp_file.py", False),
    # a repo path or an API route that only names a users/home segment is not a home dir
    ("app" + SL + "users" + SL + "views.py:12 misses a check", False),
    ("a span `GET " + SL + "users" + SL + "{id}`", False),
    ("a span `src" + SL + "Users" + SL + "x.ts`", False),
    ("github.com" + SL + "users" + SL + "foo", False),
    ("from " + SL + "users" + SL + "someone", False),
    # #899: the spellings GitHub renders as the path — an emphasis underscore, an escaped slash, an entity, a case
    ("see _." + "claude" + SL + "x_", True),
    ("see ." + "claude\\" + SL + "x", True),
    ("see &#46;" + "claude" + SL + "x", True),
    ("see ." + "Claude" + SL + "x", True),
]
# #899: the four spellings of the ticket, assembled like every path here
SPELLINGS = {
    "an underscore before it": "_." + "claude" + SL + "x_",
    "an escaped slash": "." + "claude\\" + SL + "x",
    "an entity for the dot": "&#46;" + "claude" + SL + "x",
    "another case": "." + "Claude" + SL + "x",
}
GH_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
[ "$1" = api ] || exit 9
for a in "$@"; do case "$a" in graphql) printf '%s\n' "$STUB_GRAPHQL_JSON"; exit 0 ;; esac; done
case "$*" in *pulls/*/files*) echo '[]' ;; *) printf '%s\n' "$STUB_PR_JSON" ;; esac
"""
THREAD = json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": {
    "pageInfo": {"hasNextPage": False, "endCursor": None},
    "nodes": [{"id": "PRRT_x", "isResolved": False, "path": "a.txt", "line": 1,
               "comments": {"nodes": [{"author": {"login": "author"}, "body": "orig"}]}}]}}}}})


def run_lint(text: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(LINT), "-", *args], input=text, capture_output=True, text=True,
                          timeout=30, env=env)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class SameVerdictEverywhere(unittest.TestCase):
    """DW-1: one path shape, one verdict, from each of the four callers."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-outbound-lint-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        state = self.tmp / "ws" / ".context" / "state" / "pr-review"
        state.mkdir(parents=True)
        state.joinpath("config.json").write_text(json.dumps({"footer": "", "auto_approve": {"mode": "off"}}))
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        p = unittest.mock.patch.object(sr.commit_style, "resolve", return_value=("conventional", "test"))
        p.start()
        self.addCleanup(p.stop)

    def env(self) -> dict:
        return {
            **{k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")},
            "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"), "WORKSPACE_GITHUB_LOGIN": "tester",
            "STUB_LOG": str(self.tmp / "gh.log"), "STUB_GRAPHQL_JSON": THREAD,
            "STUB_PR_JSON": json.dumps({"head": {"sha": HEAD}, "base": {"sha": "b" * 40}, "state": "open",
                                         "user": {"login": "author"}}),
        }

    def script_flags(self, script: Path, payload: dict) -> bool:
        req = self.tmp / "req.json"
        req.write_text(json.dumps(payload))
        r = subprocess.run(["bash", str(script), "preview", "--repo", "owner/proj", "--pr", "9", "--head", HEAD,
                            "--request", str(req)], env=self.env(), capture_output=True, text=True, timeout=30)
        self.assertIn(r.returncode, (0, 2), r.stdout + r.stderr)
        if r.returncode == 2:
            self.assertIn("block local-path", r.stderr)
        return r.returncode == 2

    def retro_flags(self, text: str) -> bool:
        tid = "toolu_1"
        lines = [
            {"type": "user", "timestamp": "2026-09-26T10:00:00Z", "cwd": "/work/space",
             "message": {"role": "user", "content": "go"}},
            {"type": "assistant", "timestamp": "2026-09-26T10:01:00Z", "cwd": "/work/space",
             "message": {"id": "m1", "content": [{"type": "tool_use", "id": tid, "name": "Bash",
                                                  "input": {"command": f"gh issue comment 5 -R acme/widgets --body '{text}'"}}]}},
            {"type": "user", "timestamp": "2026-09-26T10:02:00Z", "cwd": "/work/space",
             "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok", "is_error": False}]}},
        ]
        f = self.tmp / "s.jsonl"
        f.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
        hits = sr.Retro(str(f)).read().report()["rule_hits"]
        return any(h["rule"] == "workspace-path" for h in hits)

    @staticmethod
    def ledger_flags(text: str) -> bool:
        card = {"id": "W09", "year": 2027, "dates": "x", "sections": [
            {"heading": "A", "bullets": [text]}, {"heading": "B", "bullets": ["fine"]}, {"heading": "C", "bullets": ["fine"]}]}
        page = '<html><script id="data" type="application/json">' + json.dumps([card]) + "</script></html>"
        return any("local path" in p for p in LEDGER.check_html(page))

    def test_each_path_shape_gets_the_same_verdict_from_every_caller(self):
        for text, want in PATH_CASES:
            with self.subTest(text=text):
                got = {
                    "outbound_lint": bool(ol.path_hit(text)),
                    "submit-review.sh preview": self.script_flags(SUBMIT, {"event": "COMMENT", "body": text, "comments": []}),
                    "reply-threads.sh preview": self.script_flags(
                        REPLY, {"replies": [{"thread_id": "PRRT_x", "body": text, "resolve": False}]}),
                    "session_retro leak finder": self.retro_flags(text),
                    "ledger.py check": self.ledger_flags(text),
                }
                self.assertEqual(got, {k: want for k in got})


class ChatSurface(unittest.TestCase):
    """DW-5: `--surface chat` flags Markdown a chat client does not render and a mention typed as text."""

    def rules(self, text: str, surface: str = "chat") -> list[str]:
        return [h["rule"] for h in ol.lint_text(text, surface)]

    def test_flags_a_heading_a_table_row_a_typed_mention_and_a_bare_url(self):
        self.assertEqual(self.rules("## Status"), ["chat-heading"])
        self.assertEqual(self.rules("| a | b |"), ["chat-table"])
        self.assertEqual(self.rules("thanks @dana"), ["chat-mention"])
        self.assertEqual(self.rules("see https://example.test/x"), ["chat-url"])

    def test_passes_a_slack_link_and_a_slack_mention(self):
        self.assertEqual(self.rules("see <https://example.test/x|the PR> and <@" + "U" + "0" * 9 + ">"), [])
        self.assertEqual(self.rules("mail me at dana@example.test"), [])  # an address is not a mention

    def test_the_chat_rules_apply_on_chat_only(self):
        self.assertEqual(self.rules("## Status\nthanks @dana", surface="pr"), [])

    def test_skips_fenced_blocks_and_code_spans(self):
        fence = "`" * 3
        text = f"{fence}\n## not a heading\n| a | b |\n{fence}\nrun `curl https://example.test/x` as @ops says"
        self.assertEqual(self.rules(text), ["chat-mention"])

    def test_cli_exits_1_on_warn_hits_only(self):
        r = run_lint("# Done\n| a | b |\nthanks @dana, see https://example.test", "--surface", "chat")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(r.stderr, "")
        for rule in ("chat-heading", "chat-table", "chat-mention", "chat-url"):
            self.assertIn(f"warn {rule} ", r.stdout)


class Classes(unittest.TestCase):
    TOKEN = "gh" + "p_" + "Q7x" * 12
    ATTRIBUTION = "Co-Authored-" + "By: Claude <noreply" + "@anthropic.com>"

    def test_a_secret_and_an_attribution_line_block_on_every_surface(self):
        for surface in ol.SURFACES:
            for text, rule in ((f"t {self.TOKEN}", "secret"), (self.ATTRIBUTION, "attribution")):
                with self.subTest(surface=surface, rule=rule):
                    hits = ol.lint_text(text, surface)
                    self.assertIn(("block", rule), [(h["cls"], h["rule"]) for h in hits])

    def test_a_secret_is_named_by_its_kind_never_printed(self):
        r = run_lint(f"one\nuse {self.TOKEN}\n", "--surface", "pr")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout.strip(), "block secret line 2: GitHub token")
        self.assertNotIn(self.TOKEN, r.stdout + r.stderr)

    def test_no_printed_match_carries_a_token(self):
        text = "Co-Authored-" + f"By: {self.TOKEN} <noreply" + "@anthropic.com>"
        for args in ((), ("--json",)):
            with self.subTest(args=args):
                r = run_lint(text, "--surface", "pr", *args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertNotIn(self.TOKEN, r.stdout + r.stderr)
                self.assertIn("attribution", r.stdout)
                self.assertIn("<GitHub token>", r.stdout)

    def test_a_local_path_blocks_on_review_and_reply_and_warns_elsewhere(self):
        text = "see ." + "context/x"
        for surface in ol.SURFACES:
            with self.subTest(surface=surface):
                want = "block" if surface in ("review", "reply") else "warn"
                self.assertEqual([h["cls"] for h in ol.lint_text(text, surface)], [want])

    def test_clean_text_exits_0(self):
        r = run_lint("fixed in #12\n", "--surface", "review")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_items_label_each_hit_and_json_lists_them(self):
        items = json.dumps([{"label": "body", "text": "ok"}, "two\nsee ." + "worktrees/x"])
        r = run_lint(items, "--surface", "review", "--items", "--json")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(json.loads(r.stdout), [{"rule": "local-path", "cls": "block", "line": 2,
                                                 "match": ".worktrees/", "item": "[1]"}])

    def test_not_checked_exits_3(self):
        for args, text in ((("--surface", "nope"), "x"), (("--surface", "review", "--items"), "{not json"),
                           (("--surface", "review", "--items"), json.dumps([1]))):
            with self.subTest(args=args, text=text):
                r = run_lint(text, *args)
                self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
                self.assertTrue(r.stderr)
        r = subprocess.run([sys.executable, str(LINT), "--surface", "review"], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 3)  # a missing file argument is a bad flag, not a block


class TrackerKeys(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-outbound-trk-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env_dir = self.tmp / ".context" / "reference" / "env"
        self.env_dir.mkdir(parents=True)

    def lint(self, tracker: dict | None, text: str, surface: str = "comment") -> subprocess.CompletedProcess:
        if tracker is not None:
            self.env_dir.joinpath("config.json").write_text(json.dumps({"tracker": tracker}))
        env = {**os.environ, "CONTEXT_ROOT": str(self.tmp / ".context")}
        return run_lint(text, "--surface", surface, env=env)

    def test_a_bare_key_is_flagged_and_a_linked_one_passes(self):
        trk = {"kind": "jira", "key_regex": "[A-Z]{3,}-[0-9]+", "url_template": "https://tracker.example/{key}"}
        r = self.lint(trk, "see KEY-123")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("warn tracker-key line 1: KEY-123", r.stdout)
        self.assertEqual(self.lint(trk, "see KEY-123", surface="reply").returncode, 2)
        self.assertEqual(self.lint(trk, "see [KEY-123](https://tracker.example/KEY-123)").returncode, 0)

    def test_github_is_exempt_and_no_store_skips_the_rule(self):
        self.assertEqual(self.lint({"kind": "github", "key_regex": "#[0-9]+"}, "see #12").returncode, 0)
        self.assertEqual(self.lint(None, "see KEY-123").returncode, 0)

    def test_a_key_regex_that_does_not_compile_is_not_checked(self):
        r = self.lint({"kind": "jira", "key_regex": "([A-Z]+"}, "see KEY-123")
        self.assertEqual(r.returncode, 3)
        self.assertIn("unreadable", r.stderr)

    def test_a_posix_class_key_regex_is_not_checked(self):
        # Python's re reads `[[:upper:]]` as a set with a FutureWarning and matches nothing: never a silent pass
        r = self.lint({"kind": "jira", "key_regex": "[[:upper:]]+-[[:digit:]]+"}, "see KEY-123")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("unreadable", r.stderr)

    def test_an_invalid_json_store_is_not_checked(self):
        self.env_dir.joinpath("config.json").write_text("{bad")
        r = self.lint(None, "see KEY-123")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("unreadable", r.stderr)

    def test_a_key_regex_of_the_wrong_type_is_not_checked(self):
        r = self.lint({"kind": "jira", "key_regex": 7}, "see KEY-123")
        self.assertEqual(r.returncode, 3)
        self.assertIn("not a string", r.stderr)


class Extract(unittest.TestCase):
    """`extract()` (#800): the surface and text of a post from one tool call, a heredoc included."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-outbound-extract-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def ex(self, cmd: str) -> dict | None:
        return ol.extract("Bash", {"command": cmd}, str(self.tmp))

    def test_a_heredoc_in_the_same_command_is_the_body_of_gh_pr_create_dash_f(self):  # DW-7
        body = "Closes #1\n\nit's the body, with a \"quote\"\n\nsession `lane-a`"
        for cmd in (f"cat > body.md <<'EOF'\n{body}\nEOF\ngh pr create -t \"feat: x\" -F body.md",
                    f"cat <<'EOF' > body.md\n{body}\nEOF\ngh pr create -t \"feat: x\" -F body.md",
                    f"cat > {self.tmp}/body.md <<EOF\n{body}\nEOF\ngh pr create -t \"feat: x\" -F body.md",
                    f"cat > body.md <<'EOF' && gh pr create -t \"feat: x\" --body-file body.md\n{body}\nEOF"):
            with self.subTest(cmd=cmd):
                (self.tmp / "body.md").write_text("stale text on disk")  # the heredoc wins: it is what gets posted
                p = self.ex(cmd)
                self.assertIsNotNone(p)
                self.assertEqual((p["surface"], p["what"], p["footer"]), ("pr", "gh pr create", True))
                self.assertIn(("body", body), p["texts"])

    def test_a_body_file_on_disk_is_read_and_one_it_cannot_read_is_not_checked(self):
        (self.tmp / "b.md").write_text("from disk")
        self.assertIn(("body", "from disk"), self.ex("gh issue comment 3 -F b.md")["texts"])
        self.assertIn(("body", "from disk"), self.ex("cd / && gh issue comment 3 -F " + str(self.tmp / "b.md"))["texts"])
        self.assertIn(("body (a missing or unreadable file)", None), self.ex("gh issue comment 3 -F missing.md")["texts"])
        self.assertIn(("body (stdin from another program)", None),
                      self.ex("python3 gen.py | gh pr comment 3 --body-file -")["texts"])

    def test_each_command_form(self):
        cases = [  # (command, surface, what, a (label, text) it must carry)
            ('gh pr comment 5 --body "hi"', "comment", "gh pr comment", ("body", "hi")),
            ('gh issue create -t "T" -b "B"', "comment", "gh issue create", ("title", "T")),
            ('gh pr edit 5 --title "T"', "pr", "gh pr edit", ("title", "T")),
            ('gh pr review 5 --comment -b "R"', "comment", "gh pr review", ("body", "R")),
            ("gh api repos/o/r/issues/5/comments -f body='A'", "comment", "gh api", ("api body", "A")),
            ('gh pr merge 5 --squash --subject "S" --body "M"', "commit", "gh pr merge", ("merge body", "M")),
            ('git commit -m "feat: x" -m "more"', "commit", "git commit", ("commit message", "feat: x\n\nmore")),
            ('git commit -am "feat: x"', "commit", "git commit", ("commit message", "feat: x")),
            ("git commit -m \"$(cat <<'EOF'\nfeat: x\n\nbody\nEOF\n)\"", "commit", "git commit",
             ("commit message", "feat: x\n\nbody")),
            ('eval "$(python3 kit_profile.py gh-env)" && gh pr comment 5 --body "hi"', "comment", "gh pr comment",
             ("body", "hi")),
        ]
        for cmd, surface, what, text in cases:
            with self.subTest(cmd=cmd):
                p = self.ex(cmd)
                self.assertIsNotNone(p)
                self.assertEqual((p["surface"], p["what"]), (surface, what))
                self.assertIn(text, p["texts"])

    def test_what_is_no_post(self):
        for cmd in ("ls -la", "gh pr view 5 --comments", "gh pr list", "git status", "git log --grep commit",
                    "gh pr review 5 --approve", "git commit --amend --no-edit", "echo 'gh pr comment 5 --body x'",
                    "gh issue edit 5 --add-label bug", "unbalanced 'quote"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.ex(cmd))

    def test_mcp_tools(self):
        p = ol.extract("mcp__github__create_pull_request", {"title": "T", "body": "B"})
        self.assertEqual((p["surface"], p["footer"]), ("pr", True))
        self.assertEqual(ol.extract("mcp__github__add_issue_comment", {"body": "B"})["surface"], "comment")
        self.assertEqual(ol.extract("mcp__github__create_or_update_file", {"message": "M", "content": "c"})["surface"],
                         "commit")
        self.assertIsNone(ol.extract("mcp__github__search_issues", {"query": "x"}))
        self.assertEqual(ol.extract("mcp__slack__slack_send_message", {"message": "m"})["chat"], "send")
        self.assertEqual(ol.extract("mcp__slack__slack_send_message_draft", {"message": "m"})["chat"], "draft")
        self.assertIsNone(ol.extract("mcp__slack__slack_read_channel", {"channel_id": "C1"}))
        self.assertIsNone(ol.extract("Read", {"file_path": "x"}))


class PrFilesExemption(unittest.TestCase):
    """`--pr-files` exempts a `.claude/`, `.context/` or `.worktrees/` path the PR itself changes, on `review`
    and `reply` only; the hook (`check_post`) never passes it, and every other shape, form and surface is as before."""

    OWN = "." + "claude" + SL + "settings.json"  # assembled: no path-shaped literal in the source

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prfiles-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.files = self.tmp / "files.json"
        self.files.write_text(json.dumps([{"filename": self.OWN}, {"filename": "a.py",
                                           "previous_filename": "." + "context" + SL + "old.md"}]))

    def lint(self, text, pr_paths=frozenset(), surface="review"):
        return [(h["cls"], h["match"]) for h in ol.lint_text(text, surface, None, pr_paths or None)]

    def test_dw1_a_changed_claude_path_passes_with_files_json_and_exits_2_without(self):
        text = f"`{self.OWN}` turns the hook off"
        r = run_lint(text, "--surface", "review", "--pr-files", str(self.files))
        self.assertEqual((r.returncode, r.stderr), (0, ""), r.stdout)
        self.assertEqual(r.stdout, f"exempt local-path line 1: {self.OWN}\n")
        r = run_lint(text, "--surface", "review")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("block local-path line 1: ." + "claude" + SL, r.stdout)

    def test_dw2_an_absolute_home_path_still_exits_2_with_that_files_json(self):
        for text in (SL + "home" + SL + "someone" + SL + self.OWN, f"`{SL}Users{SL}x{SL}proj{SL}a.py` and {self.OWN}"):
            with self.subTest(text=text):
                r = run_lint(text, "--surface", "reply", "--pr-files", str(self.files))
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("block local-path line 1: " + SL, r.stdout)

    def test_look_alikes_stay_refused(self):
        dot, ctx = "." + "claude" + SL, "." + "context" + SL
        bq, own = "`", self.OWN
        listed = frozenset({own, "a.py", ctx + "README.md", dot + "agents" + SL + "x.md", ctx + "x"})
        cases = [
            # the forms of the first review round
            "./" + own, "../" + own, "." + own, own + ".bak", own[:-1], "x/" + own, dot + "other.json", "~" + SL + own,
            "https:" + SL * 2 + "github.com/o/r/blob/" + HEAD + SL + own,
            ctx + "old.md",  # only a previous_filename
            "." + "Context" + SL + "x",  # another case of a listed `.context/x`: no case folding
            "scratch" + "pad/" + own,
            # BLOCK-1: a marker that vanishes when rendered splits a longer path into a listed part and a rest
            f"{bq}{ctx}{bq}state/swarm/791/assignment.md", f"{dot}{bq}settings.local.json{bq}",
            f"{dot} settings.local.json", f"{dot}(settings.local.json)", f"{dot}*settings.local.json*",
            f"{bq}{own}{bq}.bak", f"../{bq}{own}{bq}", f"{own}*.local*",
            # a bare directory: never a filename, even when the PR changes files under it
            f"the {bq}{dot}{bq} dir", dot, ctx,
            # split by `**`, nested backticks, a link's target, an HTML tag, an entity, a zero-width character
            f"{dot}**settings**.local.json", f"**{own}**.bak", f"{bq * 2}{own}{bq}x{bq * 2}",
            f"[x]({own})", f"[{own}]({dot}settings.local.json)",
            f"<code>{own}</code>", f"<b>{dot}</b>settings.local.json", f"&#46;{own}", f"{own}&#46;bak",
            own + "\u200b.bak", "\u200b" + own,
            # an edge that is not whitespace, a quote, a bracket or punctuation: doubtful, so refused
            f"_{bq}{own}{bq}_", f"~~{own}~~", f"x{bq}{own}{bq}", f"{own}{bq}/x{bq}", f"see:{own}", f"{own}:12:13",
            f"{own}\\", "\\" + own,
            # one edge at a time, after a backtick: `~`, `:` and `_` before it, `_`, `~`, `&` and `<` after it
            f"~{bq}{own}{bq}", f":{bq}{own}{bq}", f"_{bq}{own}{bq}", f"{bq}{own}{bq}_", f"{bq}{own}{bq}~",
            f"{bq}{own}{bq}&#46;", f"{bq}{own}{bq}<",
        ]
        for text in cases:
            with self.subTest(text=text):
                verdicts = self.lint(f"see {text} here" if not text.startswith("[") else text, listed)
                self.assertIn("block", [c for c, _ in verdicts], verdicts)

    def test_a_soft_wrap_is_a_break_and_an_odd_line_break_exempts_nothing(self):
        dot = "." + "claude" + SL
        # a soft-wrapped paragraph renders the line break as whitespace: the listed file stands alone on line 1,
        # while a directory cut at the line end is no filename and stays refused
        self.assertEqual(self.lint(f"see {self.OWN}\n.bak more", frozenset({self.OWN})),
                         [("exempt", self.OWN)])
        self.assertEqual(self.lint(f"see {dot}\nsettings.local.json", frozenset({self.OWN})), [("block", dot)])
        # a break `str.splitlines` cuts at and Markdown does not: nothing in that text is exempt
        for brk in ("\v", "\f", "\x1c", "\x85", "\u2028"):
            with self.subTest(brk=repr(brk)):
                self.assertEqual(self.lint(f"see {self.OWN}{brk}.bak", frozenset({self.OWN})), [("block", dot)])

    def test_only_a_repo_dir_hit_is_ever_exempt(self):
        # the REPO_DIR_RE.fullmatch guard: a scratchpad or temp-dir hit whose whole token is a listed filename
        # still blocks
        for name in ("scratch" + "pad" + SL + "n.md", "x" + SL + "tmp" + SL + "y.md"):
            with self.subTest(name=name):
                self.assertEqual([c for c, _ in self.lint(f"see {name}", frozenset({name}))], ["block"])

    def test_case_is_never_folded(self):
        low = "." + "context" + SL + "x"
        for text in ("." + "Context" + SL + "x", "." + "CONTEXT" + SL + "x"):
            with self.subTest(text=text):
                self.assertEqual([c for c, _ in self.lint(f"see {text}", frozenset({low}))], ["block"])
        self.assertEqual(self.lint(f"see {low}", frozenset({low})), [("exempt", low)])

    def test_the_forms_that_pass_name_the_changed_path(self):
        bq = "`"
        for text in (f"({self.OWN}:12).", f"{self.OWN}#L3-L5", f"[{self.OWN}](#x)", f"'{self.OWN}',",
                     f"see {bq}{self.OWN}{bq}.", f"**{bq}{self.OWN}{bq}**,", f"{bq * 2}{self.OWN}{bq * 2}",
                     f"in *{self.OWN}*: x", f'"{self.OWN}" and'):
            with self.subTest(text=text):
                self.assertEqual(self.lint(text, frozenset({self.OWN})), [("exempt", self.OWN)])

    def test_exempt_only_what_stands_alone_in_the_rendered_line(self):
        """Property: over generated lines (a listed or unlisted path with markers, prefixes and suffixes around and
        inside it), a line the lint exempts is one whose every repo-dir hit, in the text as Markdown renders it, is
        a listed filename standing alone; every other line keeps the verdict it has with no list (origin/main's)."""
        import re
        dot, ctx, bq = "." + "claude" + SL, "." + "context" + SL, "`"
        listed = frozenset({self.OWN, ctx + "README.md"})
        paths = [self.OWN, ctx + "README.md", dot + "settings.local.json", dot, self.OWN + ".bak"]
        prefixes = ["", "see ", "../", "./", "x", bq, "**", "*", "_", "~", "(", "[", '"', "<code>", "&#46;",
                    "\u200b", ":", SL, "~" + SL, "~" + bq, ":" + bq, "_" + bq]
        suffixes = ["", ".", ".bak", bq, bq + ".bak", "**", ")", "](u)", ":12", "#L3", "\u200b", "&#46;", "</code>",
                    "*.local*", SL + "x", ",", " x", bq + ".", ":12:3", bq + "_", bq + "~", bq + "&#46;", bq + "<"]
        inner = ["", bq, "**", " "]

        def rendered_alone(line):
            view = re.sub(r"\]\([^()\s]*\)", "]", line).replace(bq, "").replace("*", "")
            for word in view.split():
                if not ol.REPO_DIR_RE.search(word):
                    continue
                core = re.sub(r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)$", "",
                              word.strip("([{\"'").rstrip(")]}\"'.,!?:;"))
                if core not in listed or word.lstrip("([{\"'")[:len(core)] != core:
                    return False
            return True

        seen = 0
        for path in paths:
            cuts = sorted({0, len(path) // 2, len(path) - 3, len(path)})
            for cut in cuts:
                for mark in inner:
                    if cut in (0, len(path)) and mark:
                        continue
                    body = path[:cut] + mark + path[cut:]
                    for pre in prefixes:
                        for suf in suffixes:
                            line = pre + body + suf
                            plain = ol.lint_text(line, "review")
                            new = ol.lint_text(line, "review", None, listed)
                            self.assertEqual(len(plain), len(new), line)
                            for h0, h1 in zip(plain, new):
                                if h1["cls"] != h0["cls"]:
                                    self.assertEqual((h0["cls"], h1["cls"], h1["rule"]),
                                                     ("block", "exempt", "local-path"), line)
                            if new != plain and all(h["cls"] == "exempt" for h in new):
                                seen += 1
                                self.assertTrue(rendered_alone(line), f"exempt, but not alone when rendered: {line!r}")
        self.assertGreater(seen, 20)  # the property is not vacuous: plenty of lines are exempt

    def test_no_files_and_an_unrelated_list_change_nothing_on_every_path_case(self):
        unrelated = frozenset({"src" + SL + "x.py", "README.md"})
        for text, _ in PATH_CASES + [(self.OWN, True)]:
            with self.subTest(text=text):
                before = ol.lint_text(text, "review")
                self.assertEqual(ol.lint_text(text, "review", None, None), before)
                self.assertEqual(ol.lint_text(text, "review", None, unrelated), before)

    def test_the_hook_path_and_the_other_surfaces_take_no_exemption(self):
        for surface in ("pr", "comment", "chat", "doc-comment", "report"):
            with self.subTest(surface=surface):
                with self.assertRaises(ValueError):
                    ol.lint_text(self.OWN, surface, None, frozenset({self.OWN}))
        r = run_lint(self.OWN, "--surface", "comment", "--pr-files", str(self.files))
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        (self.tmp / "files.json").write_text("{}")
        r = run_lint(self.OWN, "--surface", "review", "--pr-files", str(self.files))
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)  # a list it cannot read is not checked, never a pass
        post = ol.extract("Bash", {"command": f"gh pr comment 1 --body 'see {self.OWN}'"}, str(self.tmp))
        verdict = ol.check_post(post, tracker=False)
        self.assertIn(f"local-path in the body line 1: .{'claude'}{SL}", " ".join(verdict["warn"]))


class RenderedSpellings(unittest.TestCase):
    """#899: a local path spelled so that GitHub renders it as the path (an entity, a backslash escape, an HTML tag,
    emphasis touching it, a percent-encoded dot, a zero-width character, another case) is the same hit."""

    OWN = "." + "claude" + SL + "settings.json"

    def verdicts(self, text, surface="review", pr_paths=None):
        return [(h["cls"], h["match"]) for h in ol.lint_text(text, surface, None, pr_paths)]

    def test_dw1_each_spelling_of_the_ticket_exits_2_on_review(self):
        for what, text in SPELLINGS.items():
            with self.subTest(what=what):
                r = run_lint(f"see {text} here", "--surface", "review")
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("block local-path line 1: .", r.stdout)

    def test_dw2_the_exemption_passes_the_plain_path_and_refuses_each_spelling(self):
        tmp = Path(tempfile.mkdtemp(prefix="kit-spelling-test."))
        self.addCleanup(shutil.rmtree, tmp, True)
        files = tmp / "files.json"
        files.write_text(json.dumps([{"filename": self.OWN}]))
        r = run_lint(f"`{self.OWN}` changes", "--surface", "review", "--pr-files", str(files))
        self.assertEqual((r.returncode, r.stdout), (0, f"exempt local-path line 1: {self.OWN}\n"), r.stderr)
        tail = self.OWN.split(SL, 1)[1]
        forms = ["_" + self.OWN + "_", "." + "claude\\" + SL + tail, "&#46;" + "claude" + SL + tail,
                 "." + "Claude" + SL + tail, "&#x2E;" + "claude" + SL + tail, "<b>." + "claude</b>" + SL + tail]
        r = run_lint(json.dumps([f"see {f} here" for f in forms]), "--surface", "review", "--items",
                     "--pr-files", str(files))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        for i in range(len(forms)):
            with self.subTest(form=forms[i]):
                self.assertIn(f"block local-path [{i}] line 1: .", r.stdout)
        self.assertNotIn("exempt", r.stdout)
        # one plain listed path and one spelled form on the same line: the plain one passes, the spelled one blocks
        self.assertEqual(self.verdicts(f"see {self.OWN} and {forms[2]} here", pr_paths=frozenset({self.OWN})),
                         [("exempt", self.OWN), ("block", "." + "claude" + SL)])

    def test_the_neighbours_of_the_class(self):
        dot, ctx, home = "." + "claude" + SL, "." + "context" + SL, SL + "home" + SL
        refused = {
            "a named entity": "&period;" + "claude" + SL + "x",
            "a hex entity": "&#x2E;" + "claude" + SL + "x",
            "a zero-padded entity": "&#046;" + "claude" + SL + "x",
            "an escaped dot": "\\." + "claude" + SL + "x",
            "a star": "*" + dot + "x*", "two stars": "**" + dot + "x**", "a strike": "~~" + dot + "x~~",
            "intraword stars": ".cla**" + "ude**" + SL + "x", "an intraword star": ".cla*" + "ude*" + SL + "x",
            "an intraword strike": ".cla~~" + "ude~~" + SL + "x",
            "an HTML tag around a part": "<b>." + "claude</b>" + SL + "x",
            "an HTML comment inside the name": ".cla<!-- -->" + "ude" + SL + "x",
            "an empty tag pair inside the name": ".cla<b></b>" + "ude" + SL + "x",
            "a word-break tag inside the name": ".cla<wbr>" + "ude" + SL + "x",
            "a percent-encoded dot in a link target": "[a](%2E" + "claude" + SL + "x)",
            "a percent-encoded slash in a link target": "[a](." + "claude%2F" + "x)",
            "an entity for a zero-width space": ".cla&#" + "8203;ude" + SL + "x",
            "a named zero-width space": ".cla&Zero" + "WidthSpace;ude" + SL + "x",
            "a named soft hyphen": ".cla&s" + "hy;ude" + SL + "x",
            "an entity for a byte-order mark": ".cla&#x" + "FEFF;ude" + SL + "x",
            "a closing underscore before the slash": "_." + "claude_" + SL + "x",
            "underscores around the name": "._" + "claude_" + SL + "x",
            "a single tilde pair": "~." + "claude~" + SL + "x",
            "an entity in the store": "&#46;" + "context" + SL + "x",
            "a home dir of entities": "&#" + "47;home&#" + "47;u&#" + "47;x",
            "a home dir in emphasis": "_" + home + "u" + SL + "x_",
            "an upper-case store": "." + "CONTEXT" + SL + "x",
            "an escaped path outside a code span": "\\." + "claude\\" + SL + "x",
        }
        # every Default_Ignorable_Code_Point range GitHub shows as nothing, inside the name and before the slash
        for ch in ("\u00ad", "\u034f", "\u061c", "\u115f", "\u17b4", "\u180e", "\u200b", "\u200d", "\u200f",
                   "\u202a", "\u202e", "\u2060", "\u2066", "\u2069", "\u206f", "\u3164", "\ufe00", "\ufe0f",
                   "\ufeff", "\uffa0", "\ufff0", "\U0001bca0", "\U0001d173", "\U000e0001", "\U000e0fff"):
            refused[f"U+{ord(ch):04X} inside the name"] = ".cla" + ch + "ude" + SL + "x"
            refused[f"U+{ord(ch):04X} before the slash"] = "." + "claude" + ch + SL + "x"
        for what, text in refused.items():
            with self.subTest(what=what):
                self.assertIn("block", [c for c, _ in self.verdicts(f"see {text} here")])
        passes = {
            # a doubly encoded entity renders as the entity text, not as the path
            "a doubly encoded entity": "&amp;#46;" + "claude" + SL + "x",
            "an entity without its semicolon": "&#46" + "claude" + SL + "x",  # GitHub shows it as typed
            "an escaped ampersand": "\\&#46;" + "claude" + SL + "x",
            "a name glued to a word": "foo&#46;" + "claude" + SL + "x",
            "an underscore inside a word": "my_" + dot + "x",
            "intraword underscores": ".cla_" + "ude_" + SL + "x",  # `_` is no emphasis inside a word
            "a dunder name": "__init__.py",
            "an entity that is no path": "a &amp; b &lt;c&gt; 50%2E",
            "an accent is visible": ".cla\u0301" + "ude" + SL + "x",  # a combining mark (Mn) renders
            # a code span and a fenced block show their text as typed: an escape or entity there is no path
            "an escaped regex in a code span": "`\\." + "claude\\" + SL + "`",
            "an entity in a code span": "`&#46;" + "claude" + SL + "x`",
            "an entity in a double-backtick span": "``&#46;" + "claude" + SL + "x``",
            # GitHub shows a percent-encoded character in prose as typed; only a link target is decoded
            "a percent-encoded dot in prose": "%2E" + "claude" + SL + "x",
            # a closer with no opener is a literal character
            "a lone underscore before the slash": "." + "claude_" + SL + "x",
            "a lone tilde before the slash": "x~" + SL + "y",
        }
        for what, text in passes.items():
            with self.subTest(what=what):
                self.assertEqual(self.verdicts(f"see {text} here"), [])
        fenced = "```\nsee &#46;" + "claude" + SL + "x\n```\nthen &#46;" + "context" + SL + "y"
        self.assertEqual(self.verdicts(fenced), [("block", ctx)])  # line 4 only, outside the fence
        # CommonMark's fence rule: four spaces of indent or a backtick in a backtick fence's info string open no
        # block, so the next line is rendered; a tilde fence closes only on tildes
        ent = "&#46;" + "claude" + SL + "x"
        for opener in ("    ```", "``` a`b"):
            with self.subTest(opener=opener):
                self.assertEqual(self.verdicts(f"{opener}\n{ent}"), [("block", dot)])
        self.assertEqual([h for h in ol.lint_text(f"~~~~\n```\n{ent}\n~~~~\n{ent}", "review")
                          if h["cls"] == "block"][0]["line"], 5)
        # one rule for code: an invisible character is dropped in a fenced block as in a code span, since both
        # show it as nothing; entities and escapes stay as typed in both
        zw = "." + "claude\u200b" + SL + "x"
        self.assertEqual(self.verdicts(f"```\n{zw}\n```"), [("block", dot)])
        self.assertEqual(self.verdicts(f"see `{zw}`"), [("block", dot)])
        # an unclosed backtick is literal text, not a span: the rendered path after it still counts
        self.assertEqual(self.verdicts("a ` then &#46;" + "claude" + SL + "x"), [("block", dot)])
        # a path the typed line already shows is reported once, not again for its rendered twin
        self.assertEqual(self.verdicts(f"see *{ctx}x*"), [("block", ctx)])

    def test_every_caller_reads_the_spellings(self):
        for what, text in SPELLINGS.items():
            with self.subTest(what=what):
                self.assertTrue(ol.path_hit(f"see {text}"))  # the retro and the self-assessment check
                self.assertEqual([c for c, _ in self.verdicts(text, "comment")], ["warn"])  # warn off review
                post = ol.extract("Bash", {"command": f"gh pr comment 1 --body 'see {text}'"}, "")
                self.assertTrue(ol.check_post(post, tracker=False)["warn"])  # the hook: a warning, as before


TRAILER_START = "Co-" + "Authored-By:"
TOKEN = "gh" + "p_" + "Ab3" * 12  # the GitHub token shape, assembled
TRAILER = TRAILER_START + " Claude <noreply@" + "anthropic.com>"
# origin/main's candidate pattern, before it was made linear: the reference `POST_CANDIDATE_RE` is held to
PLAIN_POST_CANDIDATE_RE = re.compile(
    r"(?<![\w.-])gh\s+(?:api\b[^\n]*?(?:\s-[fFX]|\s--(?:field|raw-field|input|method)\b|\bgraphql\b)"
    r"|(?:pr|issue)\s+(?:[^\n;&|]*\s)?(?:create|comment|edit|review|merge|close|reopen)\b"
    r"|release\s+(?:create|edit)\b)"
    r"|(?<![\w.-])git\b[^\n]*?\bcommit\b")


class LinearInTheText(unittest.TestCase):
    """The pre-tool hook lints every outgoing text inside a 10 s limit and fails open, so no check may cost
    more than a bounded multiple of an ordinary text of the same size, however the text is built."""

    # Each run, repeated to the size on one line (a line break is a marker too). The first block is #899's (the render
    # steps and what feeds the path shapes); then the shapes later found quadratic: a home dir between web URLs, a
    # `[` or `<https://` run (the tracker rule's link strip), runs of attribution openings, a line per character.
    MARKERS = ["*", "_", "~", "\\", "&", "&#", "&#x", "&a", "<", "<a", "<a ", "<!--", "-->", "%", "%2", "`",
               "_*~", "*_", "\\*", "~/", "*.", "_.", "~.", "&#46", "<b>", "​", "`*", "\\&", "<!--*",
               "a/", "a-%2F", "](a%2F", "a-&#47;", "a&sol;", "a\\/", "</b>", "</", "a*/", "-/", "a_/", "a~/",
               "_a_/", "```\n", "    ```\n", "&#8203;",
               "/", "[", "(", "``", "https://", "https://" + "/" * 40, "https://x " + SL + "home" + SL + "u" + SL + " ",
               SL + "tmp" + SL, "." + "claude" + SL, "\n", "[a](", "<https://", "[<", TRAILER_START,
               TRAILER_START + " Claude <", "Generated with [Claude " + "Code]", "gh" + "p_", "sk-", "-----BEGIN ", "|",
               "@", "#", "\t", " "]
    SMALL, LARGE = 32768, 102400  # 3.125 times apart
    # A linear shape grows about 3.1 times from 32 KB to 100 KB, a quadratic one about 9.8 times: the bound sits
    # between. Time is this process's CPU time (`process_time`), so another process's load on a shared runner does
    # not count. The two sizes are timed in turn (small, large, small, large, small, large) and the growth is the
    # best large over the best small; a shape over the bound is judged once more on three fresh rounds and fails
    # only when both judgements are over it. A quadratic shape is over the bound in both.
    GROWTH_BOUND = 6
    # A shape cheaper than 4 times the floor at the small size is repeated inside one timing (both sizes the same
    # number of times, so the ratio is unchanged), doubling until it is 6 times the floor (the best of three then stays over 4): a faster
    # runner then never reads the floor instead of the time. `growth.small` keeps that small timing.
    # The floor is 1 ms: `process_time` ticks in microseconds on the Linux and macOS runners, so 1 ms still keeps a
    # tick from inflating the ratio, and repetition engages only for a shape under 4 ms (a faster runner than today's).
    FLOOR = 0.001
    GROWTH_SRC = (
        f"def growth(fn, small, large, bound, floor={FLOOR}, rounds=3, judgements=2):\n"
        "    def t(x, reps):\n"
        "        s = time.process_time()\n"
        "        for _ in range(reps): fn(x)\n"
        "        return time.process_time() - s\n"
        "    reps = 1\n"
        "    while t(small, reps) < 6 * floor and reps < 4096: reps *= 2\n"
        "    best = float('inf')\n"
        "    for _ in range(judgements):\n"
        "        while True:\n"
        "            a, b = [], []\n"
        "            for _ in range(rounds):\n"
        "                a.append(t(small, reps)); b.append(t(large, reps))\n"
        "            if min(a) >= 4 * floor or reps >= 4096: break\n"
        "            reps *= 2\n"
        "        growth.small = min(a)\n"
        "        best = min(best, min(b) / max(min(a), floor))\n"
        "        if best < bound:\n"
        "            break\n"
        "    return best\n")  # the floor only keeps a timer tick from inflating the ratio

    def slowness(self):
        """How many times slower than the reference this runner is, from a baseline timed in this run (never
        under 1): the hang guards of the children below grow with it. The guards are wall-clock timeouts, so the
        baseline is wall-clock too (`perf_counter`, best of 3), and a loaded runner raises it."""
        best = float("inf")
        for _ in range(3):
            began = time.perf_counter()
            sum(1 for _ in range(1_000_000))
            best = min(best, time.perf_counter() - began)
        return max(1.0, best / 0.04)

    def test_dw1_a_quadratic_shape_fails_the_growth_check(self):
        """The check itself, with the real bound, floor and retry: a made-up function whose cost grows with the
        square of the text is over the bound in both judgements, a linear one under it."""
        ns = {"time": time}
        exec(self.GROWTH_SRC, ns)
        small, large = "x" * 600, "x" * 1860  # the same 3.1 times as 32 KB to 100 KB, at a cost that stays small

        def quadratic(x):
            return sum(1 for _ in range(len(x)) for _ in range(len(x)))  # about 15 ms for 600, over the floor

        def linear(x):
            return sum(1 for _ in range(len(x) * 300))
        self.assertGreaterEqual(ns["growth"](quadratic, small, large, self.GROWTH_BOUND), self.GROWTH_BOUND)
        self.assertGreaterEqual(ns["growth"].small, 4 * self.FLOOR)
        self.assertLess(ns["growth"](linear, small, large, self.GROWTH_BOUND), self.GROWTH_BOUND)
        self.assertGreaterEqual(ns["growth"].small, 4 * self.FLOOR)

    def test_dw1_a_cheap_shape_is_repeated_to_four_times_the_floor_and_a_quadratic_one_still_fails(self):
        """A shape that costs far less than the floor at the small size (a faster runner than today's) is repeated
        until one timing is 4 times the floor; the quadratic made-up one, as cheap as that, is still over the bound
        and a linear one under it."""
        ns = {"time": time}
        exec(self.GROWTH_SRC, ns)
        small, large = "x" * 60, "x" * 186

        def quadratic(x):
            return sum(1 for _ in range(len(x)) for _ in range(len(x)))

        def linear(x):
            return sum(1 for _ in range(len(x) * 30))
        self.assertGreaterEqual(ns["growth"](quadratic, small, large, self.GROWTH_BOUND), self.GROWTH_BOUND)
        self.assertGreaterEqual(ns["growth"].small, 4 * self.FLOOR)
        self.assertLess(ns["growth"](linear, small, large, self.GROWTH_BOUND), self.GROWTH_BOUND)
        self.assertGreaterEqual(ns["growth"].small, 4 * self.FLOOR)

    def test_dw1_a_quadratic_path_fails_the_relative_bound(self):
        """The relative bound of the size tests, against a baseline of about the same cost as the path it judges:
        a path that costs 12 times the baseline is over a bound of 3 times, one that costs the same is under."""
        n = 1_000_000
        base = best_time(lambda: sum(1 for _ in range(n)), 2)
        while base < 0.1:  # a baseline of 0.1 s or more: 12 times it is 1.2 s against a bound of 0.55 s, 2.2 times
            n *= 2         # over, on any CPU, so the constant 0.25 s of the bound cannot flip the two cases
            base = best_time(lambda: sum(1 for _ in range(n)), 2)
        self.assertGreater(best_time(lambda: sum(1 for _ in range(n * 12)), 1), relative_bound(base, 3))
        self.assertLess(best_time(lambda: sum(1 for _ in range(n)), 2), relative_bound(base, 3))

    def test_dw1_every_shape_grows_in_proportion_to_the_text(self):
        """Every rule: review with a tracker rule and a PR file list runs the deny checks, the path shapes in
        both views, the exemption and the tracker key, at 32 KB and 100 KB; the chat surface adds its own rules,
        too. Each shape is judged by how its time grows between the two sizes, review and chat each on their own
        (the same rules at both sizes). In a child, so a quadratic shape fails on its timeout and never
        hangs the suite."""
        prog = (
            "import json, re, sys, time\n"
            f"sys.path.insert(0, {str(BIN)!r})\n"
            "import outbound_lint as ol\n"
            f"{self.GROWTH_SRC}"
            "trk = (re.compile(r'\\b[A-Z]{2,}-\\d+\\b'), 'https://t/{key}')\n"
            f"pr = frozenset({{{('.' + 'claude' + SL + 'x')!r}}})\n"
            "def review(x): ol.lint_text(x, 'review', trk, pr)\n"
            "def chat(x): ol.lint_text(x, 'chat')\n"
            "def fill(m, n): return (m * (n // len(m) + 1))[:n]\n"
            "def judged(m, f):\n"
            f"    g = growth(f, fill(m, {self.SMALL}), fill(m, {self.LARGE}), {self.GROWTH_BOUND})\n"
            "    return [g, growth.small]\n"
            f"print(json.dumps({{f'{{m}} {{f.__name__}}': judged(m, f) for m in {self.MARKERS!r} for f in (review, chat)}}))\n")
        # a hang guard, scaled by a baseline timed in this run
        r = subprocess.run([sys.executable, "-c", prog], capture_output=True, text=True,
                           timeout=480 * self.slowness())
        self.assertEqual(r.returncode, 0, r.stderr)
        for m, (ratio, small) in json.loads(r.stdout).items():
            with self.subTest(marker_and_surface=m):
                self.assertGreaterEqual(small, 4 * self.FLOOR, f"{m!r} timed {small:.4f} s at 32 KB")
                self.assertLess(ratio, self.GROWTH_BOUND, f"{m!r} grew {ratio:.1f} times from 32 KB to 100 KB")

    def test_dw1_the_command_reader_stays_within_ten_times_an_ordinary_command(self):
        """The hook reads the command before it lints the post: the heredoc and `$(cat <<…)` openings without a
        closing line, the candidate test on a run of `git ` or `gh api ` words, a blank-line run in a
        `$(cat <<…)` value, a long quoted word. 64 KB each, against an ordinary inline body of the same size.
        Not judged by growth: a long quoted word costs the standard library's `shlex` the square of its length
        (about 8.5 times from 64 KB to 200 KB, on the lint as on any caller), so a growth bound would fail
        the shapes that are fine at the 64 KB the hook meets. A shape over the bound is timed again (twice at
        most, keeping the best) so a busy runner's one slow run does not fail it."""
        n = 65536

        def fill(m):
            return (m * (n // len(m) + 1))[:n]
        cmds = {
            "heredoc openings": "gh pr comment 1 --body x\n" + fill("x <<A\n"),
            "distinct heredoc openings": "gh pr comment 1 --body x\n" + "".join(f"x <<A{i}\n" for i in range(n // 9)),
            "cat substitutions": 'gh pr comment 1 --body "' + fill("$(cat <<A\n") + '"',
            "git words in a backtick word": "gh pr comment 1 --body \"`x` " + fill("git ") + '"',
            "gh api words": "echo '" + fill("gh api ") + "'; gh pr comment 1 --body x",
            "gh pr words": "echo '" + fill("gh pr x ") + "'; gh pr comment 1 --body x",
            "a blank-line run in a value": "gh pr comment 1 --body \"$(cat <<A\nx" + "\n" * n + 'y)"',
            "continuations": "gh pr comment 1 --body x " + fill("\\\n"),
        }
        prog = (
            "import json, sys, time\n"
            f"sys.path.insert(0, {str(BIN)!r})\n"
            "import outbound_lint as ol\n"
            "def t(c):\n"
            "    s = time.process_time(); p = ol.extract('Bash', {'command': c}, '')\n"
            "    p and ol.check_post(p, tracker=False, chat_send='deny'); return time.process_time() - s\n"
            f"src = open({str(LINT)!r}, encoding='utf-8').read().replace(chr(39), '')[:{n}]\n"
            "base = min(t('gh pr comment 1 --body ' + chr(39) + src + chr(39)) for _ in range(2))\n"
            "cmds = json.load(sys.stdin)\n"
            "def best(c):\n"
            "    b = t(c)\n"
            "    for _ in range(2):\n"
            "        if b < 10 * base + 0.25: break\n"
            "        b = min(b, t(c))\n"
            "    return b\n"
            "print(json.dumps({'base': base, 'runs': {k: best(c) for k, c in cmds.items()}}))\n")
        r = subprocess.run([sys.executable, "-c", prog], input=json.dumps(cmds), capture_output=True, text=True,
                           timeout=240 * self.slowness())
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        for k, secs in got["runs"].items():
            with self.subTest(command=k):
                self.assertLess(secs, 10 * got["base"] + 0.25, f"{k} took {secs:.2f} s, ordinary {got['base']:.3f} s")

    def test_the_linear_readers_give_the_answers_of_the_patterns_they_replace(self):
        """Each reader that replaced a pattern scan answers as the pattern does, on random texts made of the
        pieces the pattern reads (a fixed seed, so a failure repeats)."""
        rnd = random.Random(930)

        def gen(parts, k=40):
            return "".join(rnd.choice(parts) for _ in range(rnd.randint(0, k)))
        attr = [TRAILER_START, TRAILER_START.lower(), " Claude", "Claude", " Opus 4.5", " Code", "-4", " ", "\t", "<",
                ">", "x", "noreply@" + "anthropic.com", "<noreply@" + "anthropic.com>", "Generated with [Claude " + "Code]",
                ":", "\r", "\v", "\n"]
        link = ["[", "]", "(", ")", "<", ">", "https://", "http://", "a", " ", "x]", "](", "<https://", "\t"]
        cand = ["gh", " ", "  ", "\n", "api", "pr", "issue", "release", "create", "comment", "edit", "-f", " -f",
                " --field", "graphql", "git", "commit", ";", "&", "|", "x", ".", "-", "review", "\t", "--input"]
        shell = ["'", '"', "\\", "\n", "\\\n", "a", " ", "$", "`"]
        here = ["<<", "<<-", "'", '"', "EOF", "EO", "E", "A", "\n", " ", "\t", "x", "$(cat ", ")", "cat > f ", "$(",
                "<<'EOF'", "EOFX"]
        unheredoc = re.compile(r"\s*\$\(\s*cat\s*<<-?\s*['\"]?(\w+)['\"]?\n(.*?)\n\s*\1\s*\n?\s*\)\s*$", re.S)
        with unittest.mock.patch.object(ol, "_ATTR_DIRECT", 0):  # the windowed reading on every line
            for _ in range(3000):
                x = gen(attr)
                line = x.replace("\n", "")
                self.assertEqual(ol._attribution(line), [m.group(0) for m in ol.ATTRIBUTION_RE.finditer(line)], x)
                lines = x.splitlines() or [""]
                want: dict = {}
                for n, ln in enumerate(lines, 1):
                    want.setdefault(n, []).extend(("secret", what) for rx, what in ol.SECRET_RES if rx.search(ln))
                    want.setdefault(n, []).extend(("attribution", m.group(0)) for m in ol.ATTRIBUTION_RE.finditer(ln))
                self.assertEqual(ol._deny_hits(x, lines), {n: v for n, v in want.items() if v}, x)
        for _ in range(3000):
            x = gen(link)
            self.assertEqual(ol._strip_links(x), ol.LINK_RE.sub("", x), x)
            x = gen(cand)
            self.assertEqual(ol.post_candidate(x), bool(PLAIN_POST_CANDIDATE_RE.search(x)), x)
            x = gen(shell)
            self.assertEqual(ol.join_continuations(x), join_continuations_by_character(x), x)
            x = gen(here)
            self.assertEqual([(m.start(), m.end(), m.group(1), m.group(2), m.group(3), m.group(4)) for m in ol._heredocs(x)],
                             [(m.start(), m.end(), m.group(1), m.group(2), m.group(3), m.group(4))
                              for m in ol.HEREDOC_RE.finditer(x)], x)
            f = lambda m: f"<{m.group(1)}|{m.group(2)}|{m.group(3)}>"  # noqa: E731
            self.assertEqual(ol._cut_substs(x, f), ol.SUBST_RE.sub(f, x), x)
            m = unheredoc.match(x)
            self.assertEqual(ol._unheredoc(x), m.group(2) if m else x, x)
        words = ["a", "b", " ", "  ", "\t", "\r", "\n", "'", '"', "\\", "#", "(", ")", ";", "<", ">", "|", "&", "x y", "$",
                 "`", "''", '""', "\\\n", "=", "-", "\\\\", '\\"', "\x0b", "\u2028", "\xa0", "a#b", "'#'", '"a\\$b"']

        def split(f, x):
            try:
                return f(x)
            except ValueError:
                return "unbalanced"
        for _ in range(20000):
            x = gen(words, 16)
            self.assertEqual(split(ol._fast_tokens, x), split(ol._raw_tokens, x), x)

    def test_a_heredoc_tag_closes_on_a_prefix_only_up_to_64_characters(self):
        """The one place a linear reader differs from its pattern (`_TAG_PREFIX_MAX`): an unquoted tag also closes
        on a line that holds a prefix of it, as `HEREDOC_RE` backtracks into `(\\w+)`, but only on a prefix of up
        to 64 characters. No shell closes a heredoc on a prefix of its tag, so a longer one is not looked for."""
        tag = "T" * 80
        for k, same in ((10, True), (ol._TAG_PREFIX_MAX, True), (ol._TAG_PREFIX_MAX + 1, False)):
            cmd = f"cat <<{tag}\nbody\n{tag[:k]}\nrest\n"
            with self.subTest(prefix=k):
                got = [(m.start(), m.end()) for m in ol._heredocs(cmd)]
                want = [(m.start(), m.end()) for m in ol.HEREDOC_RE.finditer(cmd)]
                self.assertEqual(len(want), 1)
                self.assertEqual(got == want, same, (got, want))
                self.assertEqual(got, want if same else [])
        quoted = f"cat <<'{tag}'\nbody\n{tag[:10]}\n"  # a quoted tag closes on the whole tag only, in both
        self.assertEqual(list(ol._heredocs(quoted)), [])
        self.assertEqual(list(ol.HEREDOC_RE.finditer(quoted)), [])

    def test_the_attribution_reading_was_worked_out_on_this_pattern(self):
        """`_attribution` reads the shape of commit_style.py's pattern (where each alternative opens and ends): a
        change there must come back to it, and this test says so."""
        self.assertEqual(ol.ATTRIBUTION_RE.pattern,
                         r"Generated with \[Claude Code\]"
                         r"|Co-Authored-By:\s*Claude(?:\s+(?:Code|Opus|Sonnet|Haiku|Fable)(?:[\s-]?\d+(?:\.\d+)*)?)?\s*<[^>\n]*>"
                         r"|Co-Authored-By:[^\n<]*<noreply@anthropic\.com>")
        self.assertEqual(ol.ATTRIBUTION_RE.flags & re.I, re.I)


def join_continuations_by_character(cmd: str) -> str:
    """origin/main's `join_continuations`, one character at a time: the reference the chunked one is held to."""
    out, i, n, sq, dq = [], 0, len(cmd), False, False
    while i < n:
        c = cmd[i]
        if sq:
            out.append(c)
            sq = c != "'"
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            if cmd[i + 1] == "\n":
                i += 2
                continue
            out.append(cmd[i:i + 2])
            i += 2
            continue
        if c == "'" and not dq:
            sq = True
        elif c == '"':
            dq = not dq
        out.append(c)
        i += 1
    return "".join(out)


def best_time(fn, tries=3, limit=None):
    """The best of up to `tries` timings of `fn()`; stops early once one is under `limit`. A busy runner stretches a
    timing, never the best of several, and a bound is judged against a baseline timed in the same run."""
    best = float("inf")
    for _ in range(tries):
        began = time.process_time()
        fn()
        best = min(best, time.process_time() - began)
        if limit is not None and best < limit:
            break
    return best


def relative_bound(base, factor):
    """What a timing may cost against a baseline of the same size timed in the same run (the constant absorbs
    timer noise on a small baseline)."""
    return factor * base + 0.25


class SizePolicy(unittest.TestCase):
    """The owner's decision of 2026-12-05: past `LINT_MAX` the secret and attribution checks still read all of
    the text and the result names the checks it skipped; nothing a GitHub body can hold is ever skipped."""

    def big(self, *inserts: str) -> str:
        filler = "an ordinary line of prose here\n"
        n = ol.LINT_MAX // len(filler) + 10
        lines = [filler.rstrip("\n")] * n
        for i, x in enumerate(inserts):
            lines[(i + 1) * n // (len(inserts) + 1)] = x
        return "\n".join(lines) + "\n"

    def test_dw2_past_the_size_the_deny_checks_read_all_of_it_and_the_result_names_what_it_skipped(self):
        home = SL + "home" + SL + "someone" + SL + "x"
        text = self.big(f"see {home}", TRAILER, f"key {TOKEN}") + f"the last line holds {TOKEN}"
        self.assertGreater(len(text), ol.LINT_MAX)
        n_last = len(text.splitlines())
        hits = ol.lint_text(text, "comment")
        rules = [(h["rule"], h["cls"]) for h in hits]
        self.assertIn(("attribution", "block"), rules)
        self.assertEqual([h["line"] for h in hits if h["rule"] == "secret"][-1], n_last)  # the very end is read
        self.assertNotIn("local-path", [r for r, _ in rules])
        skipped = [h for h in hits if h["rule"] == "skipped"]
        self.assertEqual(len(skipped), 1)
        self.assertEqual((skipped[0]["cls"], skipped[0]["line"]), ("warn", 0))
        self.assertIn("local-path", skipped[0]["match"])
        self.assertIn(str(ol.LINT_MAX), skipped[0]["match"])
        self.assertNotIn(TOKEN, json.dumps(hits))
        # the names follow the rules that would have run: the tracker key with a tracker, the chat rules on chat
        trk = (re.compile(r"KEY-\d+"), "")
        self.assertIn("tracker-key", [h for h in ol.lint_text(text, "comment", trk) if h["rule"] == "skipped"][0]["match"])
        self.assertIn("chat-mention", [h for h in ol.lint_text(text, "chat") if h["rule"] == "skipped"][0]["match"])
        # on review and reply a local path blocks, so a skipped path check blocks there too
        self.assertEqual([h["cls"] for h in ol.lint_text(text, "review") if h["rule"] == "skipped"], ["block"])
        # the hook's verdict: denied for the token and the trailer, the skipped checks named as a warning
        verdict = ol.check_post({"surface": "comment", "what": "gh pr comment", "texts": [("body", text)],
                                 "chat": None, "footer": False}, tracker=False)
        self.assertTrue(any(d.startswith("secret") for d in verdict["deny"]))
        self.assertTrue(any(d.startswith("attribution") for d in verdict["deny"]))
        self.assertTrue(any(w.startswith("skipped in the body: local-path") for w in verdict["warn"]), verdict["warn"])
        r = run_lint(text, "--surface", "comment")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("warn skipped line 0: local-path", r.stdout)

    def test_nothing_a_github_body_holds_is_skipped(self):
        self.assertGreaterEqual(ol.LINT_MAX, 125_000)  # release notes, the largest body GitHub takes
        self.assertEqual(ol.SHELL_MAX, ol.LINT_MAX)
        home = SL + "home" + SL + "someone" + SL + "x"
        text = ("x" * 99 + "\n") * (ol.LINT_MAX // 100 - 1) + f"see {home}"
        self.assertLessEqual(len(text), ol.LINT_MAX)
        self.assertEqual([h["rule"] for h in ol.lint_text(text, "comment")], ["local-path"])

    def test_dw2_a_command_past_the_shell_size_gets_the_verdict_of_a_shorter_one(self):
        """Past SHELL_MAX the words are split by the linear reader, so the post is read as in a short command: its
        body is one text (the token denied; past LINT_MAX the skipped checks named), and no post stays no post."""
        body = self.big(f"key {TOKEN}").replace("'", "")
        cmd = f"gh pr comment 1 --body '{body}'"
        self.assertGreater(len(cmd), ol.SHELL_MAX)
        post = ol.extract("Bash", {"command": cmd}, "")
        self.assertEqual((post["what"], post["surface"], post["texts"]), ("gh pr comment", "comment", [("body", body)]))
        verdict = ol.check_post(post, tracker=False)
        self.assertTrue(any(d.startswith("secret") for d in verdict["deny"]))
        self.assertTrue(any("skipped" in w for w in verdict["warn"]))
        self.assertIsNone(ol.extract("Bash", {"command": f"echo '{body}'"}, ""))  # no post candidate: still no post

    def tmp(self) -> Path:
        d = Path(tempfile.mkdtemp(prefix="kit-size-test."))
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def verdict(self, cmd: str, cwd: Path) -> dict:
        post = ol.extract("Bash", {"command": cmd}, str(cwd))
        self.assertIsNotNone(post, cmd[:80])
        return ol.check_post(post, tracker=False, chat_send="deny")

    def test_past_the_shell_size_every_body_source_gets_mains_verdict(self):
        """Each shape behind 300 KB of padding (before and after it) gets origin/main's verdict, which main reached
        in about 1.4 s and this reaches in hundredths: a body file named in double quotes, single quotes or with
        `\\ `, a relative one after `cd`, `--body-file=f`, one a heredoc in the command writes, `cat f |` into
        `-F -`, `-F - < f`, for `gh pr comment` and `gh pr review` (denied, as on main); one after `cd "$D"` or
        missing (not checked, a warning, as on main: the file is not found); a clean file (allowed, no warning).
        `--body "$(cat f)"` is denied where main only warned: the file is read now."""
        d = self.tmp()
        (d / "sub").mkdir()
        for name, text in (("a b.md", TRAILER), ("body.md", TRAILER), ("sub/g", TRAILER), ("clean.md", "fine")):
            (d / name).write_text(f"hello\n{text}\n", encoding="utf-8")
        pad = "x" * 300_000
        shapes = {
            'gh pr comment 1 --body-file "a b.md"': "deny", "gh pr comment 1 --body-file 'a b.md'": "deny",
            "gh pr comment 1 --body-file a\\ b.md": "deny", "cd sub && gh pr comment 1 --body-file g": "deny",
            "gh pr comment 1 --body-file=body.md": "deny", "cat body.md | gh pr comment 1 -F -": "deny",
            f"cat > w.md <<'EOF'\nhi\n{TRAILER}\nEOF\ngh pr comment 1 --body-file w.md": "deny",
            "gh pr comment 1 -F - < body.md": "deny", 'gh pr review 1 --comment --body-file "a b.md"': "deny",
            'gh pr comment 1 --body "$(cat body.md)"': "deny",
            'cd "$D" && gh pr comment 1 --body-file g': "warn", "gh pr comment 1 --body-file gone.md": "warn",
            "gh pr comment 1 --body-file clean.md": "allow",
        }
        for shape, want in shapes.items():
            for cmd in (f"echo {pad} && {shape}", f"{shape}; echo {pad}"):
                with self.subTest(shape=shape, padded="before" if cmd.startswith("echo") else "after"):
                    post = ol.extract("Bash", {"command": cmd}, str(d))
                    self.assertEqual(post["what"], "gh pr review" if "review" in shape else "gh pr comment")
                    v = ol.check_post(post, tracker=False, chat_send="deny")
                    got = "deny" if v["deny"] else "warn" if v["warn"] else "allow"
                    self.assertEqual(got, want, v)
                    if want == "warn":
                        self.assertTrue(v["unchecked"], v)

    def test_a_path_in_a_command_past_the_shell_size_warns_on_its_line(self):
        """The words are split past SHELL_MAX too, so a local path in a post's value warns on the value's own line,
        and the padding beside the post is not linted as the post."""
        home = SL + "home" + SL + "someone" + SL + "x"
        cmd = f"echo {'x' * 300_000} && gh pr comment 1 --body 'ok\nsee {home}'"
        v = ol.check_post(ol.extract("Bash", {"command": cmd}, ""), tracker=False, chat_send="deny")
        self.assertEqual(v["deny"], [])
        self.assertEqual([w.split(":")[0] for w in v["warn"]], ["local-path in the body line 2"])

    def test_the_shell_size_is_one_budget_over_every_script_of_a_command(self):
        """Twelve `bash <<X` scripts, each just under SHELL_MAX, once cost a second each to split; the budget is
        one count over the whole command, so past it the linear reader splits the rest: within three times the cost of
        one such script (the split of 12 would cost 12 times), every post read (a token in the last script denied)."""
        script = "gh pr comment 1 --body ok\necho " + "y" * 261_000 + "\n"  # one long word: what shlex is slow on
        self.assertLess(len(script), ol.SHELL_MAX)
        cmd = "".join(f"bash <<'X{i}'\n{script}X{i}\n" for i in range(12))
        cmd += f"bash <<'Z'\ngh pr comment 1 --body 'key {TOKEN}'\nZ\n"
        one = f"bash <<'X0'\n{script}X0\n" + "bash <<'Z'\ngh pr comment 1 --body 'ok'\nZ\n"
        base = best_time(lambda: ol.check_post(ol.extract("Bash", {"command": one}, ""), tracker=False, chat_send="deny"), 2)
        out = {}

        def run():
            out["post"] = ol.extract("Bash", {"command": cmd}, "")
            out["v"] = ol.check_post(out["post"], tracker=False, chat_send="deny")
        secs = best_time(run, limit=relative_bound(base, 3))
        post, v = out["post"], out["v"]
        self.assertLess(secs, relative_bound(base, 3), f"12 scripts {secs:.2f} s, one script {base:.2f} s")
        self.assertEqual(post["what"], " + ".join(["gh pr comment"] * 13))
        self.assertTrue(any(x.startswith("secret") for x in v["deny"]), v)

    def test_past_the_shell_size_a_command_with_more_posts_than_posts_max_is_denied(self):
        """Past SHELL_MAX each post costs a look through the whole command, so more than POSTS_MAX posts there are
        not read: denied, never a silent pass. Under SHELL_MAX the same posts are all read."""
        posts = "; ".join(["gh pr comment 1 --body ok"] * (ol.POSTS_MAX + 2))
        v = ol.check_post(ol.extract("Bash", {"command": f"echo {'x' * 300_000}; {posts}"}, ""), tracker=False)
        self.assertTrue(any(x.startswith("too-large") and str(ol.POSTS_MAX) in x for x in v["deny"]), v)
        self.assertEqual(ol.check_post(ol.extract("Bash", {"command": posts}, ""), tracker=False)["deny"], [])

    def test_past_the_shell_size_post_posts_max_plus_one_is_denied_even_in_the_last_segment(self):
        """Up to POSTS_MAX posts are read past SHELL_MAX: exactly POSTS_MAX pass, one more is denied, also when the
        extra post is the command's last segment (it was once read as a 65th post)."""
        pad = f"echo {'x' * 300_000}; "
        for n, denied in ((ol.POSTS_MAX, False), (ol.POSTS_MAX + 1, True)):
            with self.subTest(posts=n):
                post = ol.extract("Bash", {"command": pad + "; ".join(["gh pr comment 1 --body ok"] * n)}, "")
                v = ol.check_post(post, tracker=False)
                self.assertEqual(any(x.startswith("too-large") and str(ol.POSTS_MAX) in x for x in v["deny"]), denied, v)
                self.assertEqual(post["what"].count("gh pr comment"), ol.POSTS_MAX)

    def test_a_cat_substitution_of_a_file_the_command_writes_first_is_not_read_from_disk(self):
        """`$(cat f)` follows the body-file rule: a file an earlier segment writes is not read from disk (the copy
        there is stale, so its token is no deny), a heredoc that writes it gives its text (a leak there is denied),
        and a file the command does not write is read (a leak denied)."""
        d = self.tmp()
        (d / "f.md").write_text(f"old {TOKEN}\n", encoding="utf-8")
        for cmd, want in (
            ("printf 'fine' > f.md; gh pr comment 1 --body \"$(cat f.md)\"", "warn"),
            ("echo fine | tee f.md; gh pr comment 1 --body \"$(cat f.md)\"", "warn"),
            (f"cat > f.md <<'EOF'\nhi\n{TRAILER}\nEOF\ngh pr comment 1 --body \"$(cat f.md)\"", "deny"),
            ('gh pr comment 1 --body "$(cat f.md)"', "deny"),
        ):
            with self.subTest(cmd=cmd[:40]):
                v = self.verdict(cmd, d)
                got = "deny" if v["deny"] else "warn" if v["warn"] else "allow"
                self.assertEqual(got, want, v)
                if want == "warn":
                    self.assertTrue(v["unchecked"], v)

    def test_past_the_shell_size_a_command_with_more_words_than_words_max_is_denied(self):
        """Each word past SHELL_MAX costs a few microseconds (a million `a;` took 3.5 s, eight 28 s), so a long
        command with more than WORDS_MAX words is not split: denied fast, never a silent pass or a hook timeout.
        A long command of few words is read, and one that is no post stays none."""
        many = "gh pr comment 1 --body ok; echo " + "a;" * (ol.WORDS_MAX + 10)
        self.assertGreater(len(many), ol.SHELL_MAX)
        ordinary = "gh pr comment 1 --body ok; echo " + "a;" * (ol.WORDS_MAX - 10)  # the same size, words just under the cap
        base = best_time(lambda: ol.check_post(ol.extract("Bash", {"command": ordinary}, ""), tracker=False), 2)
        out = {}
        secs = best_time(lambda: out.update(v=ol.check_post(ol.extract("Bash", {"command": many}, ""), tracker=False)),
                         limit=relative_bound(base, 3))
        v = out["v"]
        self.assertLess(secs, relative_bound(base, 3), f"denied in {secs:.2f} s, ordinary command {base:.3f} s")
        self.assertTrue(any(x.startswith("too-large") and str(ol.WORDS_MAX) in x for x in v["deny"]), v)
        self.assertIsNone(ol.extract("Bash", {"command": "echo " + "a;" * (ol.WORDS_MAX + 10)}, ""))
        few = f"echo {'x' * 300_000} && gh pr comment 1 --body ok"
        self.assertEqual(ol.check_post(ol.extract("Bash", {"command": few}, ""), tracker=False)["deny"], [])
        prose = "gh pr comment 1 --body '" + "see it. " * (ol.WORDS_MAX + 10) + "'"  # one quoted word: read
        self.assertEqual(ol.check_post(ol.extract("Bash", {"command": prose}, ""), tracker=False)["deny"], [])

    def test_past_body_max_a_post_is_denied_for_its_size(self):
        """Past BODY_MAX nothing is read, so the hook denies the call and names the size instead of letting it
        through unchecked: a body file, a stdin file, a command, an MCP text. A command that is no post stays none."""
        d = self.tmp()
        with open(d / "big.md", "w", encoding="utf-8") as f:
            f.write("x" * (ol.BODY_MAX + 10))
        for cmd in ("gh pr comment 1 --body-file big.md", "gh pr comment 1 -F - < big.md",
                    "cat big.md | gh pr comment 1 -F -", "gh pr comment 1 --body '" + "x" * (ol.BODY_MAX + 5) + "'",
                    f"gh pr comment 1 --label {'x' * 300_000} --body-file big.md"):
            with self.subTest(cmd=cmd[:50]):
                v = self.verdict(cmd, d)
                self.assertTrue(any(x.startswith("too-large") and str(ol.BODY_MAX) in x for x in v["deny"]), v)
        post = ol.extract("mcp__github__add_issue_comment", {"body": "x" * (ol.BODY_MAX + 1)}, "")
        self.assertTrue(any(x.startswith("too-large") for x in ol.check_post(post, tracker=False)["deny"]))
        self.assertIsNone(ol.extract("Bash", {"command": "python3 - <<'E'\n" + "x" * (ol.BODY_MAX + 5) + "\nE"}, ""))

    def test_dw2_a_body_file_past_the_old_one_mib_bound_is_read(self):
        tmp = Path(tempfile.mkdtemp(prefix="kit-size-test."))
        self.addCleanup(shutil.rmtree, tmp, True)
        f = tmp / "body.md"
        f.write_text(("prose " * 20 + "\n") * (3 * (1 << 20) // 121) + TOKEN + "\n", encoding="utf-8")
        verdict = ol.check_post(ol.extract("Bash", {"command": f"gh pr comment 1 --body-file {f}"}, str(tmp)),
                                tracker=False)
        self.assertTrue(any(d.startswith("secret") for d in verdict["deny"]), verdict)
        self.assertEqual(verdict["unchecked"], [])


class FencedTextOneReader(unittest.TestCase):
    """The retro's and the self-assessment's `path_hit` read a fenced block the way `lint_text` does."""

    def test_dw3_path_hit_and_lint_text_agree_on_a_path_inside_a_fenced_block(self):
        spelled = "&#46;" + "claude" + SL + "x"  # an entity: a fenced block shows it as typed, so no path
        plain = "." + "claude" + SL + "x"  # a path typed as it is: one inside a fence too
        cases = {
            f"```\nsee {spelled}\n```": False,
            f"~~~\nsee {spelled}\n~~~": False,
            f"```\nsee {plain}\n```": True,
            f"see {spelled}": True,
            f"```\nx\n```\nsee {spelled}": True,  # after the fence closes the line renders again
            f"    ```\nsee {spelled}": True,  # four spaces of indent open no fence
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                lint = any(h["rule"] == "local-path" for h in ol.lint_text(text, "comment"))
                self.assertEqual((bool(ol.path_hit(text)), lint), (want, want))


if __name__ == "__main__":
    unittest.main()
