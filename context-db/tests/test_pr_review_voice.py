"""the runner drafts in the workspace's own wording.
fetch-context.sh copies config.json `voice_file` (a path from the workspace root) to `$CTX/voice.md`, 30 lines at most, and writes
none when the key is unset; a bad or unreadable path is one line in errors.txt and exit 0. A head move also removes the files the
runner, the walk and post.sh wrote for the old head. `submit-review.sh preview` warns on stderr, with `max_sentence_words` set, when a
sentence is longer, and changes nothing else. Stub `gh` on PATH in a temp dir, never GitHub.
Run: make -C context-db test T=test_pr_review_voice."""
from __future__ import annotations
import json
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pr_review_scripts as base_tests  # noqa: E402  (the module, so its own cases are not collected here)
import test_pr_review_preview as preview_tests  # noqa: E402
import test_pr_review_post as post_tests  # noqa: E402
from tests import hermetic_env  # noqa: E402

FILE = {"filename": "a.txt", "status": "added", "changes": 1, "additions": 1, "deletions": 0}
# The shared stub gh answers neither the compare call nor the diff read, so each fetch retried both after fetch-context.sh's
# `sleep 2` (4 of its 4.5 seconds). A no-op `sleep` first on the test's PATH keeps every call and its retry, without the wait.
def no_wait(bin_dir: Path) -> None:
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "sleep").chmod(0o755)


