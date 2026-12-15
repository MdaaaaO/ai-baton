"""user_asks.py — the actions that wait for the user, one row per item in `sessions/<name>/asks.tsv`.

Every case runs the script as a subprocess against a throw-away store (`CONTEXT_ROOT` on a temp dir) with invented
placeholder values: add, close and list for one session, `list --all` over two live sessions and an ended one, the
`recheck` column and `close --reason`, and the values the script refuses. Stdlib unittest.
Run: make -C $BATON/context-db test T=test_user_asks."""
from __future__ import annotations
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "bin"
SCRIPT = BIN / "user_asks.py"
sys.path.insert(0, str(BIN))
import user_asks  # noqa: E402 — same dir: the pure helpers

HEADER = "id\taction\tlink\tsince\tstate\trecheck\tclosed\treason"


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".context"
        (self.root / "sessions").mkdir(parents=True)
        self.session("kit-a")  # `add` and `close` need a registry row

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        env = {**os.environ, "CONTEXT_ROOT": str(self.root)}
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True)

    def session(self, name, status="active"):
        (self.root / "sessions" / f"{name}.md").write_text(f"---\nsession: {name}\nstatus: {status}\n---\n", encoding="utf-8")

    def plant(self, name, *rows):
        f = self.root / "sessions" / name / "asks.tsv"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(HEADER + "\n" + "".join("\t".join(r) + "\n" for r in rows), encoding="utf-8")

    def rows(self, name):
        return user_asks.read(name, str(self.root / "sessions"))


class OneSession(Store):
    """DW-1: add, close and list one session's items (action, direct link, since, state)."""

    def test_add_close_and_list(self):
        r = self.run_cli("add", "--session", "kit-a", "--action", "accept build 12", "--link", "https://ci.example/b/12")
        self.assertEqual((r.returncode, r.stdout), (0, "added kit-a:1\n"), r.stderr)
        r = self.run_cli("add", "--session", "kit-a", "--action", "send the draft", "--link", "https://chat.example/d/7",
                         "--state", "optional")
        self.assertEqual(r.stdout, "added kit-a:2\n", r.stderr)
        text = (self.root / "sessions" / "kit-a" / "asks.tsv").read_text(encoding="utf-8")
        self.assertEqual(text.splitlines()[0], HEADER)
        row = self.rows("kit-a")[0]
        self.assertEqual((row["action"], row["link"], row["state"], row["closed"]),
                         ("accept build 12", "https://ci.example/b/12", "now", ""))
        self.assertIsNotNone(datetime.strptime(row["since"], user_asks.STAMP_FMT))  # since: a UTC stamp
        out = self.run_cli("list", "--session", "kit-a").stdout.splitlines()
        self.assertEqual(out[0], "| id | action | link | since | state |")  # the id first: what `close` takes
        self.assertTrue(out[2].startswith("| kit-a:1 | accept build 12 | https://ci.example/b/12 | "), out)
        self.assertTrue(out[2].endswith(" | now |"), out)
        self.assertEqual(len(out), 4)
        r = self.run_cli("close", "--session", "kit-a", "kit-a:1")
        self.assertEqual((r.returncode, r.stdout), (0, "closed kit-a:1 (done)\n"), r.stderr)
        out = self.run_cli("list", "--session", "kit-a").stdout
        self.assertNotIn("accept build 12", out)
        self.assertIn("send the draft", out)
        self.assertEqual(len(self.rows("kit-a")), 2)  # a closed row stays in the file
        self.assertIn("accept build 12", self.run_cli("list", "--session", "kit-a", "--closed").stdout)

    def test_now_first_then_oldest_first_and_tsv(self):
        self.plant("kit-a",
                   ("kit-a:1", "read the thread", "https://chat.example/t/1", "2026-12-01T10:00:00Z", "optional", "user", "", ""),
                   ("kit-a:2", "approve the deploy", "https://ci.example/d/2", "2026-12-03T10:00:00Z", "now", "user", "", ""),
                   ("kit-a:3", "merge word on #4", "https://git.example/pr/4", "2026-12-02T10:00:00Z", "now", "user", "", ""))
        out = self.run_cli("list", "--session", "kit-a", "--format", "tsv").stdout.splitlines()
        self.assertEqual(out[0], HEADER)
        self.assertEqual([ln.split("\t")[0] for ln in out[1:]], ["kit-a:3", "kit-a:2", "kit-a:1"])

    def test_no_file_is_no_item(self):
        r = self.run_cli("list", "--session", "kit-old")
        self.assertEqual((r.returncode, r.stdout), (0, "no open user action\n"))

    def test_refused_values(self):
        for args in (("add", "--session", "kit-a", "--action", "accept"),  # a `now` item needs a link
                     ("add", "--session", "kit-a", "--action", "a\tb", "--link", "x"),
                     ("add", "--session", "kit-a", "--action", " ", "--link", "x"),
                     ("add", "--session", "../x", "--action", "a", "--link", "x"),
                     ("add", "--session", "kit-a", "--action", "a", "--link", "x", "--state", "later"),
                     ("list", "--all", "--closed")):
            with self.subTest(args=args):
                r = self.run_cli(*args)
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertTrue(r.stderr.strip().splitlines()[-1].startswith("user_asks.py"), r.stderr)  # the reason, last
                self.assertNotIn("Traceback", r.stderr)
        self.assertFalse((self.root / "sessions" / "kit-a" / "asks.tsv").exists())
        r = self.run_cli("add", "--session", "kit-a", "--action", "paste the starter", "--state", "optional")
        self.assertEqual(r.returncode, 0, r.stderr)  # an item that is not `now` may wait without a link
        self.assertEqual(self.rows("kit-a")[0]["link"], "-")


