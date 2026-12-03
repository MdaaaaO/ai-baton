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
import shutil
import subprocess
import sys
import tempfile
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
]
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


if __name__ == "__main__":
    unittest.main()
