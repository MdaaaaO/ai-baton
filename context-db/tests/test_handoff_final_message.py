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

PROMPT_BLOCK = "```\nRegister as the successor of `lane-a`.\nFirst task: ticket 12.\n```"
DECISIONS = (
    "Decisions\n"
    "1. Run a retro of this session against the kit? — (1) Yes, Recommended (2) No\n"
    "2. Offer /memory-prune? — (1) Yes, Recommended (2) No\n"
)


def step(n: int) -> str:
    m = re.search(rf"^{n}\. (.*?)(?=^\d+\. |^## )", SKILL, re.M | re.S)
    assert m, f"step {n} missing"
    return " ".join(m.group(1).split())


def final_message(headless: bool) -> str:
    """The final message as step 12 of the skill states it: its numbered order, the close line of step 13, and
    for a headless run the `Decisions` block after both. A skill that fixes no order cannot build one."""
    s12, s13 = step(12), step(13)
    order = re.findall(r"\*\*\((\d)\)\*\* (.*?)(?=, \*\*\(\d\)|\. )", s12)
    assert [n for n, _ in order] == ["1", "2"], f"step 12 states no two-part order: {s12[:80]}"
    close_cmd = re.search(r"\(`(/exit)`", s13)
    assert close_cmd, "step 13 gives no close command"
    close = f"This session is finished: close this claude process now (`{close_cmd.group(1)}`)."
    parts = {"prompt": PROMPT_BLOCK, "close line": close}
    out = []
    for _, text in order:
        key = next(k for k in parts if k in text)
        out.append(parts[key])
    if headless:
        assert "Decisions` block" in s12 and s12.index("Decisions` block") > s12.index("close line"), "no headless Decisions rule"
        out.append(DECISIONS)
    return "\n\n".join(out) + "\n"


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
        msg = final_message(headless=False)
        self.assertTrue(msg.rstrip().endswith("(`/exit`)."))  # prompt block first, close line last
        self.assertLess(msg.index("```"), msg.index("finished"))
        self.assertEqual(check(msg), "")

    def test_headless_final_message_is_silent(self):
        msg = final_message(headless=True)
        self.assertLess(msg.index("finished"), msg.index("Decisions"))
        self.assertEqual(check(msg), "")

    def test_the_old_prose_question_is_flagged(self):
        old = f"Run a retro of this session against the kit?\n\n{PROMPT_BLOCK}\n\nclose line\nRun a retro of this session against the kit?"
        self.assertNotEqual(check(old), "")


if __name__ == "__main__":
    unittest.main()
