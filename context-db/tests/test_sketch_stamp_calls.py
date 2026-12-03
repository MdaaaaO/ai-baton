"""Every `sketch.py stamp` call written in a skill carries `--tracker` (#797): the default is github, so a call
without it hands a Jira ticket a bare marker. A call may wrap onto the next lines of its code span or fence."""
from __future__ import annotations
import re
import unittest
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[2] / "skills"
CALL = re.compile(r"sketch\.py stamp\b")


def stamp_calls(text: str):
    """Yield (line number, the call's text). In a fence a call is its line plus the lines it continues with a
    trailing backslash (no cap); in prose it is the code span, which may wrap onto the next lines up to its
    closing backtick or a blank line."""
    lines = text.splitlines()
    fenced = False
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith("```"):
            fenced = not fenced
            continue
        for m in CALL.finditer(ln):
            rest, j, chunk = ln[m.start():], i, []
            if fenced:
                while rest.rstrip().endswith("\\") and j + 1 < len(lines):
                    chunk.append(rest.rstrip()[:-1])
                    j += 1
                    rest = lines[j]
                chunk.append(rest)
            else:
                while True:
                    if "`" in rest:
                        chunk.append(rest.split("`", 1)[0])
                        break
                    chunk.append(rest)
                    j += 1
                    if j >= len(lines) or not lines[j].strip() or j - i > 8:
                        break
                    rest = lines[j]
            yield i + 1, " ".join(chunk)


class StampCalls(unittest.TestCase):
    def test_every_stamp_call_carries_tracker(self):
        calls = [(p, n, c) for p in sorted(SKILLS.rglob("*.md")) for n, c in stamp_calls(p.read_text())]
        self.assertTrue(calls, "no sketch.py stamp call found in skills/ — the scan is broken")
        bad = [f"{p.relative_to(SKILLS)}:{n}" for p, n, c in calls if "--tracker" not in c]
        self.assertEqual(bad, [], "sketch.py stamp without --tracker")

    def test_the_scan_sees_a_wrapped_call_without_it(self):
        text = "x `python3 s/sketch.py stamp --repo-slug a/b\n  --components c`\n"
        self.assertEqual([("--tracker" in c) for _, c in stamp_calls(text)], [False])

    def test_a_fenced_call_without_it_is_not_saved_by_the_next_command(self):
        text = "```\npython3 s/sketch.py stamp --repo-slug a/b\npython3 s/other.py --tracker jira\n```\n"
        self.assertEqual([("--tracker" in c) for _, c in stamp_calls(text)], [False])

    def test_a_long_backslash_wrapped_fenced_call_with_it_last_passes(self):
        text = ("```\npython3 s/sketch.py stamp \\\n  --repo-slug a/b \\\n  --paths x \\\n  --components y \\\n"
                "  --extra z \\\n  --tracker jira\n```\n")
        self.assertEqual([("--tracker" in c) for _, c in stamp_calls(text)], [True])


if __name__ == "__main__":
    unittest.main()
