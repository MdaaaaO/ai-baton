"""drafts.py — the ledger of chat drafts: add, ask, close; one open draft per conversation; a draft with no thread.
Stdlib unittest. Run: make -C context-db test T=test_drafts."""
from __future__ import annotations
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from tests import hermetic_env  # noqa: E402

DRAFTS = HERE.parent / "bin" / "drafts.py"


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.env = hermetic_env(Path(self._tmp.name).resolve())
        Path(self.env["CONTEXT_ROOT"]).mkdir()

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(DRAFTS), *args], capture_output=True, text=True, env=self.env,
                              stdin=subprocess.DEVNULL)

    def out(self, *args: str) -> str:
        p = self.run_cli(*args)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    def add(self, did: str, channel: str = "C1", *more: str) -> str:
        return self.out("add", "--channel", channel, "--draft-id", did, "--gist", "review ask", *more)


class Ledger(Case):
    def test_add_ask_close(self):
        """DW-1: asked with the same --to and --about prints the draft; close removes it from open."""
        self.add("D1", "C1", "--thread", "1.2", "--to", "ann", "--about", "PR-5", "--key", "k1")
        self.assertIn("draft=D1 state=open", self.out("asked", "--to", "ann", "--about", "PR-5"))
        self.assertEqual(self.out("asked", "--to", "ann", "--about", "PR-6").strip(), "none")
        self.assertIn("draft=D1", self.out("open"))
        self.assertIn("draft=D1", self.out("open", "--key", "k1"))
        self.assertEqual(self.out("open", "--key", "k2").strip(), "NO-DRAFTS")
        self.assertIn("closed: sent", self.out("close", "D1", "--outcome", "sent"))
        self.assertEqual(self.out("open").strip(), "NO-DRAFTS")
        self.assertIn("state=sent", self.out("asked", "--to", "ann", "--about", "PR-5"))
        self.assertIn("no change", self.out("close", "D1", "--outcome", "gone"))

    def test_gone_is_not_an_ask(self):
        self.add("D1", "C1", "--to", "ann", "--about", "PR-5")
        self.out("close", "D1", "--outcome", "gone")
        self.assertEqual(self.out("asked", "--to", "ann", "--about", "PR-5").strip(), "none")

    def test_second_add_for_one_conversation_prints_the_first_id(self):
        """DW-2: same channel and thread: the first id, nothing written; no thread is accepted; another thread coexists."""
        self.assertIn("recorded", self.add("D1", "C1"))
        ledger = Path(self.env["CONTEXT_ROOT"]) / "state" / "drafts.ndjson"
        before = ledger.read_text(encoding="utf-8")
        self.assertEqual(self.add("D2", "C1").strip(), "exists D1")
        self.assertEqual(ledger.read_text(encoding="utf-8"), before)
        self.assertIn("recorded", self.add("D3", "C1", "--thread", "1.2"))
        self.assertEqual(self.add("D4", "C1", "--thread", "1.2").strip(), "exists D3")
        self.assertIn("recorded", self.add("D5", "C2"))
        self.assertIn("recorded", (self.close_then_add()))

    def close_then_add(self) -> str:
        self.out("close", "D1", "--outcome", "gone")
        return self.add("D6", "C1")

    def test_a_draft_with_no_thread_is_accepted(self):
        """DW-2: no --thread is a channel's top-level draft."""
        self.assertIn("draft D1 recorded", self.add("D1", "C1"))
        self.assertIn("thread=-", self.out("open"))

    def test_an_id_open_elsewhere_is_refused_not_overwritten(self):
        self.add("D1", "C1", "--thread", "1.1")
        self.assertIn("id D1 is already open", self.add("D1", "C2"))
        self.assertEqual(self.out("open").count("draft="), 1)

    def test_empty_asked_values_are_refused(self):
        self.add("D1", "C1")
        self.assertEqual(self.run_cli("asked", "--to", "", "--about", "").returncode, 2)

    def test_close_under_another_key_says_so(self):
        self.add("D1", "C1", "--key", "k1")
        self.assertIn("open under another key", self.out("close", "D1", "--outcome", "gone", "--key", "k2"))
        self.assertIn("draft=D1", self.out("open"))

    def test_a_bad_line_is_skipped_with_a_warning(self):
        d = Path(self.env["CONTEXT_ROOT"]) / "state"
        d.mkdir()
        (d / "drafts.ndjson").write_text("not json\n", encoding="utf-8")
        self.add("D1", "C1")
        p = self.run_cli("open")
        self.assertEqual(p.returncode, 0)
        self.assertIn("skipped", p.stderr)
        self.assertIn("draft=D1", p.stdout)

    def test_a_torn_last_line_does_not_swallow_the_next_record(self):
        d = Path(self.env["CONTEXT_ROOT"]) / "state"
        d.mkdir()
        (d / "drafts.ndjson").write_bytes(b"not json")
        self.assertIn("recorded", self.add("D1", "C1"))
        self.assertIn("draft=D1", self.run_cli("open").stdout)
        self.assertIn("exists D1", self.add("D2", "C1"))

    def test_a_non_utf8_ledger_is_exit_2_not_a_traceback(self):
        d = Path(self.env["CONTEXT_ROOT"]) / "state"
        d.mkdir()
        (d / "drafts.ndjson").write_bytes(b"\xff\xfe\n")
        p = self.run_cli("open")
        self.assertEqual(p.returncode, 2)
        self.assertNotIn("Traceback", p.stderr)
        old = Path(self.env["CONTEXT_ROOT"]) / "state" / "swarm" / "k1"
        old.mkdir(parents=True)
        (d / "drafts.ndjson").unlink()
        (old / "drafts.ndjson").write_bytes(b"\xff\xfe\n")
        p = self.run_cli("open")
        self.assertEqual(p.returncode, 2)
        self.assertNotIn("Traceback", p.stderr)

    def test_an_existing_imported_backup_is_kept(self):
        old = Path(self.env["CONTEXT_ROOT"]) / "state" / "swarm" / "k1"
        old.mkdir(parents=True)
        (old / "drafts.ndjson.imported").write_text("first backup\n", encoding="utf-8")
        (old / "drafts.ndjson").write_text('{"event":"open","draft_id":"O1","channel":"C9","gist":"g","at":"t"}\n', encoding="utf-8")
        self.out("open")
        self.assertEqual((old / "drafts.ndjson.imported").read_text(encoding="utf-8"), "first backup\n")
        self.assertEqual(len(list(old.glob("drafts.ndjson.imported.*"))), 1)

    def test_an_old_swarm_ledger_is_imported_once(self):
        old = Path(self.env["CONTEXT_ROOT"]) / "state" / "swarm" / "k1"
        old.mkdir(parents=True)
        (old / "drafts.ndjson").write_text(
            '{"event":"open","draft_id":"O1","channel":"C9","thread_ts":"1.5","gist":"old","at":"2026-11-01T00:00:00Z"}\n'
            '{"event":"open","draft_id":"O2","channel":"C9","thread_ts":"1.6","gist":"old2","at":"2026-11-01T00:00:00Z"}\n'
            '{"event":"close","draft_id":"O2","outcome":"sent","at":"2026-11-02T00:00:00Z"}\n', encoding="utf-8")
        got = self.out("open", "--key", "k1")
        self.assertIn("draft=O1", got)
        self.assertIn("thread=1.5", got)
        self.assertNotIn("O2", got)
        self.assertEqual(self.out("open", "--key", "k1").count("draft=O1"), 1)
        self.assertFalse((old / "drafts.ndjson").exists())


if __name__ == "__main__":
    unittest.main()
