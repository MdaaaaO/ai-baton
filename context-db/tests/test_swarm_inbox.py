"""swarm-inbox's script: the local channels read without a write, the item grammar, bots and own digests dropped, the chat
tier's one-line stop, the draft file. A brand-new script, so there is no main copy to run these against.
Stdlib unittest. Run: make -C .claude/context-db test T=test_swarm_inbox."""
from __future__ import annotations
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent / "bin"))
from tests import hermetic_env  # noqa: E402

INBOX = HERE.parents[1] / "skills" / "swarm-inbox" / "scripts" / "inbox.py"
DRAFTS = HERE.parents[0] / "bin" / "drafts.py"
KEY = "epic-1"


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.env = hermetic_env(Path(self._tmp.name).resolve())
        self.root = Path(self.env["CONTEXT_ROOT"])
        self.root.mkdir()
        self.dir = self.root / "state" / "swarm" / KEY

    def config(self, **top) -> None:
        d = self.root / "reference" / "env"
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.json").write_text(json.dumps({"environment": "ci", **top}), encoding="utf-8")

    def run_cli(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(INBOX), *args], capture_output=True, text=True, env=self.env,
                              input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL)

    def out(self, *args: str, stdin: str | None = None) -> str:
        p = self.run_cli(*args, stdin=stdin)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    def box(self, lane: str, which: str, *recs: dict, read: int | None = None) -> None:
        d = self.dir / lane
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{which}.ndjson").write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
        if read is not None:
            (d / f"{which}.read").write_text(f"{read}\n", encoding="utf-8")

    @staticmethod
    def rec(word: str, scope: str, at: str, rid: str, sender: str = "lane-7") -> dict:
        line = f"{word} {scope} v=1 id={rid} from={sender}"
        return {"word": word, "scope": scope, "line": line, "v": 1, "id": rid, "from": sender, "at": at}