def words(n: int) -> str:
    return " ".join(f"word{i}" for i in range(n)) + "."


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class VoiceFile(unittest.TestCase):
    def setUp(self):
        self.h = base_tests.FetchContextStub("run_fetch")
        self.h.setUp()
        self.addCleanup(shutil.rmtree, self.h.tmp, True)
        no_wait(self.h.tmp / "bin")
        self.ws = self.h.tmp / "ws"
        (self.ws / "rules").mkdir()
        (self.ws / "rules" / "voice.md").write_text("".join(f"rule line {i}\n" for i in range(1, 41)))

    def cfg(self, **kw):
        self.h.state_dir.joinpath("config.json").write_text(json.dumps({"bundle_max_files": 60, "bundle_max_kb": 200, **kw}))

    def fetch(self, extra=None):
        r, out = self.h.run_fetch([FILE], extra_env=extra)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return out

    def test_set_writes_at_most_30_lines_and_unset_writes_none_or_removes_the_old_one(self):
        self.cfg(voice_file="rules/voice.md")
        out = self.fetch()
        lines = (out / "voice.md").read_text().splitlines()
        self.assertEqual((len(lines), lines[0], lines[-1]), (30, "rule line 1", "rule line 30"))
        self.assertIn("truncated to 30 lines / 8192 bytes", (out / "errors.txt").read_text())
        self.cfg(voice_file=None)  # unset again: the file of the earlier fetch is removed
        out = self.fetch()
        self.assertFalse((out / "voice.md").exists())
        self.assertNotIn("voice", (out / "errors.txt").read_text())

    def test_a_short_file_is_copied_whole(self):
        (self.ws / "rules" / "voice.md").write_text("plain words\nshort sentences\n")
        self.cfg(voice_file="rules/voice.md")
        self.assertEqual((self.fetch() / "voice.md").read_text(), "plain words\nshort sentences\n")

    def test_a_bad_value_is_one_errors_line_no_file_and_exit_0(self):
        outside = self.h.tmp / "outside.md"
        outside.write_text("not the workspace\n")
        (self.ws / "rules" / "link.md").symlink_to(outside)
        (self.ws / "rules" / "dir").mkdir()
        for value in ("rules/missing.md", str(outside), "rules/link.md", 7, False, "", "rules/a\nb.md"):
            self.cfg(voice_file=value)
            out = self.fetch()
            self.assertFalse((out / "voice.md").exists(), value)
            err = [ln for ln in (out / "errors.txt").read_text().splitlines() if "voice_file" in ln]
            self.assertEqual(len(err), 1, (value, err))
            self.assertNotIn(str(self.h.state_dir), err[0])  # no absolute home path in the line; the value is shown as JSON

    def test_a_head_move_removes_what_was_written_for_the_old_head_and_keeps_post_log(self):
        mine = ("triage.json", "sheet.json", "traps.json", "ff.json", "impact.json",
                "request.draft.json", "walk.json", "kb.json", "request.json", "request.json.tmp")
        out = self.fetch()
        for n in mine + ("post.log",):
            (out / n).write_text("[]")
        (out / "post.log").write_text("exit 15 record\n")
        out = self.fetch()  # the same head keeps them
        self.assertTrue(all((out / n).exists() for n in mine + ("post.log",)))
        moved = json.loads(base_tests.PR_JSON)
        moved["head"]["sha"] = "c" * 40
        out = self.fetch({"STUB_PR_JSON": json.dumps(moved)})
        self.assertEqual([n for n in mine if (out / n).exists()], [])
        log = (out / "post.log").read_text().splitlines()  # post.sh's exit 15 sends a person here: kept, one separator appended
        self.assertEqual(log[0], "exit 15 record")
        self.assertEqual(len(log), 2)
        self.assertRegex(log[1], r"^-- head \w{7} -> ccccccc, fetch \d{4}-\d\d-\d\d$")

    def test_a_voice_file_inside_a_repo_checkout_or_under_worktrees_is_refused(self):
        import subprocess
        (self.ws / "co").mkdir()
        subprocess.run(["git", "init", "-q", str(self.ws / "co")], check=True, env=hermetic_env(self.h.tmp))
        (self.ws / "co" / "style.md").write_text("PR branch text\n")
        (self.ws / ".worktrees" / "pr1").mkdir(parents=True)
        (self.ws / ".worktrees" / "pr1" / "style.md").write_text("PR branch text\n")
        for value in ("co/style.md", ".worktrees/pr1/style.md"):
            self.cfg(voice_file=value)
            out = self.fetch()
            self.assertFalse((out / "voice.md").exists(), value)
            err = [ln for ln in (out / "errors.txt").read_text().splitlines() if "voice_file" in ln]
            self.assertEqual((len(err), "outside any repo checkout" in err[0]), (1, True), (value, err))
        self.cfg(voice_file="rules/voice.md")  # a plain file in the workspace is still read
        self.assertTrue((self.fetch() / "voice.md").exists())

    def git_init(self, d):
        import subprocess
        subprocess.run(["git", "init", "-q", str(d)], check=True, env=hermetic_env(self.h.tmp))

    def voice_err(self, out):
        return [ln for ln in (out / "errors.txt").read_text().splitlines() if "voice_file" in ln]

    def test_the_context_stores_own_repo_may_hold_the_file_but_a_nested_checkout_in_it_may_not(self):
        store = self.ws / ".context"
        (store / "style.md").write_text("store text\n")
        self.cfg(voice_file=".context/style.md")  # the store is a plain directory: read
        self.assertEqual((self.fetch() / "voice.md").read_text(), "store text\n")
        self.git_init(store)  # the store is its own repository: still read
        self.assertEqual((self.fetch() / "voice.md").read_text(), "store text\n")
        (store / "co").mkdir()
        self.git_init(store / "co")  # a checkout someone put under the store: refused
        (store / "co" / "style.md").write_text("PR branch text\n")
        self.cfg(voice_file=".context/co/style.md")
        out = self.fetch()
        self.assertEqual((out / "voice.md").exists(), False)
        self.assertEqual(len(self.voice_err(out)), 1)
        self.git_init(self.ws / "elsewhere")  # a repository elsewhere in the workspace: refused
        (self.ws / "elsewhere" / "style.md").write_text("x\n")
        self.cfg(voice_file="elsewhere/style.md")
        out = self.fetch()
        self.assertEqual((out / "voice.md").exists(), False)
        self.assertIn("inside the context store", self.voice_err(out)[0])

    def test_a_symlinked_store_root_is_resolved_before_the_compare(self):
        real = self.ws / "ctxreal"
        (self.ws / ".context").rename(real)
        (self.ws / ".context").symlink_to(real)
        self.git_init(real)
        (real / "style.md").write_text("store text\n")
        self.cfg(voice_file=".context/style.md")
        self.assertEqual((self.fetch() / "voice.md").read_text(), "store text\n")

    def test_the_byte_cap_cuts_at_a_line_and_at_a_character_and_a_big_first_line_is_cut_not_unreadable(self):
        self.cfg(voice_file="rules/voice.md")
        cases = {"lines": "".join(("x" * 399) + "\n" for _ in range(40)),  # 40 lines of 400 bytes: 20 whole lines fit
                 "utf8": "\u00e4" * 5000,  # 10000 bytes on one line: cut inside the cap, not inside a character
                 "huge": "y" * (300 * 1024)}  # first line far over the pipe buffer
        for name, text in cases.items():
            (self.ws / "rules" / "voice.md").write_text(text, encoding="utf-8")
            out = self.fetch()
            data = (out / "voice.md").read_bytes()
            errs = (out / "errors.txt").read_text()
            self.assertLessEqual(len(data), 8192, name)
            data.decode("utf-8")  # a partial character would raise
            self.assertIn("truncated to 30 lines / 8192 bytes", errs, name)
            self.assertNotIn("could not be read", errs, name)
            if name == "lines":
                self.assertTrue(data.endswith(b"\n") and len(data.splitlines()) == 20, len(data.splitlines()))
            else:
                self.assertGreater(len(data), 8000, name)
        (self.ws / "rules" / "voice.md").write_text("short\n")
        self.assertNotIn("truncated", (self.fetch() / "errors.txt").read_text())


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class SentenceWarning(unittest.TestCase):
    # one stub workspace for the class: each preview writes its own config.json and request first, and nothing else changes
    @classmethod
    def setUpClass(cls):
        cls.p = preview_tests.PreviewShowsWhatPosts("preview")
        cls.p.setUp()
        cls.addClassCleanup(shutil.rmtree, cls.p.tmp, True)
        cls.cfgfile = cls.p.tmp / "ws" / ".context" / "state" / "pr-review" / "config.json"

    def run_preview(self, comments, body="", **cfg):
        self.cfgfile.write_text(json.dumps({"footer": "", "auto_approve": {"mode": "off"}, **cfg}))
        req = self.p.tmp / "req.json"
        req.write_text(json.dumps({"event": "COMMENT", "body": body, "comments": comments}))
        import subprocess
        return subprocess.run(["bash", str(preview_tests.SUBMIT), "preview", "--repo", preview_tests.REPO, "--pr", preview_tests.PR,
                               "--head", preview_tests.HEAD, "--request", str(req)], env=self.p.env(preview_tests.FILES),
                              capture_output=True, text=True, timeout=30)

    def voice_lines(self, r):
        return [ln for ln in r.stderr.splitlines() if "voice" in ln]

    def test_warns_once_on_a_30_word_sentence_and_exits_0_with_the_output_unchanged(self):
        c = [{"path": "a.txt", "line": 1, "body": "Short one. " + words(30)}, {"path": "a.txt", "line": 2, "body": "Fine."}]
        base = self.run_preview(c)
        r = self.run_preview(c, max_sentence_words=25)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.voice_lines(r), ["warning: voice: 1 sentence(s) over 25 words (comment 1 (a.txt:1))"])
        self.assertEqual(r.stdout, base.stdout, "the preview on stdout, digest included, is byte-identical")
        self.assertEqual([ln for ln in r.stderr.splitlines() if "voice" not in ln], base.stderr.splitlines())

    def test_no_warning_at_the_limit_in_code_or_when_the_key_is_unset(self):
        at_limit = {"path": "a.txt", "line": 1, "body": words(25)}
        code = {"path": "a.txt", "line": 2, "body": "```\n" + words(40) + "\n```\nand `" + words(40) + "` end."}
        r = self.run_preview([at_limit, code], max_sentence_words=25)
        self.assertEqual((r.returncode, self.voice_lines(r)), (0, []), r.stderr)
        long_c = [{"path": "a.txt", "line": 1, "body": words(60)}]
        for cfg in ({}, {"max_sentence_words": None}):
            r = self.run_preview(long_c, **cfg)
            self.assertEqual((r.returncode, self.voice_lines(r)), (0, []), r.stderr)
            self.assertNotIn("voice", r.stdout)

    def test_the_body_and_a_list_item_count_and_a_bad_value_warns_without_refusing(self):
        r = self.run_preview([{"path": "a.txt", "line": 1, "body": "- " + words(30) + "\n- ok"}], body=words(30), max_sentence_words=25)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.voice_lines(r), ["warning: voice: 2 sentence(s) over 25 words (body, comment 1 (a.txt:1))"])
        for bad in (0, -3, 2.5, "25", True, False, ""):
            r = self.run_preview([{"path": "a.txt", "line": 1, "body": words(60)}], max_sentence_words=bad)
            self.assertEqual(r.returncode, 0, (bad, r.stderr))
            self.assertEqual(len(self.voice_lines(r)), 1, (bad, r.stderr))
            self.assertIn("digest:", r.stdout)

    def test_a_table_is_no_prose_and_words_of_any_script_count(self):
        table = "| a | b |\n|---|---|\n" + "\n".join(f"| {words(8)} | {words(8)} |" for _ in range(6))
        r = self.run_preview([{"path": "a.txt", "line": 1, "body": "Intro line.\n\n" + table}], max_sentence_words=25)
        self.assertEqual((r.returncode, self.voice_lines(r)), (0, []), r.stderr)
        cyr = " ".join("\u0441\u043b\u043e\u0432\u043e" for _ in range(30)) + "."
        r = self.run_preview([{"path": "a.txt", "line": 1, "body": cyr}], max_sentence_words=25)
        self.assertEqual(len(self.voice_lines(r)), 1, r.stderr)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class PostRemovesVoice(unittest.TestCase):
    def test_post_sh_removes_voice_md_with_the_bundle_and_keeps_a_persons_file(self):
        h = post_tests.Unattended("test_dw1_posts_a_fixture_comment_appends_the_ledger_and_removes_the_bundle")
        h.setUp()
        self.addCleanup(shutil.rmtree, h.tmp, True)
        h.bundle(findings=h.WARN, comments=h.COMMENT)
        (h.ctx / "voice.md").write_text("plain words\n")
        (h.ctx / "my-notes.md").write_text("mine")
        r = h.post()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(p.name for p in h.ctx.iterdir()), ["my-notes.md"])


if __name__ == "__main__":
    unittest.main()
