"""carousel_check.py — the Stop hook that blocks a turn once when it ends on a prose ask or offer with no AskUserQuestion
call.

Hook inputs are fixtures piped to the script with invented text: a flagged reply prints one `{"decision": "block",
"reason": …}` JSON line and exits 0; a silent case prints nothing and exits 0; the stop after a block
(`stop_hook_active`) is never blocked; an input it cannot judge blocks nothing and exits 1 with one stderr line. Also the pattern checks (`kind`), the headless `Decisions` block, the
turn walker the stats script shares, and the wiring of the hook in hooks.json and settings.json.
Stdlib unittest. Run: make -C .claude/context-db test T=test_carousel_check."""
from __future__ import annotations
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
BIN = HERE.parent / "bin"
SCRIPT = BIN / "carousel_check.py"
sys.path.insert(0, str(BIN))
import carousel_check  # noqa: E402
import carousel_stats  # noqa: E402


def user(text="go"):
    return {"type": "user", "message": {"role": "user", "content": text}}


def tool_result():
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}}


def says(text):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def calls(name):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": name, "input": {}}]}}


COMPACT = {"type": "system", "subtype": "compact_boundary"}


def hook(recs, **extra):
    """Run the hook on a transcript made of `recs`; return (exit code, stdout)."""
    return hook_run(recs, **extra)[:2]