class Integrity(Store):
    """A value can never cut its row, an item is stored only under a registered session, and line 1 is the header."""

    SEPARATORS = ("\n", "\r", "\t", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029", "\x07")

    def test_every_line_separator_and_control_character_is_refused(self):
        d = str(self.root / "sessions")
        for sep in self.SEPARATORS:
            for field in ("action", "link"):
                with self.subTest(sep=hex(ord(sep)), field=field):
                    kw = {"action": "accept build 12", "link": "https://ci.example/b/12"}
                    kw[field] = kw[field][:6] + sep + kw[field][6:]
                    with self.assertRaises(user_asks.Fail):
                        user_asks.add("kit-a", sess_dir=d, **kw)
        self.assertFalse((self.root / "sessions" / "kit-a" / "asks.tsv").exists())
        r = self.run_cli("add", "--session", "kit-a", "--action", "accept\u2028build", "--link", "https://ci.example/b/12")
        self.assertEqual(r.returncode, 2)
        self.assertIn("U+2028", r.stderr)

    def test_a_file_that_already_holds_a_separator_reads_as_written(self):
        # written before the refusal (or by hand): rows are cut at \n only, so neither row splits or loses a column
        action = "accept\u2028build\x1c12\x85now"
        self.plant("kit-a", ("kit-a:1", action, "https://ci.example/b/12", "2026-12-01T10:00:00Z", "now", "user", "", ""),
                   ("kit-a:2", "send\x0bthe draft", "https://chat.example/d/7", "2026-12-02T10:00:00Z", "optional", "user",
                    "2026-12-03T10:00:00Z", "done"))
        rows = self.rows("kit-a")
        self.assertEqual([(r["id"], r["action"], r["state"], r["closed"]) for r in rows],
                         [("kit-a:1", action, "now", ""), ("kit-a:2", "send\x0bthe draft", "optional", "2026-12-03T10:00:00Z")])
        r = self.run_cli("close", "--session", "kit-a", "kit-a:1", "--reason", "done")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([(x["id"], x["action"], bool(x["closed"])) for x in self.rows("kit-a")],
                         [("kit-a:1", action, True), ("kit-a:2", "send\x0bthe draft", True)])  # the rewrite keeps both

    def test_a_session_with_no_registry_row_is_refused(self):
        r = self.run_cli("add", "--session", "kit-typo", "--action", "accept build 12", "--link", "https://ci.example/b/12")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no registry row sessions/kit-typo.md", r.stderr)
        self.assertFalse((self.root / "sessions" / "kit-typo").exists())
        r = self.run_cli("close", "--session", "kit-typo", "kit-typo:1")
        self.assertEqual(r.returncode, 2)
        self.assertFalse((self.root / "sessions" / "kit-typo").exists())

    def test_a_file_whose_line_one_is_not_the_header_is_refused(self):
        f = self.root / "sessions" / "kit-a" / "asks.tsv"
        f.parent.mkdir(parents=True)
        row = "kit-a:1\taccept build 12\thttps://ci.example/b/12\t2026-12-01T10:00:00Z\tnow\tuser\t\t\n"
        for head in ("\ufeff" + HEADER, "action\tid\tlink\tsince\tstate\trecheck\tclosed\treason", "id\taction"):
            with self.subTest(head=head[:10]):
                f.write_text(head + "\n" + row, encoding="utf-8")
                for args in (("list", "--session", "kit-a"),
                             ("add", "--session", "kit-a", "--action", "x", "--link", "y")):
                    r = self.run_cli(*args)
                    self.assertEqual(r.returncode, 2, r.stdout)
                    self.assertIn("line 1 is not the header", r.stderr)
                self.assertEqual(f.read_text(encoding="utf-8"), head + "\n" + row)  # never rewritten
        self.session("kit-a")
        r = self.run_cli("list", "--all")
        self.assertEqual((r.returncode, r.stdout), (2, "no open user action\n"))
        self.assertIn("kit-a/asks.tsv · BadFile", r.stderr)


class Recheck(Store):
    """DW-5: an item says how a session reads its state again; a moot item closes with a reason."""

    def test_recheck_column_and_close_reason(self):
        self.run_cli("add", "--session", "kit-a", "--action", "accept build 12", "--link", "https://ci.example/b/12",
                     "--recheck", "the build's check status")
        self.run_cli("add", "--session", "kit-a", "--action", "send the draft", "--link", "https://chat.example/d/7")
        rows = self.rows("kit-a")
        self.assertEqual([r["recheck"] for r in rows], ["the build's check status", "user"])  # `user`: only the user knows
        r = self.run_cli("close", "--session", "kit-a", "kit-a:2", "--reason", "moot: answered in the thread")
        self.assertEqual(r.stdout, "closed kit-a:2 (moot: answered in the thread)\n", r.stderr)
        row = self.rows("kit-a")[1]
        self.assertEqual(row["reason"], "moot: answered in the thread")
        self.assertIsNotNone(datetime.strptime(row["closed"], user_asks.STAMP_FMT))
        r = self.run_cli("close", "--session", "kit-a", "kit-a:2", "--reason", "again")
        self.assertEqual(r.returncode, 0)
        self.assertIn("was closed already", r.stdout)
        self.assertEqual(self.rows("kit-a")[1]["reason"], "moot: answered in the thread")  # the first reason stays
        r = self.run_cli("close", "--session", "kit-a", "kit-a:9")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no item kit-a:9", r.stderr)


class AllLanes(Store):
    """DW-3: one command lists the open items of all live lanes, oldest first."""

    def test_list_all_two_sessions_oldest_first(self):
        self.session("kit-a")
        self.session("kit-b")
        self.session("kit-c", status="ended")  # an ended lane is not live
        self.session("kit-d")  # a live lane with no asks.tsv has no item
        self.plant("kit-a",
                   ("kit-a:1", "accept build 12", "https://ci.example/b/12", "2026-12-03T10:00:00Z", "now", "user", "", ""),
                   ("kit-a:2", "send the draft", "https://chat.example/d/7", "2026-11-30T10:00:00Z", "optional", "user",
                    "2026-12-01T10:00:00Z", "done"))
        self.plant("kit-b",
                   ("kit-b:1", "merge word on #4", "https://git.example/pr/4", "2026-12-01T10:00:00Z", "now", "user", "", ""),
                   ("kit-a:3", "approve the deploy", "https://ci.example/d/2", "2026-12-02T10:00:00Z", "waits-third-party",
                    "user", "", ""))
        self.plant("kit-c",
                   ("kit-c:1", "old ask", "https://x.example/1", "2026-11-01T10:00:00Z", "now", "user", "", ""))
        r = self.run_cli("list", "--all", "--format", "tsv")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.splitlines()
        self.assertEqual(out[0], "session\t" + HEADER)
        self.assertEqual([tuple(ln.split("\t")[:2]) for ln in out[1:]],
                         [("kit-b", "kit-b:1"), ("kit-b", "kit-a:3"), ("kit-a", "kit-a:1")])
        table = self.run_cli("list", "--all").stdout.splitlines()
        self.assertEqual(table[0], "| id | session | action | link | since | state |")
        self.assertTrue(table[2].startswith("| kit-b:1 | kit-b | merge word on #4 | https://git.example/pr/4 | 2026-12-01 10:00 UTC ("))

    def test_no_live_session_no_item(self):
        r = self.run_cli("list", "--all")
        self.assertEqual((r.returncode, r.stdout), (0, "no open user action\n"))


class Table(unittest.TestCase):
    def test_age_and_pipe_escape(self):
        now = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
        rows = [{"id": "a:1", "action": "pick a | b", "link": "pane w2", "since": "2026-12-08T10:00:00Z", "state": "now",
                 "closed": ""}]
        self.assertEqual(user_asks.render_table(rows, now=now).splitlines()[2],
                         "| a:1 | pick a \\| b | pane w2 | 2026-12-08 10:00 UTC (2d) | now |")
        self.assertEqual([user_asks.age("2026-12-10T09:30:00Z", now), user_asks.age("2026-12-10T05:00:00Z", now),
                          user_asks.age("bad", now)], ["30m", "5h", "?"])


if __name__ == "__main__":
    unittest.main()
