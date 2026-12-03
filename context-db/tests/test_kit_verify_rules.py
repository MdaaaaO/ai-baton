"""kit_verify — one home per rule (#787): a prose paragraph that appears word for word in two files of the kit fails
the check; short lines, tables, fenced code and frontmatter are not paragraphs. Fixture strings plus the kit's own
files; no env store, no git. Stdlib unittest. Run: make -C context-db test."""
from __future__ import annotations
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "bin"))

import kit_verify  # noqa: E402

RULE = ("A runner reads only the bundle and never calls git show or polls a CI log, because the bundle already holds "
        "every blob and every check the review needs, and a second read only spends turns on an answer it has.")
FM = '---\nname: x\n---\n\n'


class DuplicatedRuleParagraphs(unittest.TestCase):
    def test_same_paragraph_in_two_files_fails(self):
        errs = kit_verify.duplicated_rule_paragraphs({"agents/a.md": FM + RULE + "\n", "skills/s/reference/b.md": "# t\n\n" + RULE + "\n"})
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("skills/s/reference/b.md", errs[0])
        self.assertIn("agents/a.md", errs[0])

    def test_spacing_case_and_list_marker_do_not_hide_a_copy(self):
        copy = "- " + RULE.upper().replace(" ", "  ")
        self.assertEqual(len(kit_verify.duplicated_rule_paragraphs({"a.md": RULE + "\n", "b.md": copy + "\n"})), 1)

    def test_a_pointer_is_not_a_copy(self):
        errs = kit_verify.duplicated_rule_paragraphs({"a.md": RULE + "\n", "b.md": "The bundle rule lives in `a.md`; read it there.\n"})
        self.assertEqual(errs, [])

    def test_short_lines_tables_and_code_are_skipped(self):
        short = "Never post a review.\n"
        table = "| a | " + RULE + " |\n"
        code = "```\n" + RULE + "\n```\n"
        files = {"a.md": short + table + code, "b.md": short + table + code}
        self.assertEqual(kit_verify.duplicated_rule_paragraphs(files), [])

    def test_a_paragraph_repeated_in_one_file_fails(self):
        errs = kit_verify.duplicated_rule_paragraphs({"a.md": RULE + "\n\nother text\n\n" + RULE + "\n"})
        self.assertEqual(len(errs), 1, errs)

    def test_an_allow_listed_file_is_not_flagged(self):
        name = next(iter(kit_verify.RULE_PARA_ALLOW))
        self.assertEqual(kit_verify.duplicated_rule_paragraphs({"a.md": RULE + "\n", name: RULE + "\n"}), [])

    def test_check_rule_homes_reads_the_scanned_globs(self):
        with tempfile.TemporaryDirectory() as d:
            kit = Path(d).resolve()
            (kit / "agents").mkdir()
            (kit / "skills" / "s" / "reference").mkdir(parents=True)
            (kit / "agents" / "a.md").write_text(FM + RULE + "\n")
            (kit / "skills" / "s" / "reference" / "r.md").write_text(RULE + "\n")
            errors: list[str] = []
            kit_verify.check_rule_homes(errors, kit)
            self.assertEqual(len(errors), 1, errors)

    def test_the_kits_own_files_have_one_home_per_rule(self):
        errors: list[str] = []
        kit_verify.check_rule_homes(errors)
        self.assertEqual(errors, [])


class Kgh(unittest.TestCase):
    """bin/kgh: eval the kit's gh-env exports, then exec gh with the same arguments (#787)."""
    KGH = HERE.parents[1] / "bin" / "kgh"

    def run_kgh(self, args, path_dirs, env_extra=None):
        env = {k: v for k, v in os.environ.items() if k != "XDG_RUNTIME_DIR"}
        env["PATH"] = os.pathsep.join(path_dirs + ["/usr/bin", "/bin"])
        env.update(env_extra or {})
        return subprocess.run([str(self.KGH), *args], capture_output=True, text=True, env=env)

    def stub_gh(self, d: Path) -> Path:
        gh = d / "gh"
        gh.write_text('#!/bin/sh\nprintf "args=%s\\n" "$*"\nexit 7\n')
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        return d

    def test_it_is_executable(self):
        self.assertTrue(os.access(self.KGH, os.X_OK))

    def test_it_passes_the_arguments_and_the_exit_status_of_gh(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as ctx:
            r = self.run_kgh(["issue", "view", "5"], [str(self.stub_gh(Path(d)))], {"CONTEXT_ROOT": ctx})
            self.assertEqual(r.returncode, 7, r.stderr)
            self.assertIn("args=issue view 5", r.stdout)

    def test_no_gh_on_path_exits_127(self):
        with tempfile.TemporaryDirectory() as ctx:
            env_path = "/nonexistent-kgh-dir"
            env = {k: v for k, v in os.environ.items() if k != "XDG_RUNTIME_DIR"}
            env.update({"PATH": env_path, "CONTEXT_ROOT": ctx})
            r = subprocess.run(["/bin/bash", str(self.KGH), "--version"], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 127, r.stderr)
            self.assertIn("no gh on PATH", r.stderr)

    def test_a_failing_gh_env_exits_2_and_never_runs_gh(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as kit:
            kit_p = Path(kit)
            (kit_p / "bin").mkdir()
            (kit_p / "context-db" / "bin").mkdir(parents=True)
            (kit_p / "bin" / "kgh").write_text(self.KGH.read_text())
            (kit_p / "bin" / "kgh").chmod(0o755)
            (kit_p / "context-db" / "bin" / "kit_profile.py").write_text("import sys\nsys.exit(5)\n")
            env = {k: v for k, v in os.environ.items() if k != "XDG_RUNTIME_DIR"}
            env["PATH"] = os.pathsep.join([str(self.stub_gh(Path(d))), "/usr/bin", "/bin"])
            r = subprocess.run([str(kit_p / "bin" / "kgh"), "pr", "list"], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertNotIn("args=", r.stdout)
            self.assertIn("gh-env failed (exit 5)", r.stderr)


if __name__ == "__main__":
    unittest.main()