def hook_run(recs, env=None, **extra):
    """Run the hook on a transcript made of `recs`; return (exit code, stdout, stderr). `env` adds to the environment."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "t.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
        payload = {"hook_event_name": "Stop", "transcript_path": str(path), "stop_hook_active": False, **extra}
        r = subprocess.run([sys.executable, str(SCRIPT), "hook"], input=json.dumps(payload), capture_output=True, text=True,
                           env={**os.environ, **(env or {})} if env else None)
        return r.returncode, r.stdout, r.stderr


class Flagged(unittest.TestCase):
    def assert_flagged(self, recs, **extra):
        code, out = hook(recs, **extra)
        self.assertEqual(code, 0)
        out = json.loads(out)
        self.assertEqual(sorted(out), ["decision", "reason"])
        self.assertEqual(out["decision"], "block")
        msg = out["reason"]
        self.assertIn("AskUserQuestion", msg)
        self.assertNotIn("\n", msg)  # one line, the one the model reads
        return msg

    def test_an_optional_offer_at_the_end(self):
        msg = self.assert_flagged([user(), says("Done, the report is in the folder.\n\nTell me if you want the long version.")])
        self.assertIn("offer", msg)

    def test_a_question_at_the_end(self):
        msg = self.assert_flagged([user(), says("Both branches build.\n\nWhich of the two should the merge use?")])
        self.assertIn("question", msg)

    def test_a_waits_for_you_list(self):
        text = "Everything else is merged.\n\n**Waits for you**\n- the release tag\n- the old branch cleanup"
        msg = self.assert_flagged([user(), says(text)])
        self.assertIn("waits-list", msg)

    def test_the_reply_comes_from_the_hook_input_when_given(self):
        self.assert_flagged([user(), says("All done.")], last_assistant_message="All done. Want me to run the other suite too?")

    def test_a_carousel_in_an_earlier_turn_does_not_cover_this_turn(self):
        self.assert_flagged([user(), calls("AskUserQuestion"), tool_result(), says("Picked."), user("next"),
                             says("Fixed.\nLet me know if you want it applied to the other repo.")])

    def test_tool_results_do_not_start_a_new_turn(self):
        recs = [user(), calls("AskUserQuestion"), tool_result(), says("Applied.\nLet me know if you need more.")]
        self.assertEqual(hook(recs), (0, ""))  # the carousel is in the same turn


class Silent(unittest.TestCase):
    def assert_silent(self, recs, **extra):
        self.assertEqual(hook(recs, **extra), (0, ""))

    def test_a_status_report_that_asks_nothing(self):
        self.assert_silent([user(), says("Merged the change.\n\nThe suite is green, 3 files changed, nothing is waiting.")])

    def test_the_turn_called_the_carousel(self):
        self.assert_silent([user(), calls("AskUserQuestion"), tool_result(), says("Which one do you prefer? Tell me if unsure.")])

    def test_a_headless_decisions_block(self):
        text = ("Built the report.\n\nDecisions\n1. Publish now? — (1) yes, Recommended (2) no\n"
                "2. Which label? — (1) docs, Recommended (2) fix")
        self.assert_silent([user(), says(text)])
        self.assert_silent([user(), says(text.replace("Decisions", "**Decisions**"))])

    def test_a_question_inside_a_code_block(self):
        text = "The prompt reads:\n\n```\nWould you like to continue?\n```\n"
        self.assert_silent([user(), says(text)])
        self.assert_silent([user(), says("The prompt reads `should I continue?` and nothing more.")])

    def test_a_question_in_the_middle_is_not_the_end(self):
        text = "Why did it fail? The cache was stale.\nI cleared it and reran; the check passes.\nThe fix is in the branch."
        self.assert_silent([user(), says(text)])

    def test_a_turn_that_ended_on_a_tool_call(self):
        self.assert_silent([user(), says("Want me to look?"), calls("Bash")])

    def test_stop_hook_active_is_silent(self):
        self.assert_silent([user(), says("Tell me if you want more.")], stop_hook_active=True)



class OpenUserActions(unittest.TestCase):
    """DW-2: an open item of the stopping session (`sessions/<name>/asks.tsv`) with no table row holding its link,
    or with no link, gives one `systemMessage` warning, once per set of missing items; never a block, and never on a
    turn the prose-ask check blocks."""

    LINK = "https://ci.example/builds/12"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".context"
        self.scratch = Path(self.tmp.name) / "scratch"
        sess = self.root / "sessions"
        (sess / "kit-a").mkdir(parents=True)
        (sess / "kit-a.md").write_text("---\nsession: kit-a\nsession_id: sid-1\nstatus: active\n---\n", encoding="utf-8")
        self.asks = sess / "kit-a" / "asks.tsv"
        self.write(("kit-a:1", "accept build 12", self.LINK, "2026-12-01T10:00:00Z", "now", "check status", "", ""),
                   ("kit-a:2", "send the draft", "https://chat.example/d/7", "2026-12-02T10:00:00Z", "optional", "user",
                    "2026-12-03T10:00:00Z", "moot: answered in the thread"))
        self.env = {"CONTEXT_ROOT": str(self.root), "KIT_SCRATCH": str(self.scratch)}

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, *rows, header="id\taction\tlink\tsince\tstate\trecheck\tclosed\treason"):
        self.asks.write_text(header + "\n" + "".join("\t".join(r) + "\n" for r in rows), encoding="utf-8")

    def forget(self):
        """Drop the record of the last warning, so the next stop judges afresh."""
        (self.scratch / carousel_check.WARNED_FILE).unlink(missing_ok=True)

    def run_hook(self, text, **extra):
        return hook([user(), says(text)], env=self.env, **{"session_id": "sid-1", **extra})

    def table(self, *links):
        return "Done.\n\n| id | action | link | since | state |\n|---|---|---|---|---|\n" + "".join(
            f"| kit-a:{i} | step | {ln} | 2026-12-01 10:00 UTC (9d) | now |\n" for i, ln in enumerate(links, 1))

    def warning(self, text, **extra):
        code, out = self.run_hook(text, **extra)
        self.assertEqual(code, 0)
        msg = json.loads(out)
        self.assertEqual(sorted(msg), ["systemMessage"])  # no `decision`: a warning, never a block
        self.assertNotIn("\n", msg["systemMessage"])
        return msg["systemMessage"]

    def test_a_reply_whose_closing_table_holds_each_open_link_is_silent(self):
        self.assertEqual(self.run_hook(self.table(self.LINK)), (0, ""))  # the closed kit-a:2 needs no row
        self.assertEqual(self.run_hook(f"Done.\n\n| kit-a:1 | [build 12]({self.LINK}) |\n"), (0, ""))  # a markdown link

    def test_an_open_item_with_no_table_row_warns_and_never_blocks(self):
        for text in ("Done, the suite is green.", self.table("https://other.example/x"),
                     f"Done; accept it at {self.LINK} when you can."):  # a link in prose is not a table row
            with self.subTest(text=text):
                self.forget()
                msg = self.warning(text)
                self.assertIn("user actions: 1 open item(s) of kit-a", msg)
                self.assertIn("kit-a:1 accept build 12", msg)
                self.assertIn("`user_asks.py list --session kit-a`", msg)
                self.assertNotIn("kit-a:2", msg)

    def test_a_link_is_matched_as_a_whole_cell_or_token_never_as_a_substring(self):
        self.write(("kit-a:1", "merge word on #1", "https://git.example/pull/1", "2026-12-01T10:00:00Z", "now", "user", "", ""),
                   ("kit-a:2", "answer the carousel", "pane w2", "2026-12-01T10:00:00Z", "now", "user", "", ""))
        msg = self.warning(self.table("https://git.example/pull/12", "pane w20"))
        self.assertIn("2 open item(s)", msg)
        self.assertEqual(self.run_hook(self.table("https://git.example/pull/1", "pane w2")), (0, ""))

    def test_a_link_with_a_pipe_is_found_in_the_table_as_printed(self):
        import user_asks
        self.write(("kit-a:1", "run the command", "make a|b", "2026-12-01T10:00:00Z", "now", "user", "", ""))
        rows = user_asks.read("kit-a", str(self.root / "sessions"))
        printed = user_asks.render_table(rows)
        self.assertIn("| make a\\|b |", printed)
        self.assertEqual(self.run_hook("Done.\n\n" + printed), (0, ""))

    def test_the_same_missing_set_warns_once_and_a_new_item_warns_again(self):
        self.warning("Done.")
        self.assertEqual(self.run_hook("Done."), (0, ""))  # the same set: said already
        self.assertEqual(self.run_hook("Still done."), (0, ""))
        self.write(("kit-a:1", "accept build 12", self.LINK, "2026-12-01T10:00:00Z", "now", "check status", "", ""),
                   ("kit-a:3", "paste the starter", "pane w3", "2026-12-04T10:00:00Z", "now", "user", "", ""))
        self.assertIn("2 open item(s)", self.warning("Done."))  # a new missing item: said again
        self.assertEqual(self.run_hook(self.table(self.LINK, "pane w3")), (0, ""))  # all shown: silent, the record clears
        self.assertIn("2 open item(s)", self.warning("Done."))  # missing again after a clean stop: said again

    def test_an_unwritable_record_fails_open_toward_the_warning(self):
        self.scratch.mkdir()
        (self.scratch / carousel_check.WARNED_FILE).mkdir()  # a directory where the record goes: cannot read or write it
        self.warning("Done.")
        self.warning("Done.")

    def test_an_open_item_with_no_link_warns_even_with_a_table(self):
        self.write(("kit-a:1", "paste the starter", "-", "2026-12-01T10:00:00Z", "optional", "user", "", ""))
        self.assertIn("kit-a:1 paste the starter (no link)", self.warning(self.table("-")))

    def test_a_file_whose_line_one_is_not_the_header_fails_open(self):
        for header in ("﻿id\taction\tlink\tsince\tstate\trecheck\tclosed\treason",
                       "action\tid\tlink\tsince\tstate\trecheck\tclosed\treason"):
            with self.subTest(header=header[:8]):
                self.write(("kit-a:1", "accept build 12", self.LINK, "2026-12-01T10:00:00Z", "now", "user", "", ""),
                           header=header)
                self.assertEqual(self.run_hook("Done."), (0, ""))  # no phantom item from the header

    def test_two_live_rows_on_one_session_id_get_one_command_each(self):
        sess = self.root / "sessions"
        (sess / "kit-b").mkdir()
        (sess / "kit-b.md").write_text("---\nsession: kit-b\nsession_id: sid-1\nstatus: active\n---\n", encoding="utf-8")
        (sess / "kit-b" / "asks.tsv").write_text(
            "id\taction\tlink\tsince\tstate\trecheck\tclosed\treason\n"
            "kit-b:1\tsend the draft\thttps://chat.example/d/9\t2026-12-01T10:00:00Z\tnow\tuser\t\t\n", encoding="utf-8")
        msg = self.warning("Done.")
        self.assertIn("`user_asks.py list --session kit-a` / `user_asks.py list --session kit-b`", msg)
        self.assertNotIn("kit-a,kit-b", msg)

    def test_a_blocked_prose_ask_takes_the_turn_and_the_stop_after_it_gets_the_warning(self):
        code, out = self.run_hook("Done.\nTell me if you want the long version.")
        self.assertEqual(sorted(json.loads(out)), ["decision", "reason"])  # #805's block, unchanged
        self.warning("Done.\nTell me if you want the long version.", stop_hook_active=True)

    def test_no_session_id_no_row_or_no_file_gives_no_warning(self):
        self.assertEqual(hook([user(), says("Done.")], env=self.env), (0, ""))
        self.assertEqual(self.run_hook("Done.", session_id="sid-other"), (0, ""))
        self.asks.unlink()  # an old session with no asks.tsv has no item
        self.assertEqual(self.run_hook("Done."), (0, ""))

    def test_an_ended_row_is_not_the_stopping_session(self):
        (self.root / "sessions" / "kit-a.md").write_text("---\nsession: kit-a\nsession_id: sid-1\nstatus: ended\n---\n",
                                                         encoding="utf-8")
        self.assertEqual(self.run_hook("Done."), (0, ""))

    def test_missing_rows_reads_table_cells_only(self):
        items = [{"id": "a:1", "link": "https://x.example/1"}, {"id": "a:2", "link": "-"}, {"id": "a:3", "link": "pane w2"},
                 {"id": "a:4", "link": "https://x.example/4"}]
        text = "see https://x.example/1\n| a | pane w2 |\n| b | <https://x.example/4> |\n"
        self.assertEqual([i["id"] for i in carousel_check.missing_rows(items, text)], ["a:1", "a:2"])


class ClosingTableIsNoProseAsk(unittest.TestCase):
    """The closing table of user actions never trips #805's prose-ask block; a prose ask above it still does."""

    TABLE = ("| id | action | link | since | state |\n|---|---|---|---|---|\n"
             "| kit-a:1 | merge word awaits your go | https://git.example/pull/4 | 2026-12-01 10:00 UTC (9d) | now |\n"
             "| kit-a:2 | the deploy, waiting for you | https://ci.example/d/2 | 2026-12-01 10:00 UTC (9d) | now |\n"
             "| kit-a:3 | send it? | pane w3 | 2026-12-01 10:00 UTC (9d) | optional |\n")

    def test_a_table_with_ask_wording_is_no_prose_ask(self):
        self.assertEqual(carousel_check.kind("Merged the change.\n\n" + self.TABLE), "")
        self.assertEqual(hook([user(), says("Merged the change.\n\n" + self.TABLE)]), (0, ""))

    def test_a_prose_ask_above_the_table_still_blocks(self):
        self.assertEqual(carousel_check.kind("Merged.\nWhich tag should the release use?\n\n" + self.TABLE), "question")
        code, out = hook([user(), says("Merged.\nLet me know if you want it shipped.\n\n" + self.TABLE)])
        self.assertEqual(sorted(json.loads(out)), ["decision", "reason"])


