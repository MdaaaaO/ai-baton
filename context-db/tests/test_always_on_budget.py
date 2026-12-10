"""kit_verify — the always-on budget (#807): `WORKSPACE.md` loads into every turn of every session, so its cap is
8,500 bytes, and docs/loading.md quotes every size and cap through `<!-- kit-verify:<key> -->` spans kit-verify
writes, so a lowered cap cannot leave a hand-typed number behind. Temp kit dirs and the kit's own files; no env
store, no git. Stdlib unittest. Run: make -C context-db test."""
from __future__ import annotations
import re
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "bin"))

import kit_verify  # noqa: E402


class WorkspaceBudget(unittest.TestCase):
    def test_the_cap_is_8500_bytes(self):
        self.assertEqual(kit_verify.ALWAYS_ON_BUDGET["WORKSPACE.md"], 8_500)

    def test_the_kits_own_workspace_md_fits(self):
        errors: list[str] = []
        kit_verify.check_always_on_budget(errors)
        self.assertEqual([e for e in errors if e.startswith("WORKSPACE.md")], [])

    def run_on(self, workspace: bytes) -> list[str]:
        """check_always_on_budget against a temp kit whose WORKSPACE.md is `workspace` and whose other always-on
        files are empty."""
        with tempfile.TemporaryDirectory() as tmp:
            kit = Path(tmp)
            for rel in kit_verify.ALWAYS_ON_BUDGET:
                (kit / rel).parent.mkdir(parents=True, exist_ok=True)
                (kit / rel).write_bytes(b"")
            (kit / "WORKSPACE.md").write_bytes(workspace)
            saved = kit_verify.KIT
            kit_verify.KIT = kit
            try:
                errors: list[str] = []
                kit_verify.check_always_on_budget(errors)
                return errors
            finally:
                kit_verify.KIT = saved

    def test_one_byte_over_the_cap_fails_and_the_cap_itself_passes(self):
        self.assertEqual(self.run_on(b"x" * 8_500), [])
        errors = self.run_on(b"x" * 8_501)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("WORKSPACE.md: 8501 bytes > 8500", errors[0])

    def test_crlf_line_ends_count_as_one_byte(self):
        self.assertEqual(self.run_on(b"x\r\n" * 4_250), [])  # 8,500 bytes once the CR is folded


def strip_spans(text: str) -> str:
    return kit_verify.LOADING_MARKER.sub("", text)


class GeneratedBudgetNumbers(unittest.TestCase):
    """DW-4: the byte numbers in docs/loading.md are generated, never typed."""

    def with_doc(self, text: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            saved = kit_verify.LOADING_MD
            kit_verify.LOADING_MD = Path(tmp) / "loading.md"
            kit_verify.LOADING_MD.write_text(text, encoding="utf-8")
            try:
                errors: list[str] = []
                kit_verify.check_budget_spans(errors)
                return errors
            finally:
                kit_verify.LOADING_MD = saved

    def test_the_values_come_from_the_caps(self):
        v = kit_verify.budget_span_values()
        cap = kit_verify.ALWAYS_ON_BUDGET["WORKSPACE.md"]
        self.assertEqual(v["workspace-cap"], f"{cap:,} B")
        self.assertEqual(v["workspace-fail"], f"{cap + 1:,} B")
        self.assertEqual(v["desc-cap"], f"{kit_verify.DESC_TOTAL_BYTES:,} B")
        size = len((kit_verify.KIT / "WORKSPACE.md").read_bytes().replace(b"\r\n", b"\n"))
        self.assertEqual(v["workspace-bytes"], f"{size:,} B")

    def test_the_real_doc_marks_every_budget_number(self):
        errors: list[str] = []
        kit_verify.check_budget_spans(errors)
        self.assertEqual(errors, [])

    def test_a_hand_edit_inside_a_cap_span_fails(self):
        doc = kit_verify.LOADING_MD.read_text(encoding="utf-8")
        edited = re.sub(r"(<!-- kit-verify:workspace-cap -->).*?(<!-- /kit-verify:workspace-cap -->)",
                        r"\g<1>10,000 B\g<2>", doc)
        self.assertNotEqual(edited, doc)
        errors = self.with_doc(edited)
        self.assertTrue(any("kit-verify:workspace-cap" in e and "--loading-table --write" in e for e in errors), errors)

    def test_a_removed_span_fails(self):
        errors = self.with_doc("no markers here\n")
        self.assertEqual({e.split("kit-verify:")[1].split(" ")[0] for e in errors}, set(kit_verify.budget_span_values()))

    def test_no_cap_is_typed_outside_a_span(self):
        bare = strip_spans(kit_verify.LOADING_MD.read_text(encoding="utf-8"))
        for key in ("workspace-cap", "workspace-fail", "env-template-cap", "env-template-fail", "desc-cap", "desc-fail"):
            number = kit_verify.budget_span_values()[key].removesuffix(" B")
            self.assertNotIn(number, bare, f"{number} ({key}) is typed by hand in docs/loading.md")

    def test_write_fills_an_empty_span(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved = kit_verify.LOADING_MD
            kit_verify.LOADING_MD = Path(tmp) / "loading.md"
            kit_verify.LOADING_MD.write_text("cap <!-- kit-verify:workspace-cap --><!-- /kit-verify:workspace-cap -->\n",
                                             encoding="utf-8")
            try:
                kit_verify.write_loading_table(kit_verify.budget_span_values())
                out = kit_verify.LOADING_MD.read_text(encoding="utf-8")
            finally:
                kit_verify.LOADING_MD = saved
        self.assertIn(f"-->{kit_verify.budget_span_values()['workspace-cap']}<!--", out)


if __name__ == "__main__":
    unittest.main()
