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

    def test_corrupt_ledger_is_exit_2(self):
        d = Path(self.env["CONTEXT_ROOT"]) / "state"
        d.mkdir()
        (d / "drafts.ndjson").write_text("not json\n", encoding="utf-8")
        p = self.run_cli("open")
        self.assertEqual(p.returncode, 2)
        self.assertIn("drafts:", p.stderr)


if __name__ == "__main__":
    unittest.main()