class BlocksOnce(unittest.TestCase):
    """DW-2: after a flagged turn the model reads one line that names the breach, exactly once."""

    def test_a_flagged_turn_blocks_the_stop_after_the_block_does_not_a_later_flagged_turn_blocks_again(self):
        turn1 = [user(), says("Done.\nTell me if you want the long version.")]
        code, out = hook(turn1)
        self.assertEqual((code, json.loads(out)["decision"]), (0, "block"))
        # the harness keeps the turn going with the reason; the model answers again and stops with the flag set
        self.assertEqual(hook(turn1 + [says("Still prose: want me to go on?")], stop_hook_active=True), (0, ""))
        # a new user turn is a new stop: the flag is clear and a prose ask blocks again
        turn2 = turn1 + [says("Still prose: want me to go on?"), user("next"), says("Done.\nShall I merge it?")]
        code, out = hook(turn2)
        self.assertEqual((code, json.loads(out)["decision"]), (0, "block"))

    def test_a_turn_that_holds_the_block_reason_is_not_blocked_again_even_with_the_flag_false(self):
        turn1 = [user(), says("Done.\nTell me if you want the long version.")]
        _, out = hook(turn1)
        reason = json.loads(out)["reason"]
        for fed_back in ({"type": "user", "isMeta": True, "message": {"content": [{"type": "text", "text": "Stop hook feedback:\n" + reason}]}},
                         {"type": "attachment", "attachment": {"type": "hook_blocking_error", "blockingError": reason}}):
            with self.subTest(fed_back=fed_back["type"]):
                again = turn1 + [fed_back, says("Still prose: want me to go on?")]
                self.assertEqual(hook(again, stop_hook_active=False), (0, ""))
                # a later, new flagged turn blocks
                later = again + [user("next"), says("Done.\nShall I merge it?")]
                code, out = hook(later, stop_hook_active=False)
                self.assertEqual((code, json.loads(out)["decision"]), (0, "block"))

    def test_a_typed_prompt_or_a_file_attachment_that_quotes_the_reason_is_no_block_record(self):
        turn1 = [user(), says("Done.\nTell me if you want the long version.")]
        reason = json.loads(hook(turn1)[1])["reason"]
        ask = says("It flags prose asks.\nShall I change the wording?")
        probes = {
            "a prompt quoting the reason": [user(), says("Done."), user(f"why did it say '{reason}'?"), ask],
            "the same right after a blocked turn": turn1 + [
                {"type": "user", "isMeta": True, "message": {"content": [{"type": "text", "text": reason}]}},
                says("Moved."), user(f"why did it say '{reason}'?"), ask],
            "an edited file's attachment": [user(), {"type": "attachment", "attachment": {
                "type": "edited_text_file", "filename": "x.py", "snippet": carousel_check.BLOCK_MARK}}, ask],
        }
        for name, recs in probes.items():
            with self.subTest(name):
                code, out = hook(recs)
                self.assertEqual((code, json.loads(out)["decision"]), (0, "block"))

    def test_a_quoted_reason_in_a_reply_or_a_tool_result_is_no_block_record(self):
        mark = carousel_check.BLOCK_MARK
        recs = [user(), says(f"The hook says `{mark}`."),
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": mark}]}]}},
                says("Done.\nWant me to go on?")]
        code, out = hook(recs)
        self.assertEqual((code, json.loads(out)["decision"]), (0, "block"))

    def test_the_model_moving_the_ask_into_the_carousel_ends_the_turn_silently(self):
        recs = [user(), says("Done.\nTell me if you want more."), calls("AskUserQuestion"), tool_result(), says("Noted.")]
        self.assertEqual(hook(recs, stop_hook_active=True), (0, ""))
        self.assertEqual(hook(recs), (0, ""))


