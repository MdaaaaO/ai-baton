"""Tracker comment rules (#790): the delta-only comment, its length check, the single-PR close template and one
PR-pointer rule for each tracker kind, read from the skill files. Stdlib unittest."""
from __future__ import annotations
import re
import unittest
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[2] / "skills"


def read(name: str) -> str:
    return (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")


class CommentLengthCheckRuns(unittest.TestCase):
    def test_both_skills_run_the_comment_surface(self):
        for name in ("ticket-update", "ticket-close"):
            self.assertIn("length_check.py <file> --surface comment", read(name), name)

    def test_update_states_budget_and_optional_sections(self):
        t = read("ticket-update")
        self.assertIn("delta only", t)
        self.assertIn("about 80 words", t)
        self.assertIn("every section below is optional", t)


class CloseTemplate(unittest.TestCase):
    def test_pointer_per_dw_and_no_copied_blocks(self):
        t = read("ticket-close")
        self.assertIn("DW-1, DW-2 · delivered in <PR link>", t)
        self.assertIn("link, never copy", t)
        self.assertNotIn("copied unchanged", t)
        self.assertNotIn("paste them as they are", t)

    def test_as_built_and_miss_check_only_on_a_finding(self):
        t = read("ticket-close")
        self.assertRegex(t, r"As-built — only on a finding")
        self.assertIn("a clean run writes none", t)


class PrPointerRule(unittest.TestCase):
    def test_pr_open_one_rule_per_kind_no_github_comment(self):
        t = read("pr-open")
        m = re.search(r"5\. \*\*Tracker\*\*.*?\n6\. ", t, re.S)
        self.assertIsNotNone(m)
        step = m.group(0)
        self.assertEqual(len(re.findall(r"`jira`:", step)), 1)
        self.assertEqual(len(re.findall(r"`github`:", step)), 1)
        self.assertIn("whole comment", " ".join(step.split()))
        gh = step.split("`github`:")[1]
        self.assertIn("post no comment", gh)
        self.assertNotIn("comment the PR link", step)

    def test_ticket_update_one_rule_per_kind(self):
        t = read("ticket-update")
        self.assertEqual(t.count("the PR pointer is one line, `**PR** <url>`"), 1)
        self.assertEqual(t.count("the PR pointer is `Closes #<n>`"), 1)
        self.assertIn("post **no** comment for a PR link", t)


if __name__ == "__main__":
    unittest.main()
