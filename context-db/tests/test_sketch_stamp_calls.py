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
    trailing backslash or an indented continuation line (no cap); in a prose code span it runs to the closing
    backtick, which may be on a later line; in prose with no span only the rest of its own line, up to the first
    sentence break (`. `, `;`, `, then`)."""
    lines = text.splitlines()
    fenced = False
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith("```"):
            fenced = not fenced
            continue
        for m in CALL.finditer(ln):
            rest, j, chunk = ln[m.start():], i, []
            if fenced:
                while j + 1 < len(lines) and (rest.rstrip().endswith("\\")
                                              or lines[j + 1][:1] in (" ", "\t") and lines[j + 1].strip()):
                    chunk.append(rest.rstrip().rstrip("\\"))
                    j += 1
                    rest = lines[j]
                chunk.append(rest)
            elif ln[:m.start()].count("`") % 2 == 0:
                chunk.append(re.split(r"\. |;|, then", rest)[0])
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

    def test_prose_with_a_later_tracker_in_the_same_sentence_is_flagged(self):
        text = "Run sketch.py stamp --repo-slug a/b, then pass --tracker jira later.\n"
        self.assertEqual([("--tracker" in c) for _, c in stamp_calls(text)], [False])

    def test_an_unticked_call_is_not_saved_by_the_next_line(self):
        text = "Run sketch.py stamp --repo-slug a/b\nand --tracker jira.\n"
        self.assertEqual([("--tracker" in c) for _, c in stamp_calls(text)], [False])

    def test_a_fenced_indented_continuation_without_a_backslash_is_joined(self):
        text = "```\npython3 s/sketch.py stamp --repo-slug a/b\n  --tracker jira\n```\n"
        self.assertEqual([("--tracker" in c) for _, c in stamp_calls(text)], [True])


if __name__ == "__main__":
    unittest.main()