class FailsOpen(unittest.TestCase):
    """An input the check cannot judge never blocks: no stdout, exit 1 (never 2, which blocks a Stop), one stderr line."""

    def test_bad_input_blocks_nothing_and_says_why_in_one_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "t.jsonl"
            good.write_text(json.dumps(user()) + "\n" + json.dumps(says("Want me to go on?")) + "\n", encoding="utf-8")
            cases = ("", "not json", "{}", "[1]",
                     json.dumps({"transcript_path": "/nonexistent/x.jsonl", "stop_hook_active": False}),
                     json.dumps({"transcript_path": str(good)}),  # no stop_hook_active: an unknown harness
                     json.dumps({"transcript_path": str(good), "stop_hook_active": "false"}),
                     json.dumps({"stop_hook_active": False}))
            for raw in cases:
                r = subprocess.run([sys.executable, str(SCRIPT), "hook"], input=raw, capture_output=True, text=True)
                self.assertEqual((r.returncode, r.stdout), (1, ""), raw)
                self.assertEqual(len(r.stderr.splitlines()), 1, raw)
                self.assertTrue(r.stderr.startswith("carousel_check.py: "), raw)
                self.assertLessEqual(len(r.stderr.strip()), 200, raw)


class Patterns(unittest.TestCase):
    def test_kinds(self):
        cases = {
            "Done.\nSay the word and I will ship it.": "offer",
            "Done.\nIf you'd like, I can add a test.": "offer",
            "Done.\nThis needs your go before it can merge.": "offer",
            "Done.\n## Open decisions\n- the name": "waits-list",
            "Done.\nWaiting on you:\n- sign-off": "waits-list",
            "Done.\nIs that the right reading?": "question",
            "Done. Is that right?**": "question",
            "Done. Nothing else is open.": "",
            "": "",
        }
        for text, want in cases.items():
            self.assertEqual(carousel_check.kind(text), want, text)

    def test_an_offer_far_from_the_end_does_not_count(self):
        text = "Let me know if the build fails.\n" + "\n".join(f"line {i}" for i in range(5)) + "\nAll green."
        self.assertEqual(carousel_check.kind(text), "")

    def test_prose_after_the_decisions_block_is_flagged(self):
        block = "Done.\nDecisions\n1. a — (1) b\n2. c — (1) d"
        self.assertEqual(carousel_check.kind(block), "")
        self.assertEqual(carousel_check.kind(block + "\n   continued text"), "")
        self.assertEqual(carousel_check.kind(block + "\nLet me know which."), "offer")
        self.assertTrue(carousel_check.has_decisions_block(block))
        self.assertFalse(carousel_check.has_decisions_block(block + "\nLet me know which."))
        three = "Done.\nDecisions\n1. Merge A — (1) yes (2) no\n2. Ship B — (1) now (2) later\n3. Drop C — (1) yes (2) no\n"
        for last in ("The CI is green.", "I will wait here.", "Pick one."):
            self.assertEqual(carousel_check.kind(three + last), "offer", last)
        self.assertEqual(carousel_check.kind(three.rstrip()), "")

    def test_a_fenced_decisions_block(self):
        block = "Done.\n```\nDecisions\n1. a — (1) b\n2. c — (1) d\n```"
        self.assertEqual(carousel_check.kind(block), "")
        self.assertTrue(carousel_check.has_decisions_block(block))
        self.assertEqual(carousel_check.kind(block + "\nLet me know which."), "offer")

    def test_a_question_within_the_last_three_lines(self):
        self.assertEqual(carousel_check.kind("Done.\nIs that ok?\nBuild green."), "question")
        self.assertEqual(carousel_check.kind("Done.\nIs that ok?\nBuild green.\nTests green."), "question")
        self.assertEqual(carousel_check.kind("Is that ok?\nBuild green.\nTests green.\nLint green."), "")

    def test_more_offer_shapes(self):
        cases = {
            "Done.\nShall we go on with the next wave.": "offer",
            "Done.\nI can also open a ticket for X.": "offer",
            "Done.\nYour go:": "offer",
            "Done.\nI can also see that the check is green.": "",
            "Done.\nI can also do without the flag, so I dropped it.": "",
        }
        for text, want in cases.items():
            self.assertEqual(carousel_check.kind(text), want, text)

    def test_decisions_block_needs_a_numbered_item(self):
        self.assertTrue(carousel_check.has_decisions_block("x\nDecisions\n1. a — (1) b"))
        self.assertFalse(carousel_check.has_decisions_block("The Decisions we took are listed above."))


