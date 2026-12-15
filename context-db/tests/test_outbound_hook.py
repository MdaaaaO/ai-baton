"""The PreToolUse hook lints a post before it leaves (#800): `ctx_adapter.py hook pre-tool-use` runs outbound_lint's
`extract` and `check_post` on a `gh`/`git commit`/GitHub or Slack MCP call. A secret, an AI attribution line and a
direct chat send are denied (the reason names the rule, never the token); a local path, a bare tracker key and a
missing footer are warnings the call goes through with; an error in the lint lets the call through and writes one
hooks.log line; a call that is no post still exits in the fast path, before any import.
Each case that must be denied sits next to one that must pass. Every token, trailer and home path here is built from
parts at run time, so none sits in the repo as a literal. Temp CONTEXT_ROOT only; stdlib unittest, no network.
Run: make -C .claude/context-db test T=test_outbound_hook."""
from __future__ import annotations
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parents[2]
BIN = KIT / "context-db" / "bin"
ADAPTER = BIN / "ctx_adapter.py"
sys.path.insert(0, str(BIN))

import outbound_lint as ol  # noqa: E402

TOKEN = "gh" + "p_" + "Ab3" * 12  # the GitHub token shape, assembled
TRAILER = "Co-" + "Authored-By: Claude <noreply@" + "anthropic.com>"
HOME_PATH = "/" + "home" + "/someone/notes.md"
SCRUB = ("CONTEXT_ROOT", "CLAUDE_PROJECT_DIR", "CTX_STORE", "CLAUDE_CODE_SESSION_ID", "KIT_SCRATCH", "CLAUDE_JOB_DIR",
         "XDG_RUNTIME_DIR")


def bash(cmd: str) -> dict:
    return {"tool_name": "Bash", "tool_input": {"command": cmd}}


