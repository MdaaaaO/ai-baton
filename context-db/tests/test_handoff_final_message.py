"""The final message of `session-handoff` (step 12), written both ways, passes `carousel_check.py check` silent."""
from __future__ import annotations
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
CHECK = ROOT / "context-db" / "bin" / "carousel_check.py"
SKILL = (ROOT / "skills" / "session-handoff" / "SKILL.md").read_text(encoding="utf-8")
RETRO = (ROOT / "skills" / "session-retro" / "SKILL.md").read_text(encoding="utf-8")

PROMPT = "```\nRegister as the successor of `lane-a`.\nFirst task: ticket 12.\n```"
CLOSE = "This session is finished: close this claude process now (`/exit`)."
DECISIONS = (
    "Decisions\n"
    "1. Run a retro of this session against the kit? — (1) Yes, Recommended (2) No\n"
    "2. Offer /memory-prune? — (1) Yes, Recommended (2) No\n"
)


def check(text: str) -> str:
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "final.md"
        f.write_text(text, encoding="utf-8")
        p = subprocess.run([sys.executable, str(CHECK), "check", str(f)], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


class HandoffFinalMessage(unittest.TestCase):
    def test_skill_step_12_fixes_one_order_and_no_prose_offer(self):
        step = SKILL[SKILL.index("12. **The final message"):SKILL.index("13. **Close the process")]
        self.assertIn("one carousel", step)
        self.assertIn("`Decisions` block", step)
        self.assertIn("prompt", step.split("close line")[0])
        # the old prose offer line is gone from both skills, outside a carousel option
        self.assertNotRegex(SKILL, r"offer `/session-retro` in one line")
        self.assertNotRegex(RETRO, r"(suggest|offer) `/[a-z-]+( lint)?` in one line")

    def test_interactive_final_message_is_silent(self):
        # the carousel was called earlier in the turn; the message is the prompt block, then the close line
        self.assertEqual(check(f"{PROMPT}\n\n{CLOSE}\n"), "")

    def test_headless_final_message_is_silent(self):
        # prompt block, close line, then the Decisions block as the last thing in the reply
        self.assertEqual(check(f"{PROMPT}\n\n{CLOSE}\n\n{DECISIONS}"), "")

    def test_the_old_prose_question_is_flagged(self):
        old = f"Run a retro of this session against the kit?\n\n{PROMPT}\n\n{CLOSE}\nRun a retro of this session against the kit?"
        self.assertNotEqual(check(old), "")


if __name__ == "__main__":
    unittest.main()