class Stats(unittest.TestCase):
    def test_turn_walker_counts_calls_asks_and_the_compaction_split(self):
        recs = [user(), calls("AskUserQuestion"), tool_result(), says("ok"),
                user(), says("Tell me if you want more."),
                COMPACT, {"type": "user", "isCompactSummary": True, "message": {"content": "summary"}},
                user(), says("Which one?"), user(), says("Done.")]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.jsonl"
            path.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
            row = carousel_stats.count(str(path))
        want = dict(turns=5 - 1, turns_pre=2, turns_post=2, calls=1, asks=2, Q=1, O=1, W=0,
                    calls_pre=1, asks_pre=1, calls_post=0, asks_post=1, compacted=1)
        self.assertEqual(row, want)

    def test_the_table_has_numbers_and_row_labels_only(self):
        t = carousel_stats.table([dict.fromkeys(carousel_stats.COLS, 1)] * 2)
        rows = [ln.split("|")[1].strip() for ln in t.splitlines()[2:]]
        self.assertEqual(rows, ["S1", "S2", "total"])


class Wiring(unittest.TestCase):
    def stop_commands(self, path):
        groups = json.loads(path.read_text(encoding="utf-8"))["hooks"]["Stop"]
        return [h["command"] for g in groups for h in g["hooks"]]

    def test_the_plugin_runs_the_check_through_the_failure_log(self):
        [cmd] = [c for c in self.stop_commands(KIT / "hooks" / "hooks.json") if "carousel_check.py" in c]
        self.assertTrue(cmd.startswith('sh "${CLAUDE_PLUGIN_ROOT}/hooks/log-fail.sh" python3 '), cmd)

    def test_both_install_paths_run_the_check_on_stop_and_never_fail(self):
        for name, root in (("hooks/hooks.json", "${CLAUDE_PLUGIN_ROOT}"), ("settings.json", "${CLAUDE_PROJECT_DIR:-.}/.claude")):
            cmds = [c for c in self.stop_commands(KIT / name) if "carousel_check.py" in c]
            self.assertEqual(len(cmds), 1, name)
            self.assertIn(f"{root}/context-db/bin/carousel_check.py\" hook", cmds[0])
            self.assertTrue(cmds[0].rstrip().endswith("|| true"), name)

    def test_the_hook_blocks_by_json_never_by_exit_code_2(self):
        src = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('"decision": "block"', src)
        self.assertNotIn("exit(2)", src)


if __name__ == "__main__":
    unittest.main()