class Local(Case):
    def test_nothing_is_no_op(self):
        self.assertEqual(self.out("local", KEY).strip(), "NO-OP")

    def test_reads_the_orchestrator_inbox_and_worker_outboxes_past_the_mark(self):
        """DW-6: orchestrator/in.ndjson is swept, and a line before the read mark is not shown again."""
        self.box("orchestrator", "in", self.rec("DONE", "5", "2026-11-01T10:00:00Z", "aaa1"),
                 self.rec("NEEDS", "5", "2026-11-01T11:00:00Z", "aaa2"), read=1)
        self.box("lane-7", "out", self.rec("CLAIMED", "7", "2026-11-01T09:00:00Z", "bbb1"))
        got = [x for x in self.out("local", KEY).splitlines() if x.startswith("ITEM")]
        self.assertEqual(len(got), 2, got)
        self.assertIn("src=orchestrator-in ref=aaa2", got[1])
        self.assertTrue(got[0].startswith("ITEM line 7 src=out:lane-7 ref=bbb1 at=2026-11-01T09:00:00Z"), got[0])

    def test_never_moves_the_read_mark(self):
        self.box("lane-7", "out", self.rec("CLAIMED", "7", "2026-11-01T09:00:00Z", "bbb1"))
        self.out("local", KEY)
        self.assertFalse((self.dir / "lane-7" / "out.read").exists())
        self.assertEqual(self.out("local", KEY).count("ITEM"), 1)

    def test_a_stop_sorts_first(self):
        self.box("lane-7", "out", self.rec("CLAIMED", "7", "2026-11-01T08:00:00Z", "bbb1"))
        self.box("orchestrator", "in", self.rec("STOP", "epic-1", "2026-11-01T12:00:00Z", "ccc1", "owner"))
        self.assertIn("STOP", self.out("local", KEY).splitlines()[0])

    def test_a_due_watch_is_an_item_and_a_future_or_closed_one_is_not(self):
        led = {"schema": 1, "key": KEY, "watches": [
            {"id": "w1", "due": "2026-11-01T10:00:00Z", "owner": "orchestrator", "what": "recheck the cap", "closed": False},
            {"id": "w2", "due": "2026-11-09T10:00:00Z", "owner": "orchestrator", "what": "later", "closed": False},
            {"id": "w3", "due": "2026-11-01T10:00:00Z", "owner": "orchestrator", "what": "done", "closed": True}]}
        (self.root / "state" / "swarm").mkdir(parents=True)
        (self.root / "state" / "swarm" / f"{KEY}.json").write_text(json.dumps(led), encoding="utf-8")
        got = self.out("local", KEY, "--now", "2026-11-02T00:00:00Z")
        self.assertIn("ITEM watch orchestrator src=ledger ref=w1", got)
        self.assertNotIn("w2", got)
        self.assertNotIn("w3", got)

    def test_a_long_quoted_line_is_kept_byte_for_byte_and_applies(self):
        """The sweep's `line` item is the swarm line as written, so `swarm.py apply` takes it (it once came back cut at 120
        characters with its quotes turned to apostrophes: `No closing quotation`, exit 2)."""
        swarm_py = INBOX.parents[3] / "context-db" / "bin" / "swarm.py"
        line = ('BLOCKED 1 input orchestrator note="need the owner to say which retry policy applies here, the ticket names two '
                'and the brief does not choose between them" v=1 id=7d14a8 from=lane-1')
        self.assertGreater(len(line), 120)
        self.box("lane-1", "out", {"word": "BLOCKED", "scope": "1", "line": line, "v": 1, "id": "7d14a8", "from": "lane-1",
                                   "at": "2026-11-01T10:00:00Z"})
        got = self.out("local", KEY).splitlines()[0]
        self.assertTrue(got.endswith(f' "{line}"'), got)
        taken = got[got.index(' "') + 2:-1]
        self.assertEqual(taken, line)
        sub = lambda *a: subprocess.run([sys.executable, str(swarm_py), *a], capture_output=True, text=True, env=self.env,  # noqa: E731
                                        stdin=subprocess.DEVNULL)
        sub("init", KEY, "--repo", "o/r", "--title", "t")
        sub("add", KEY, "1", "--title", "one")
        p = sub("apply", KEY, taken)
        self.assertNotIn("not a grammar line", p.stderr, p.stderr)
        self.assertNotIn("No closing quotation", p.stderr, p.stderr)

    def test_the_sweep_names_what_it_read_to_and_mark_moves_only_that_far(self):
        """A line that lands while the fork reads the tracker stays unread: the mark goes to the count `local` printed."""
        self.box("orchestrator", "in", self.rec("DONE", "5", "2026-11-01T10:00:00Z", "aaa1"),
                 self.rec("NEEDS", "5", "2026-11-01T11:00:00Z", "aaa2"))
        self.box("lane-7", "out", self.rec("CLAIMED", "7", "2026-11-01T09:00:00Z", "bbb1"))
        out = self.out("local", KEY).splitlines()
        self.assertEqual(out[-1], "READ-TO lane-7/out=1 orchestrator/in=2")
        self.box("orchestrator", "in", self.rec("DONE", "5", "2026-11-01T10:00:00Z", "aaa1"),
                 self.rec("NEEDS", "5", "2026-11-01T11:00:00Z", "aaa2"), self.rec("DONE", "6", "2026-11-01T12:00:00Z", "aaa3"))
        self.assertIn("marked", self.out("mark", KEY, "lane-7/out=1", "orchestrator/in=2"))
        again = self.out("local", KEY)
        self.assertIn("ref=aaa3", again)
        self.assertNotIn("ref=aaa2", again)
        self.assertIn("no change", self.out("mark", KEY, "orchestrator/in=1"))
        self.assertEqual((self.dir / "orchestrator" / "in.read").read_text().strip(), "2")
        self.assertEqual(self.run_cli("mark", KEY, "nonsense").returncode, 2)

    def test_a_corrupt_or_negative_read_mark_is_refused_not_read_as_zero(self):
        """`drain` refuses ("fix or delete it"); `local` and `mark` do too, else every old line comes back as new."""
        self.box("orchestrator", "in", self.rec("STOP", "5", "2026-11-01T10:00:00Z", "aaa1"))
        mark = self.dir / "orchestrator" / "in.read"
        for bad in ("abc\n", "-1\n"):
            mark.write_text(bad, encoding="utf-8")
            for args in (("local", KEY), ("mark", KEY, "orchestrator/in=1")):
                p = self.run_cli(*args)
                self.assertEqual(p.returncode, 2, (args, bad, p.stdout, p.stderr))
                self.assertIn("fix or delete it", p.stderr)
                self.assertNotIn("ITEM", p.stdout)
        mark.unlink()
        self.assertIn("ref=aaa1", self.out("local", KEY))


    def test_acks_give_no_item_and_a_repeated_id_gives_one_but_the_mark_counts_all(self):
        """DW-1: two ACK records and a READY present twice give one item; READ-TO counts every record read."""
        ready = self.rec("READY", "7", "2026-11-01T09:00:00Z", "bbb1")
        self.box("lane-7", "out", self.rec("CLAIMED", "7", "2026-11-01T08:00:00Z", "bbb0"), ready,
                 dict(ready, resent=True, at="2026-11-01T09:30:00Z"))
        self.box("orchestrator", "in", self.rec("ACK", "5", "2026-11-01T10:00:00Z", "ccc1"),
                 self.rec("ACK", "5", "2026-11-01T10:01:00Z", "ccc2"))
        out = self.out("local", KEY).splitlines()
        items = [x for x in out if x.startswith("ITEM")]
        self.assertEqual(len([x for x in items if "ref=bbb1" in x]), 1, items)
        self.assertFalse([x for x in items if "ACK" in x or "ref=ccc" in x], items)
        self.assertEqual(out[-1], "READ-TO lane-7/out=3 orchestrator/in=2")

    def test_a_legacy_box_with_two_lines_on_one_id_yields_both_the_second_marked(self):
        """A box written before `send` refused it: CLAIMED and READY on one id. Neither is lost."""
        c = self.rec("CLAIMED", "7", "2026-11-01T08:00:00Z", "bbb1")
        r = self.rec("READY", "7", "2026-11-01T09:00:00Z", "bbb1")
        self.box("lane-7", "out", c, r, dict(r, resent=True))
        out = self.out("local", KEY).splitlines()
        items = [x for x in out if x.startswith("ITEM")]
        self.assertEqual(len(items), 2, items)
        self.assertIn("ref=bbb1 ", items[0])
        self.assertIn("ref=bbb1!conflict", items[1])
        self.assertIn("READY 7", items[1])
        self.assertEqual(out[-1], "READ-TO lane-7/out=3")

    A = 'READY 811 a1b2c3d v=1 id=bbb222 from=lane-7 note="x y"'
    B = "READY  811 a1b2c3d from=lane-7 v=1 id=bbb222 note='x y'"

    def send_cli(self, line: str) -> None:
        bin_ = HERE.parent / "bin" / "swarm_msg.py"
        p = subprocess.run([sys.executable, str(bin_), "send", "--key", KEY, "lane-7", line], capture_output=True,
                           text=True, env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_a_respelled_copy_after_the_mark_is_no_item_and_no_conflict(self):
        self.send_cli(self.A)
        self.assertIn("ref=bbb222 ", self.out("local", KEY))
        self.out("mark", KEY, "lane-7/out=1")
        self.send_cli(self.B)
        out = self.out("local", KEY)
        self.assertNotIn("bbb222", out)
        self.assertNotIn("conflict", out)

    def test_a_respelled_copy_unread_in_one_sweep_is_one_item_both_orders(self):
        for first, second in ((self.A, self.B), (self.B, self.A)):
            (self.dir / "lane-7" / "out.ndjson").unlink(missing_ok=True)
            self.send_cli(first)
            self.send_cli(second)
            items = [x for x in self.out("local", KEY).splitlines() if x.startswith("ITEM")]
            self.assertEqual(len(items), 1, items)
            self.assertNotIn("conflict", items[0])

    def test_a_legacy_box_with_two_spellings_gives_one_item(self):
        recs = [{"word": "READY", "ticket": "811", "line": ln, "id": "bbb222", "from": "lane-7", "at": "2026-11-01T09:00:00Z"}
                for ln in (self.A, self.B)]
        self.box("lane-7", "out", *recs)
        items = [x for x in self.out("local", KEY).splitlines() if x.startswith("ITEM")]
        self.assertEqual(len(items), 1, items)

    def test_only_acks_unread_is_no_op_but_the_mark_still_moves(self):
        self.box("orchestrator", "in", self.rec("ACK", "5", "2026-11-01T10:00:00Z", "ccc1"))
        out = self.out("local", KEY).splitlines()
        self.assertEqual(out, ["NO-OP", "READ-TO orchestrator/in=1"])

    def test_a_line_over_300_characters_already_in_a_box_is_still_read(self):
        long = "BLOCKED 7 input orchestrator v=1 id=ddd1 from=lane-7 note=" + "x" * 400
        self.box("lane-7", "out", {"word": "BLOCKED", "ticket": "7", "line": long, "id": "ddd1", "from": "lane-7",
                                   "at": "2026-11-01T09:00:00Z"})
        self.assertIn("x" * 400, self.out("local", KEY))


class Since(Case):
    def test_none_then_moves_forward_only(self):
        self.assertEqual(self.out("since", KEY).strip(), "none")
        self.assertIn("swept through 2026-11-02T10:00:00Z", self.out("seen", KEY, "--at", "2026-11-02T10:00:00Z"))
        self.assertEqual(self.out("since", KEY).strip(), "2026-11-02T10:00:00Z")
        self.assertIn("no change", self.out("seen", KEY, "--at", "2026-11-01T10:00:00Z"))
        self.assertEqual(self.out("since", KEY).strip(), "2026-11-02T10:00:00Z")

    def test_a_comment_at_the_watermark_is_not_dropped_and_not_taken_twice(self):
        """Same-instant comments: the ids taken stay with the time, so a late one at that time is read, a taken one is not."""
        self.out("seen", KEY, "--at", "2026-11-02T10:00:00Z", "--refs", "c1,c2")
        self.assertEqual(self.out("since", KEY, "--refs").split(), ["c1", "c2"])
        self.assertIn("swept through", self.out("seen", KEY, "--at", "2026-11-02T10:00:00Z", "--refs", "c3"))
        self.assertEqual(self.out("since", KEY, "--refs").split(), ["c1", "c2", "c3"])
        self.assertIn("no change", self.out("seen", KEY, "--at", "2026-11-02T10:00:00Z", "--refs", "c3"))
        self.out("seen", KEY, "--at", "2026-11-02T11:00:00Z", "--refs", "c4")
        self.assertEqual(self.out("since", KEY, "--refs").split(), ["c4"])

    def test_a_bad_time_is_a_usage_error(self):
        self.assertEqual(self.run_cli("seen", KEY, "--at", "yesterday").returncode, 2)


class Normalize(Case):
    def raw(self, *items: dict) -> str:
        return json.dumps(list(items))

    def test_a_human_scope_comment_is_a_delta_and_a_bot_comment_is_dropped(self):
        """DW-2."""
        got = self.out("normalize", stdin=self.raw(
            {"kind": "delta", "scope": "674", "src": "comment", "ref": "c1", "at": "2026-11-01T10:00:00Z",
             "gist": "Please also cover the retry path.", "author": "owner", "author_type": "User"},
            {"kind": "delta", "scope": "674", "src": "comment", "ref": "c2", "at": "2026-11-01T10:05:00Z",
             "gist": "Please also cover everything.", "author": "ci-helper[bot]", "author_type": "Bot"}))
        self.assertEqual(got.count("ITEM"), 1, got)
        self.assertIn("ITEM delta 674 src=comment ref=c1", got)
        self.assertNotIn("c2", got)

    def test_all_bots_is_no_op(self):
        got = self.out("normalize", stdin=self.raw(
            {"kind": "comment", "scope": "1", "gist": "x", "author": "someone", "author_type": "Bot"}))
        self.assertEqual(got.strip(), "NO-OP")

    def test_the_configured_review_bot_and_github_bots_are_dropped(self):
        self.config(github={"review_bot": "reviewer-app", "bots": ["lint-app"]})
        got = self.out("normalize", stdin=self.raw(
            {"kind": "comment", "scope": "1", "ref": "a", "gist": "x", "author": "Reviewer-App"},
            {"kind": "comment", "scope": "1", "ref": "b", "gist": "y", "author": "lint-app"},
            {"kind": "comment", "scope": "1", "ref": "c", "gist": "z", "author": "person"}))
        self.assertEqual(got.count("ITEM"), 1)
        self.assertIn("ref=c", got)

    def test_the_swarms_own_digest_comment_is_dropped(self):
        got = self.out("normalize", stdin=self.raw(
            {"kind": "comment", "scope": "1", "gist": "<!-- swarm-digest --> 🟢 digest", "author": "owner"},
            {"kind": "comment", "scope": "1", "gist": "🟢 2026-11-05 — Swarm digest e: 0 shipped <!-- swarm-digest -->", "author": "owner"}))
        self.assertEqual(got.strip(), "NO-OP")

    def test_a_question_is_a_decision_item_and_a_long_gist_is_one_short_line(self):
        long = "why " * 100 + "\nsecond line"
        got = self.out("normalize", stdin=self.raw(
            {"kind": "decision", "scope": "674", "ref": "q", "at": "t", "gist": long, "author": "owner"}))
        self.assertEqual(len(got.strip().splitlines()), 1)
        self.assertTrue(got.startswith("ITEM decision 674"))
        self.assertLessEqual(len(got.split('"', 1)[1].rsplit('"', 1)[0]), 120)

    def test_an_unknown_kind_is_dropped_with_a_note(self):
        p = self.run_cli("normalize", stdin=self.raw({"kind": "gossip", "gist": "x"}))
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout.strip(), "NO-OP")
        self.assertIn("dropped", p.stderr)

    def test_not_json_is_a_usage_error(self):
        self.assertEqual(self.run_cli("normalize", stdin="{").returncode, 2)

    def test_stop_lines_come_first(self):
        got = self.out("normalize", stdin=self.raw(
            {"kind": "comment", "scope": "1", "at": "2026-11-01T01:00:00Z", "gist": "hello", "author": "p"},
            {"kind": "line", "scope": "1", "at": "2026-11-01T09:00:00Z", "gist": "STOP epic-1 v=1 id=zzz1 from=owner"}))
        self.assertIn("STOP", got.splitlines()[0])