class Hook(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="kit-outbound-hook-test."))
        self.addCleanup(shutil.rmtree, self.t, True)
        self.root = self.t / ".context"
        self.env_dir = self.root / "reference" / "env"
        self.root.mkdir()
        self.scratch = self.t / "scratch"
        self.scratch.mkdir()
        self.env = {k: v for k, v in os.environ.items() if k not in SCRUB}
        self.env.update(CONTEXT_ROOT=str(self.root), KIT_SCRATCH=str(self.scratch))

    def config(self, cfg) -> None:
        self.env_dir.mkdir(parents=True, exist_ok=True)
        self.env_dir.joinpath("config.json").write_text(cfg if isinstance(cfg, str) else json.dumps(cfg))

    def run_hook(self, payload: dict, *pyflags: str) -> subprocess.CompletedProcess:
        payload = {"session_id": "s-1", "cwd": str(self.t), **payload}
        return subprocess.run([sys.executable, *pyflags, str(ADAPTER), "hook", "pre-tool-use"], input=json.dumps(payload),
                              env=self.env, cwd=str(self.t), capture_output=True, text=True, timeout=60)

    def out(self, payload: dict) -> dict | None:
        r = self.run_hook(payload)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout.strip() else None

    def denied(self, payload: dict) -> str:
        o = self.out(payload)
        self.assertIsNotNone(o, payload)
        self.assertEqual(o.get("permissionDecision"), "deny", o)
        return o["permissionDecisionReason"]

    def passes(self, payload: dict) -> str:
        """The call goes through: no decision. Returns the warning text the model reads ('' when none)."""
        o = self.out(payload)
        if o is None:
            return ""
        self.assertNotIn("permissionDecision", o, o)
        return o.get("additionalContext", "")

    def log_lines(self) -> list[str]:
        log = self.scratch / "hooks.log"
        return log.read_text(encoding="utf-8").splitlines() if log.is_file() else []

    # DW-1
    def test_a_comment_with_a_token_is_denied_naming_the_rule_not_the_token(self):
        for payload in (bash(f'gh pr comment 5 --body "the key is {TOKEN}"'),
                        bash(f"cat > c.md <<'EOF'\nthe key is {TOKEN}\nEOF\ngh pr comment 5 -F c.md"),
                        bash(f"gh api repos/o/r/issues/5/comments -f body='{TOKEN}'"),
                        {"tool_name": "mcp__github__add_issue_comment", "tool_input": {"body": TOKEN}}):
            with self.subTest(payload=payload):
                reason = self.denied(payload)
                self.assertIn("secret", reason)
                self.assertIn("GitHub token", reason)
                self.assertNotIn(TOKEN, reason)
                self.assertNotIn(TOKEN[4:], reason)
        self.assertEqual(self.passes(bash('gh pr comment 5 --body "the key is rotated"')), "")
        self.assertEqual(self.passes(bash(f"echo {TOKEN} | wc -c")), "")  # no post: never linted

    def test_a_token_shape_in_a_code_fence_is_still_denied(self):
        # decided: a fence documents nothing safely — the text still leaves with the token in it
        self.denied(bash(f'gh issue comment 5 --body "```\n{TOKEN}\n```"'))

    # DW-2
    def test_a_commit_with_an_attribution_trailer_is_denied_and_without_it_passes(self):
        msg = "feat(x): a change\n\nbody line"
        for cmd in (f'git commit -m "{msg}\n\n{TRAILER}"',
                    f"git commit -m \"$(cat <<'EOF'\n{msg}\n\n{TRAILER}\nEOF\n)\"",
                    f'git -C sub commit -q -m "feat: x" -m "{TRAILER}"',
                    f"cat > m.txt <<'EOF'\n{msg}\n{TRAILER}\nEOF\ngit commit -F m.txt"):
            with self.subTest(cmd=cmd):
                self.assertIn("attribution", self.denied(bash(cmd)))
        for cmd in (f'git commit -m "{msg}"',
                    f"git commit -m \"$(cat <<'EOF'\n{msg}\nEOF\n)\"",
                    f"cat > m.txt <<'EOF'\n{msg}\nEOF\ngit commit -F m.txt"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.passes(bash(cmd)), "")

    def test_what_is_not_an_attribution_commit_passes(self):
        human = "Co-" + "Authored-By: Claude Monet <claude@example.org>"  # a human named Claude
        self.assertEqual(self.passes(bash(f'git commit -m "feat: x" -m "{human}"')), "")
        self.assertEqual(self.passes(bash(f'git log --grep "{TRAILER}"')), "")  # a search, not a post
        self.assertEqual(self.passes(bash(f'grep -rn "{TRAILER}" docs')), "")
        # a commit message is checked for the deny rules only: a path in it is no warning
        self.assertEqual(self.passes(bash(f'git commit -m "fix: read {HOME_PATH}"')), "")

    # DW-3
    def test_a_chat_send_is_denied_by_default_and_passes_with_allow(self):
        send = {"tool_name": "mcp__slack__slack_send_message", "tool_input": {"channel_id": "C1", "message": "hi"}}
        self.assertIn("chat-send", self.denied(send))
        self.config({"outbound": {"chat_send": "deny"}})
        self.assertIn("chat-send", self.denied(send))
        self.config({"outbound": {"chat_send": "allow"}})
        self.assertEqual(self.passes(send), "")
        self.config({"outbound": {"chat_send": "yes"}})
        self.assertIn("'yes'", self.denied(send))  # a bad value is named, and the default holds
        self.config("{broken")
        self.assertIn("unreadable", self.denied(send))

    def test_a_draft_is_never_denied_for_being_a_draft(self):
        draft = {"tool_name": "mcp__slack__slack_send_message_draft",
                 "tool_input": {"channel_id": "C1", "message": "## Status\nall good"}}
        for cfg in (None, {"outbound": {"chat_send": "deny"}}, {"outbound": {"chat_send": "allow"}}):
            with self.subTest(cfg=cfg):
                if cfg is not None:
                    self.config(cfg)
                self.assertIn("chat-heading", self.passes(draft))  # a format hit is a warning only
        self.assertIn("secret", self.denied({**draft, "tool_input": {"message": TOKEN}}))  # a secret is one everywhere

    # DW-4
    def test_a_local_path_goes_through_with_a_warning(self):
        warn = self.passes(bash(f'gh pr comment 5 --body "see {HOME_PATH}"'))
        self.assertIn("local-path", warn)
        warn = self.passes({"tool_name": "mcp__github__add_issue_comment", "tool_input": {"body": f"see {HOME_PATH}"}})
        self.assertIn("local-path", warn)

    def test_a_bare_key_on_a_tracker_that_is_not_github_goes_through_with_a_warning(self):
        self.config({"tracker": {"kind": "jira", "key_regex": "[A-Z]{3,}-[0-9]+",
                                 "url_template": "https://tracker.example/{key}"}})
        self.assertIn("tracker-key", self.passes(bash('gh pr comment 5 --body "fixes KEY-123"')))
        self.assertEqual(self.passes(bash('gh pr comment 5 --body "fixes [KEY-123](https://tracker.example/KEY-123)"')), "")
        self.config({"tracker": {"kind": "github", "key_regex": "#[0-9]+"}})
        self.assertEqual(self.passes(bash('gh pr comment 5 --body "fixes #12"')), "")

    def test_a_new_pr_without_the_footer_is_a_warning(self):
        warn = self.passes(bash('gh pr create -t "feat: x (#1)" --body "Closes #1"'))
        self.assertIn("missing-footer", warn)
        self.assertEqual(self.passes(bash('gh pr create -t "feat: x (#1)" --body "Closes #1\n\nsession \\`lane-a\\`"')), "")
        self.assertEqual(self.passes(bash('gh pr comment 5 --body "done"')), "")  # a comment needs no footer

    # DW-5
    def load(self):
        spec = importlib.util.spec_from_file_location("ctx_adapter_outbound_test", ADAPTER)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return mod

    def test_a_lint_that_raises_lets_the_call_through_and_logs_one_line(self):
        mod = self.load()
        for target in ("extract", "check_post", "lint_text", "tracker_rule"):
            with self.subTest(target=target):
                log = self.scratch / "hooks.log"
                log.unlink(missing_ok=True)
                mod._RAW_STDIN = json.dumps(bash(f'gh pr comment 5 --body "{TOKEN}"'))
                with mock.patch.dict(os.environ, {"CONTEXT_ROOT": str(self.root), "KIT_SCRATCH": str(self.scratch)}), \
                        mock.patch.object(ol, target, side_effect=RuntimeError("boom")):
                    self.assertEqual(mod.hook("pre-tool-use"), "")
                lines = self.log_lines()
                self.assertEqual(len(lines), 1, lines)
                self.assertIn("outbound lint did not run", lines[0])
                self.assertNotIn(TOKEN, lines[0])

    def test_an_unreadable_body_file_goes_through_with_a_warning_and_one_log_line(self):
        warn = self.passes(bash("gh pr comment 5 -F no-such-file.md"))
        self.assertIn("not checked", warn)
        lines = self.log_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("not checked", lines[0])

    def test_a_text_past_the_size_limit_is_denied_on_a_token_and_names_the_checks_it_skipped(self):
        body = self.t / "big.md"
        line = "an ordinary line of prose\n"
        body.write_text(line * (ol.LINT_MAX // len(line) + 1) + f"the key is {TOKEN}\n", encoding="utf-8")
        reason = self.denied(bash(f"gh pr comment 5 -F {body}"))
        self.assertIn("GitHub token", reason)
        self.assertIn("skipped in the body: local-path", reason)  # the warning rides along with the deny
        self.assertNotIn(TOKEN, reason)
        body.write_text(line * (ol.LINT_MAX // len(line) + 1), encoding="utf-8")
        self.assertIn("skipped in the body: local-path", self.passes(bash(f"gh pr comment 5 -F {body}")))

    def test_a_missing_or_broken_env_store_still_denies_a_token(self):
        self.assertFalse(self.env_dir.exists())
        self.denied(bash(f'gh pr comment 5 --body "{TOKEN}"'))
        self.config("{broken")
        reason = self.denied(bash(f'gh pr comment 5 --body "{TOKEN}"'))
        self.assertIn("secret", reason)

    # DW-6
    def imported(self, payload: dict) -> tuple[set[str], str]:
        r = self.run_hook(payload, "-X", "importtime")
        self.assertEqual(r.returncode, 0, r.stderr)
        mods = {ln.split("|")[-1].strip() for ln in r.stderr.splitlines() if ln.startswith("import time:")}
        return mods, r.stdout

    def test_a_call_that_is_no_post_exits_in_the_fast_path(self):
        heavy = {"outbound_lint", "kit_profile", "leak_shapes", "commit_style", "argparse", "subprocess", "lease"}
        for payload in (bash("ls -la"), bash("git status && git log --oneline -3"), bash("gh pr view 5"),
                        bash("grep -rn commitment docs"),
                        {"tool_name": "mcp__drive__search", "tool_input": {"q": "x"}},
                        {"tool_name": "Agent", "tool_input": {"prompt": "x"}}):
            with self.subTest(payload=payload):
                mods, out = self.imported(payload)
                self.assertEqual(out, "")
                self.assertFalse(mods & heavy, sorted(mods & heavy))
        mods, _ = self.imported(bash('gh pr comment 5 --body "x"'))  # the control: a post reaches the lint
        self.assertIn("outbound_lint", mods)

    def test_every_post_extract_reads_is_a_fast_path_candidate(self):
        mod = self.load()
        cmds = ['gh pr comment 5 --body "x"', 'gh issue create -t "x" -b "y"', 'gh pr review 5 --approve -b "y"',
                "gh api repos/o/r/issues/1/comments -f body=x", 'git commit -m "feat: x"', 'git -C d commit -m "x"',
                'cd sub && gh pr edit 5 --body "x"', '/usr/bin/gh pr create -t "x" -b "y"',
                'gh pr merge 5 --squash --body "x"', "cat > b <<'EOF'\nx\nEOF\ngh pr create -t x -F b",
                'gh pr create \\\n  -t x \\\n  -b "y"', 'git -C d \\\n  commit -m "x"', 'timeout 9 git commit -m "x"',
                'gh pr close 5 -c "x"', 'gh issue reopen 5 --comment "x"', 'gh release create v1 --notes "x"',
                "gh api graphql -f query='mutation { x }'", "gh api repos/o/r/pulls/5/reviews --input r.json",
                "bash -c 'gh pr comment 5 --body x'", 'git commit -m "x" --trailer "K: v"']
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(ol.extract("Bash", {"command": cmd}, str(self.t)))
                self.assertTrue(mod._post_candidate(bash(cmd)))
        for name in ("mcp__github__create_pull_request", "mcp__slack__slack_send_message",
                     "mcp__github__merge_pull_request", "mcp__github__add_issue_comment",
                     "mcp__slack__slack_send_message_draft", "mcp__github__create_or_update_file"):
            self.assertTrue(mod._post_candidate({"tool_name": name, "tool_input": {}}))

    # review 1 of PR 837: every form below passed silently at bc3628e; now each is denied or "not checked"
    def test_a_value_that_starts_with_a_dash_or_is_attached_is_read(self):  # S1
        for cmd in (f'gh pr comment 5 --body "- first point\n- the key is {TOKEN}"',
                    f'gh issue create -t x -b "-- note: {TOKEN}"', f'gh pr comment 5 -b"{TOKEN}"'):
            with self.subTest(cmd=cmd):
                self.assertIn("secret", self.denied(bash(cmd)))
        for cmd in (f'git commit -m "- tidy\n\n{TRAILER}"', f'git commit -m"x\n\n{TRAILER}"'):
            with self.subTest(cmd=cmd):
                self.assertIn("attribution", self.denied(bash(cmd)))
        for cmd in ('gh pr comment 5 --body "- first point\n- the key is rotated"', 'git commit -m "- tidy"',
                    'gh pr create -t x -b "- one\n- two\n\nsession \\`a\\`"'):  # no false missing-footer either
            with self.subTest(cmd=cmd):
                self.assertEqual(self.passes(bash(cmd)), "")

    def test_a_heredoc_on_stdin_is_the_body(self):  # S2
        for cmd, rule in ((f"gh pr comment 5 --body-file - <<'EOF'\nkey {TOKEN}\nEOF", "secret"),
                          (f"cat <<'EOF' | gh pr comment 5 -F -\nkey {TOKEN}\nEOF", "secret"),
                          (f"git commit -F - <<'EOF'\nfeat: x\n\n{TRAILER}\nEOF", "attribution")):
            with self.subTest(cmd=cmd):
                self.assertIn(rule, self.denied(bash(cmd)))
                self.assertEqual(self.passes(bash(cmd.replace(TOKEN, "rotated").replace(TRAILER, "Refs: #1"))), "")
        self.assertIn("not checked", self.passes(bash("python3 gen.py | gh pr comment 5 -F -")))  # stdin elsewhere

    def test_a_line_continuation_keeps_the_command_whole(self):  # S3
        self.assertIn("secret", self.denied(bash(f'gh pr create \\\n  --title "feat: x" \\\n  --body "key {TOKEN}"')))
        self.assertIn("attribution", self.denied(bash(f'git -C repo \\\n  commit -m "x\n\n{TRAILER}"')))
        self.assertEqual(self.passes(bash('gh pr create \\\n  --title "feat: x" \\\n  --body "x\n\nsession \\`a\\`"')),
                         "")
        self.assertEqual(self.passes(bash('git -C repo \\\n  commit -m "feat: x"')), "")

    def test_a_quote_inside_a_cat_heredoc_substitution_does_not_cut_the_message(self):  # W1
        cmd = f"git commit -m \"$(cat <<'EOF'\nRevert \"feat: x\"\n\n{TRAILER}\nEOF\n)\""
        self.assertIn("attribution", self.denied(bash(cmd)))
        self.assertEqual(self.passes(bash(cmd.replace(TRAILER, "Refs: #1"))), "")
        self.assertIn("not checked", self.passes(bash('gh pr comment 5 --body "unbalanced')))

    def test_an_expansion_or_a_file_written_first_is_not_checked(self):  # W2
        for cmd in ('gh pr comment 5 --body "$(cat body.md)"', 'gh pr comment 5 --body "$BODY"',
                    'gh pr comment 5 --body "`cat body.md`"', "python3 gen.py > c.md && gh pr comment 5 -F c.md"):
            with self.subTest(cmd=cmd):
                self.assertIn("not checked", self.passes(bash(cmd)))
        (self.t / "c.md").write_text(f"stale {TOKEN}")  # a stale file with a token is no false deny
        self.assertIn("not checked", self.passes(bash("python3 gen.py > c.md && gh pr comment 5 -F c.md")))
        self.assertIn("secret", self.denied(bash(f'gh pr comment 5 --body "$BODY {TOKEN}"')))  # typed text still counts
        for cmd in ("gh pr comment 5 --body 'costs $5'", 'gh pr comment 5 --body "costs \\$5"'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.passes(bash(cmd)), "")

    def test_the_other_post_forms_are_read(self):  # W3
        for cmd, rule in ((f'git commit -m "feat: x" --trailer "{TRAILER}"', "attribution"),
                          (f'timeout 60 git commit -m "x\n\n{TRAILER}"', "attribution"),
                          (f'env X=1 git commit -m "x\n\n{TRAILER}"', "attribution"),
                          (f"bash -c 'gh pr comment 5 --body \"{TOKEN}\"'", "secret"),
                          (f'gh pr close 5 --comment "{TOKEN}"', "secret"),
                          (f'gh issue close 5 -c "{TOKEN}"', "secret"),
                          (f'gh release create v1 --notes "{TOKEN}"', "secret"),
                          (f"gh api repos/o/r/pulls/5/reviews -f 'comments[][body]={TOKEN}'", "secret"),
                          (f"gh api graphql -f query='mutation {{ addComment(input:{{body:\"{TOKEN}\"}}) {{ x }} }}'",
                           "secret"),
                          (f"cat > r.json <<'EOF'\n{{\"body\": \"{TOKEN}\"}}\nEOF\n"
                           "gh api repos/o/r/pulls/5/reviews --input r.json", "secret")):
            with self.subTest(cmd=cmd):
                self.assertIn(rule, self.denied(bash(cmd)))
        for cmd in ('git commit -m "feat: x" --trailer "Reviewed-by: A <a@example.org>"', "gh pr close 5",
                    'gh release create v1 --notes "first cut"', "gh api graphql -f query='query { viewer { login } }'",
                    "gh api repos/o/r/pulls/5/reviews -f event=APPROVE", 'bash -c "ls -la"'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.passes(bash(cmd)), "")
        self.assertIn("not checked", self.passes(bash("gh api repos/o/r/pulls/5/reviews --input review.json")))

    def test_a_mention_is_no_post(self):  # N2
        self.assertEqual(self.passes(bash(f'echo gh pr comment 5 --body "{TOKEN}"')), "")
        self.assertEqual(self.passes({"tool_name": "mcp__github__get_issue", "tool_input": {"title": TOKEN}}), "")
        self.assertIn("secret", self.denied(bash(f'echo x && gh pr comment 5 --body "{TOKEN}"')))
        for cmd in ('git commit -m "docs: run \\`gh pr create\\` first"', "git commit -m 'docs: run `gh pr create` first'"):
            with self.subTest(cmd=cmd):  # a post that mentions a post shape in literal backticks
                self.assertEqual(self.passes(bash(cmd)), "")

    def test_an_mcp_text_it_does_not_read_is_not_checked(self):  # N3
        warn = self.passes({"tool_name": "mcp__github__create_or_update_file",
                            "tool_input": {"message": "docs: x", "content": "text"}})
        self.assertIn("not checked", warn)

    def test_a_read_call_exits_in_the_fast_path(self):  # N1
        heavy = {"outbound_lint", "kit_profile", "argparse", "subprocess"}
        for payload in (bash("gh api repos/o/r/pulls/5 --jq .title"),
                        {"tool_name": "mcp__github__get_file_contents", "tool_input": {"path": "x"}},
                        {"tool_name": "mcp__slack__slack_read_channel", "tool_input": {"channel_id": "C1"}}):
            with self.subTest(payload=payload):
                mods, out = self.imported(payload)
                self.assertEqual(out, "")
                self.assertFalse(mods & heavy, sorted(mods & heavy))

    # review 3 of PR 837: shlex glues punctuation (`);`, `));`), so a post after a command substitution was lost
    def test_a_post_after_a_command_substitution_is_read(self):
        msg = "fix: x\n\n"
        self.assertIn("attribution", self.denied(bash(f'BR=$(git branch --show-current); git commit -m "{msg}{TRAILER}"')))
        self.assertEqual(self.passes(bash(f'BR=$(git branch --show-current); git commit -m "{msg}Refs: #1"')), "")
        for pre in ("x=$(date); ", "n=$((a+1)); "):
            with self.subTest(pre=pre):
                self.assertIn("secret", self.denied(bash(f'{pre}gh pr comment 1 -b "key {TOKEN}"')))
                self.assertEqual(self.passes(bash(f'{pre}gh pr comment 1 -b "key rotated"')), "")

    def test_every_glued_separator_still_separates(self):
        post = f'gh pr comment 1 -b "key {TOKEN}"'
        for cmd in (f"true &&({post})", f"false ||({post})", f"{{ {post}; }}", f"( cd sub && {post} )",
                    f"$(git rev-parse HEAD)|{post}", f"{post} &", f"x=$(date)&&{post}",
                    f"case $x in a) {post};; esac", f"case $x in a) true;;\nb) {post};; esac",
                    f"gh pr comment 1 -F - <<< 'key {TOKEN}'", f"(x=$(date); {post})"):
            with self.subTest(cmd=cmd):
                self.assertIn("secret", self.denied(bash(cmd)))
                self.assertEqual(self.passes(bash(cmd.replace(TOKEN, "rotated"))), "")

    def test_a_post_form_the_parser_does_not_place_is_not_checked(self):
        must_warn = ("ssh build-host gh pr comment 1 -b x", "find . -name m.txt -exec git commit -F {} \\;",
                     "x=`git commit -m wip`", "parallel gh pr comment {} -b x ::: 1 2",
                     "watch -n 60 gh issue comment 1 -b x", "doas gh pr create -t x -b y",
                     "flock lockfile git commit -m x", "unbuffer gh pr review 1 --approve -b x",
                     "gh pr comment 1 -b 'x", "proxychains gh api repos/o/r/issues/1/comments -f body=x",
                     "script -q -e out.log gh release create v1 --notes x")
        for cmd in must_warn:
            with self.subTest(cmd=cmd):
                self.assertIn("not checked", self.passes(bash(cmd)))
        self.assertIn("secret", self.denied(bash(f"bash <<'EOF'\ngh pr comment 1 -b \"{TOKEN}\"\nEOF")))
        self.assertIn("secret", self.denied(bash(f"echo 'gh pr comment 1 -b {TOKEN}' | sh")))
        self.assertEqual(self.passes(bash("bash <<'EOF'\ngh pr comment 1 -b rotated\nEOF")), "")

    def test_a_read_stays_silent(self):
        must_stay_silent = (
            "gh api -X GET repos/o/r/pulls/5", "gh api --method GET search/issues -f q=x", "gh pr view 5 --comments",
            "gh pr list --search review", "gh pr checks 5", "gh pr diff 5", "gh issue view 5", "gh issue list -l bug",
            "gh run view 1 --log-failed", "git log --grep commit", "git show HEAD", "git status; echo commit",
            "git diff --stat", 'grep -rn "gh pr comment" docs', "echo 'git commit -m x'",
            "rg 'gh pr (create|comment)' skills", "git commit --amend --no-edit", "gh pr merge 5 --squash",
            'BR=$(git branch --show-current); echo "$BR"', 'echo "$(git log -1 --grep commit)"',
            't=$(gh pr view 5 --json title -q .title); echo "$t"', "git log --oneline | grep -c commit")
        for cmd in must_stay_silent:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.passes(bash(cmd)), "")

    def test_the_fast_path_pattern_is_outbound_lints(self):
        mod = self.load()
        self.assertEqual(mod._POST_RE, ol.POST_CANDIDATE_RE.pattern)  # the linear reading, one pattern in both
        self.assertEqual(mod._MCP_WRITE, ol.MCP_WRITE_RE.pattern)

    def test_the_fast_path_answers_as_the_plain_pattern_it_replaced(self):
        """The fast path's linear pattern gives origin/main's plain pattern's answer on random commands made of the
        pieces it reads (a fixed seed, so a failure repeats)."""
        import random
        import re
        mod = self.load()
        plain = re.compile(
            r"(?<![\w.-])gh\s+(?:api\b[^\n]*?(?:\s-[fFX]|\s--(?:field|raw-field|input|method)\b|\bgraphql\b)"
            r"|(?:pr|issue)\s+(?:[^\n;&|]*\s)?(?:create|comment|edit|review|merge|close|reopen)\b"
            r"|release\s+(?:create|edit)\b)"
            r"|(?<![\w.-])git\b[^\n]*?\bcommit\b")
        rnd = random.Random(931)
        parts = ["gh", " ", "  ", "\n", "\\\n", "api", "pr", "issue", "release", "create", "comment", "edit", "-f",
                 " -f", " --field", "graphql", "git", "commit", ";", "&", "|", "x", ".", "-", "review", "\t", "--input"]
        for _ in range(3000):
            cmd = "".join(rnd.choice(parts) for _ in range(rnd.randint(0, 40)))
            self.assertEqual(mod._post_candidate(bash(cmd)), bool(plain.search(cmd.replace("\\\n", ""))), cmd)

    def test_the_fast_path_stays_fast_on_a_run_of_git_words(self):
        """DW-4: the hook's own candidate test once scanned a line of `git ` words to its end once per word (64 KB:
        9 s, past half of the 10 s limit). A call that is no post, and one that posts after the run."""
        for n in (65536, 1 << 20):
            run = ("git " * (n // 4 + 1))[:n]
            for cmd, posts in ((f"echo '{run}'", False), (f"echo '{run}'; gh pr comment 5 --body ok", True)):
                with self.subTest(size=n, posts=posts):
                    start = time.perf_counter()
                    r = self.run_hook(bash(cmd))
                    secs = time.perf_counter() - start
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertLess(secs, 5, f"{n} characters of git words took {secs:.2f} s")
                    if not posts:
                        self.assertEqual(r.stdout, "")

    def test_a_body_past_body_max_is_denied_and_names_the_size(self):
        """Past BODY_MAX nothing in the body is read, so the hook denies the call instead of failing open."""
        big = self.t / "big.md"
        with open(big, "w", encoding="utf-8") as f:
            f.write("x" * (ol.BODY_MAX + 10))
        reason = self.denied(bash(f"gh pr comment 5 --body-file {big}"))
        self.assertIn("too-large", reason)
        self.assertIn(str(ol.BODY_MAX + 10), reason)
        self.assertIn(str(ol.BODY_MAX), reason)
        big.write_text("x" * 100, encoding="utf-8")
        self.assertNotIn("too-large", self.passes(bash(f"gh pr comment 5 --body-file {big}")))



if __name__ == "__main__":
    unittest.main()
