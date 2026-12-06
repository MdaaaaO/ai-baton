"""release_units.py (#906): the release bumps `metadata.version` and sets `metadata.updated` for every unit changed
since the last release tag and for no other; a unit a PR already bumped is not bumped twice. On a throw-away git repo.
Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = HERE.parent / "bin"
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(HERE.parent))
import release_units  # noqa: E402
from tests import hermetic_env  # noqa: E402

UNIT = '---\nname: {n}\ndescription: A demo. Use when asked.\nmetadata:\n  version: "{v}"\n  updated: "2026-09-01"\n  reviewed: "2026-09-01"\n---\n\n# {n}\n{body}'


def sh(cwd: Path, *args: str) -> str:
    r = subprocess.run(args, cwd=cwd, env=hermetic_env(cwd), capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"{args}: {r.stderr}")
    return r.stdout


class Kit:
    def __init__(self, tmp: str):
        self.root = Path(tmp) / "kit"
        self.root.mkdir()
        sh(self.root, "git", "init", "-q", "-b", "main")
        sh(self.root, "git", "config", "user.email", "t@example.com")
        sh(self.root, "git", "config", "user.name", "t")
        for n, v in (("changed", "3"), ("untouched", "5"), ("prebumped", "2"), ("readme", "4")):
            self.write(f"skills/{n}/SKILL.md", UNIT.format(n=n, v=v, body=""))
            self.write(f"skills/{n}/README.md", "# r\n")
        self.write("agents/helper.md", UNIT.format(n="helper", v="7", body=""))
        self.write("agents/still.md", UNIT.format(n="still", v="1", body=""))
        self.commit("v0.1.0")
        sh(self.root, "git", "tag", "v0.1.0")

    def write(self, rel: str, text: str) -> None:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def text(self, rel: str) -> str:
        return (self.root / rel).read_text(encoding="utf-8")

    def commit(self, msg: str) -> None:
        sh(self.root, "git", "add", "-A")
        sh(self.root, "git", "commit", "-q", "-m", msg)

    def run(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = release_units.main(["--repo", str(self.root), *args])
        return rc, out.getvalue(), err.getvalue()


class ReleaseBumps(unittest.TestCase):
    def test_bumps_every_changed_unit_and_no_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = Kit(tmp)
            k.write("skills/changed/run.sh", "#!/bin/sh\necho hi\n")                         # a script: the unit changed
            k.write("agents/helper.md", UNIT.format(n="helper", v="7", body="more\n"))     # an agent's own file
            k.write("skills/prebumped/SKILL.md", UNIT.format(n="prebumped", v="3", body="x\n"))  # bumped by a PR before #906
            k.write("skills/readme/README.md", "# r\n\nmore\n")                            # README only: not the unit's
            k.write("skills/fresh/SKILL.md", UNIT.format(n="fresh", v="1", body=""))       # new since the tag
            k.commit("feat: changes")
            before = {u: k.text(u) for u in ("skills/untouched/SKILL.md", "skills/readme/SKILL.md", "agents/still.md",
                                               "skills/prebumped/SKILL.md", "skills/fresh/SKILL.md")}
            rc, out, err = k.run("--dry-run", "--date", "2026-12-05")
            self.assertEqual((rc, err), (0, ""))
            self.assertIn("bump  skills/changed/SKILL.md  3 → 4  updated 2026-12-05", out)
            self.assertIn("would bump 2 unit(s) changed since v0.1.0, kept 2", out)
            self.assertIn('version: "3"', k.text("skills/changed/SKILL.md"))  # the dry run wrote nothing
            rc, out, err = k.run("--date", "2026-12-05")
            self.assertEqual((rc, err), (0, ""), out)
            self.assertIn("bump  agents/helper.md  7 → 8", out)
            self.assertIn("keep  skills/prebumped/SKILL.md  3 (already 3 > 2 at v0.1.0)", out)
            self.assertIn("keep  skills/fresh/SKILL.md  1 (new since the tag)", out)
            self.assertIn("bumped 2 unit(s) changed since v0.1.0, kept 2", out)
            changed = k.text("skills/changed/SKILL.md")
            self.assertIn('  version: "4"\n  updated: "2026-12-05"\n  reviewed: "2026-09-01"\n', changed)
            self.assertEqual(changed, UNIT.format(n="changed", v="4", body="").replace('updated: "2026-09-01"', 'updated: "2026-12-05"'))
            self.assertIn('  version: "8"\n  updated: "2026-12-05"\n', k.text("agents/helper.md"))
            for u, text in before.items():
                self.assertEqual(k.text(u), text, u)
            self.assertEqual(sorted(sh(k.root, "git", "diff", "--name-only").split()), ["agents/helper.md", "skills/changed/SKILL.md"])

    def test_a_renamed_unit_is_bumped_at_its_new_path_from_its_old_version(self):
        # DW-10: a rename alone, and a rename with a change, both bump from the version the tag has at the old path
        with tempfile.TemporaryDirectory() as tmp:
            k = Kit(tmp)
            sh(k.root, "git", "mv", "agents/helper.md", "agents/aide.md")                    # renamed only
            sh(k.root, "git", "mv", "skills/changed", "skills/moved")                         # renamed ...
            k.write("skills/moved/SKILL.md", k.text("skills/moved/SKILL.md") + "1. One more step.\n")  # ... and changed
            k.commit("refactor: rename two units")
            rc, out, err = k.run("--date", "2026-12-05")
            self.assertEqual((rc, err), (0, ""), out)
            self.assertIn("bump  agents/aide.md  7 → 8", out)
            self.assertIn("bump  skills/moved/SKILL.md  3 → 4", out)
            self.assertIn('  version: "8"\n', k.text("agents/aide.md"))
            self.assertIn('  version: "4"\n  updated: "2026-12-05"\n', k.text("skills/moved/SKILL.md"))
            self.assertNotIn("new since the tag", out)

    def test_a_second_run_at_the_same_tag_does_not_bump_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = Kit(tmp)
            k.write("skills/changed/run.sh", "#!/bin/sh\n"); k.commit("feat: x")
            self.assertEqual(k.run("--date", "2026-12-05")[0], 0)
            k.commit("chore(release): bump changed units")
            rc, out, _err = k.run("--date", "2026-12-06")
            self.assertEqual(rc, 0)
            self.assertIn("keep  skills/changed/SKILL.md  4 (already 4 > 3 at v0.1.0)", out)
            self.assertIn('updated: "2026-12-05"', k.text("skills/changed/SKILL.md"))

    def test_no_tag_bad_date_and_a_broken_version_exit_non_zero_and_write_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = Kit(tmp)
            sh(k.root, "git", "tag", "-d", "v0.1.0")
            rc, _out, err = k.run()
            self.assertEqual(rc, 2); self.assertIn("no `v[0-9]*` tag reachable from HEAD", err)
            sh(k.root, "git", "tag", "v0.1.0")
            self.assertEqual(k.run("--date", "05.12.2026")[0], 2)
            self.assertEqual(k.run("--date")[0], 2)
            self.assertEqual(k.run("--since", "no-such-ref")[0], 2)
            k.write("skills/changed/run.sh", "#!/bin/sh\n")
            k.write("agents/helper.md", UNIT.format(n="helper", v="x", body=""))
            k.commit("feat: broken version")
            rc, _out, err = k.run("--date", "2026-12-05")
            self.assertEqual(rc, 1); self.assertIn("agents/helper.md: `metadata.version` is missing or not an integer", err)
            self.assertIn('version: "3"', k.text("skills/changed/SKILL.md"))  # nothing written when one unit fails

    def test_cli_from_the_repo_defaults_to_today_in_utc(self):
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as tmp:
            k = Kit(tmp)
            k.write("skills/changed/run.sh", "#!/bin/sh\n"); k.commit("feat: x")
            p = subprocess.run([sys.executable, str(BIN / "release_units.py")], cwd=k.root, env=hermetic_env(k.root),
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn(f'updated: "{datetime.now(timezone.utc).date().isoformat()}"', k.text("skills/changed/SKILL.md"))

    def test_a_clock_behind_the_base_tip_writes_the_tips_date_and_a_second_run_changes_nothing(self):
        # the cutter's clock (injected) is two days behind the newest commit's UTC date: the script writes that
        # commit's date, the gate's floor, not its own today; the ordinary case is the test below
        from datetime import datetime, timedelta, timezone
        from unittest import mock
        import review_gate as gate
        with tempfile.TemporaryDirectory() as tmp:
            k = Kit(tmp)
            k.write("skills/changed/run.sh", "#!/bin/sh\n"); k.commit("feat: x")
            tip = gate.commit_day("HEAD", k.root)
            behind = (datetime.fromisoformat(tip) - timedelta(days=2)).date().isoformat()
            with mock.patch.object(release_units, "utc_today", return_value=behind):
                rc, out, err = k.run()
                self.assertEqual((rc, err), (0, ""), out)
                self.assertIn(f"bump  skills/changed/SKILL.md  3 → 4  updated {tip}", out)
                k.commit("chore(release): bump changed units")
                before = k.text("skills/changed/SKILL.md")
                rc, out, _err = k.run()
                self.assertEqual(rc, 0)
                self.assertIn("keep  skills/changed/SKILL.md  4 (already 4 > 3 at v0.1.0)", out)
                self.assertEqual(k.text("skills/changed/SKILL.md"), before)
                self.assertEqual(sh(k.root, "git", "status", "--porcelain"), "")

    def test_the_default_date_is_utc_today_and_inside_the_gates_window(self):
        # the gate's window for a bump row: the base tip's commit date in UTC .. tomorrow in UTC; the script writes
        # UTC today, which is never before a commit already made nor past tomorrow
        from datetime import datetime, timezone
        import review_gate as gate
        with tempfile.TemporaryDirectory() as tmp:
            k = Kit(tmp)
            k.write("skills/changed/run.sh", "#!/bin/sh\n"); k.commit("feat: x")
            rc, out, err = k.run()
            self.assertEqual((rc, err), (0, ""), out)
            today = datetime.now(timezone.utc).date().isoformat()
            self.assertIn(f"bump  skills/changed/SKILL.md  3 → 4  updated {today}", out)
            self.assertLessEqual(today, gate.latest_date())
            tip = int(sh(k.root, "git", "show", "-s", "--format=%ct", "HEAD"))
            self.assertGreaterEqual(today, datetime.fromtimestamp(tip, timezone.utc).date().isoformat())


if __name__ == "__main__":
    unittest.main()