class Chat(Case):
    def test_slack_false_stops_with_one_line(self):
        """DW-3."""
        self.config(systems={"slack": False})
        got = self.out("chat", KEY).strip().splitlines()
        self.assertEqual(got, ["swarm-inbox: chat tier not applicable here — slack is false"])

    def test_no_store_at_all_is_the_same_one_line(self):
        self.assertEqual(len(self.out("chat", KEY).strip().splitlines()), 1)

    def test_slack_true_lists_the_open_drafts_until_they_close(self):
        """DW-5: the drafts the readback has to classify."""
        self.config(systems={"slack": True})
        self.assertEqual(self.out("chat", KEY).strip(), "NO-DRAFTS")
        self.out("draft-add", "--key", KEY, "--channel", "C1", "--thread", "1.2", "--draft-id", "D1", "--gist", "digest 4h")
        self.out("draft-add", "--key", KEY, "--channel", "C1", "--thread", "1.3", "--draft-id", "D2", "--gist", "decision ask")
        got = self.out("chat", KEY)
        self.assertEqual(got.count("DRAFT-OPEN"), 2)
        self.assertIn("draft=D1 channel=C1 thread=1.2", got)
        self.assertIn("closed: sent-edited", self.out("draft-close", "--key", KEY, "D1", "--outcome", "sent-edited"))
        self.assertEqual(self.out("chat", KEY).count("DRAFT-OPEN"), 1)
        self.assertIn("no change", self.out("draft-close", "--key", KEY, "D1", "--outcome", "sent"))

    def test_draft_outcomes_are_items(self):
        got = self.out("normalize", stdin=json.dumps([
            {"kind": "draft-sent", "scope": "674", "src": "chat", "ref": "D1", "gist": "digest sent"},
            {"kind": "draft-edited", "scope": "674", "src": "chat", "ref": "D2", "gist": "sent with edits"},
            {"kind": "draft-pending", "scope": "674", "src": "chat", "ref": "D3", "gist": "still pending"}]))
        for k in ("draft-sent", "draft-edited", "draft-pending"):
            self.assertIn(f"ITEM {k} 674", got)

    def test_a_deleted_draft_has_a_gone_outcome_and_stops_coming_back(self):
        self.config(systems={"slack": True})
        self.out("draft-add", "--key", KEY, "--channel", "C1", "--thread", "1.1", "--draft-id", "D9", "--gist", "x")
        self.assertIn("closed: gone", self.out("draft-close", "--key", KEY, "D9", "--outcome", "gone"))
        self.assertEqual(self.out("chat", KEY).strip(), "NO-DRAFTS")
        got = self.out("normalize", stdin=json.dumps([{"kind": "draft-gone", "scope": "674", "src": "user", "ref": "D9", "gist": "deleted"}]))
        self.assertIn("ITEM draft-gone 674", got)

    def test_chat_reads_an_old_per_key_draft_file(self):
        """An open draft a running swarm recorded in the old file still shows in `chat <key>`."""
        self.config(systems={"slack": True})
        self.dir.mkdir(parents=True)
        (self.dir / "drafts.ndjson").write_text(
            '{"event": "open", "draft_id": "OLD1", "channel": "C1", "thread_ts": "1.2", "gist": "digest", "at": "2026-11-01T00:00:00Z"}\n',
            encoding="utf-8")
        old = self.dir / "drafts.ndjson"
        before = old.read_bytes()
        got = self.out("chat", KEY)
        self.assertIn("draft=OLD1 channel=C1 thread=1.2 at=2026-11-01T00:00:00Z", got)
        self.assertEqual(old.read_bytes(), before, "chat is read-only: the old file is not renamed")
        self.assertFalse((self.root / "state" / "drafts.ndjson").exists(), "chat writes no ledger")

    def test_a_pending_draft_with_unverified_in_the_gist_is_kept(self):
        got = self.out("normalize", stdin=json.dumps([
            {"kind": "draft-pending", "scope": "674", "src": "chat", "ref": "D3", "gist": "unverified: no matching message"}]))
        self.assertIn('ITEM draft-pending 674 src=chat ref=D3', got)
        self.assertIn("unverified", got)

    def test_draft_gone_needs_the_users_word(self):
        """DW-3: a chat read cannot show an unsent draft gone, so `normalize` refuses it without src=user."""
        p = self.run_cli("normalize", stdin=json.dumps([{"kind": "draft-gone", "scope": "674", "src": "chat", "ref": "D9", "gist": "gone"}]))
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout.strip(), "NO-OP")
        self.assertIn("src=user", p.stderr)

    def test_draft_add_writes_through_drafts_py_and_chat_lists_only_its_key(self):
        """DW-3: one ledger for every key; `chat <key>` shows that key's drafts, a draft with no thread is accepted."""
        self.config(systems={"slack": True})
        self.out("draft-add", "--key", KEY, "--channel", "C1", "--thread", "1.2", "--draft-id", "D1", "--gist", "mine",
                 "--to", "ann", "--about", "PR-5")
        self.out("draft-add", "--key", "epic-2", "--channel", "C2", "--draft-id", "D2", "--gist", "theirs")
        ledger = self.root / "state" / "drafts.ndjson"
        self.assertEqual(len(ledger.read_text(encoding="utf-8").splitlines()), 2)
        self.assertFalse((self.dir / "drafts.ndjson").exists())
        got = self.out("chat", KEY)
        self.assertIn("draft=D1", got)
        self.assertNotIn("D2", got)
        asked = subprocess.run([sys.executable, str(DRAFTS), "asked", "--to", "ann", "--about", "PR-5"], capture_output=True,
                               text=True, env=self.env).stdout
        self.assertIn("draft=D1", asked)
        self.assertIn("no change", self.out("draft-close", "--key", KEY, "D2", "--outcome", "gone"))


if __name__ == "__main__":
    unittest.main()
