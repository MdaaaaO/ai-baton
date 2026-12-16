"""No pull request is exempt from the version rule (#916, after #906 moved the bump to the release): the workflows
compute no exemption from a `wording` label, a `[skip-bump]` title or a Dependabot manifest-only diff, and the gate
itself gives one verdict for a diff however its caller marked it. Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = HERE.parent / "bin"
KIT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
from tests import hermetic_env  # noqa: E402
from tests.test_review_gate import Repo, UNIT  # noqa: E402

WORKFLOWS = KIT / ".github" / "workflows"


class WorkflowsComputeNoExemption(unittest.TestCase):
    def test_no_workflow_names_the_exemption(self):
        for wf in sorted(WORKFLOWS.glob("*.yml")):
            text = wf.read_text(encoding="utf-8")
            with self.subTest(workflow=wf.name):
                self.assertIsNone(re.search(r"skip[-_]bump", text, re.I), "a bump exemption is computed or passed")

    def test_the_gate_steps_read_no_label_and_no_title(self):
        # the gate and the evidence run on the diff alone: nothing about the PR's label, title or body reaches them
        for name, marker in (("ci.yml", "Review gate (tier 0"), ("claude-review.yml", "Prepare the evidence (tier 1)")):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            step = text.split(marker, 1)[1].split("\n      - ", 1)[0]
            with self.subTest(workflow=name):
                for needle in ("labels", "pull_request.title", "pull_request.body", "wording"):
                    self.assertNotIn(needle, step)


class GateGivesOneVerdict(unittest.TestCase):
    """The same diff, run the way a `wording`-labelled PR, a `[skip-bump]` PR and a plain PR reach the gate (the old
    callers passed `--skip-bump` for the first two): one exit code and one report."""

    def run_gate(self, r: Repo, *extra: str) -> tuple[int, str]:
        p = subprocess.run([sys.executable, str(BIN / "review_gate.py"), "--repo", str(r.root), "--base", "main",
                            "--head", "HEAD", *extra], capture_output=True, text=True, env=hermetic_env(r.root))
        return p.returncode, p.stdout

    def test_a_version_change_is_refused_the_same_way_with_and_without_the_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("skills/demo/SKILL.md", UNIT.format(v="2", u="2026-09-02", req="", body="2. Do more.\n"))
            r.commit("a wording change that bumps")
            plain = self.run_gate(r)
            self.assertNotEqual(plain[0], 0, plain)
            self.assertIn("metadata.version", plain[1])
            self.assertEqual(self.run_gate(r, "--skip-bump"), plain)

    def test_a_clean_change_passes_the_same_way_with_and_without_the_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("skills/demo/SKILL.md", UNIT.format(v="1", u="2026-09-01", req="", body="2. Do more.\n"))
            r.commit("behaviour change, no bump")
            plain = self.run_gate(r)
            self.assertEqual(plain[0], 0, plain)
            self.assertEqual(self.run_gate(r, "--skip-bump"), plain)


if __name__ == "__main__":
    unittest.main()
