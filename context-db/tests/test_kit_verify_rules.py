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
        name, words = next(iter(kit_verify.RULE_PARA_ALLOW))
        para = words + " " + RULE
        self.assertEqual(kit_verify.duplicated_rule_paragraphs({"a.md": para + "\n", name: para + "\n"}), [])
        # the same file, another paragraph: still a copy
        self.assertEqual(len(kit_verify.duplicated_rule_paragraphs({"a.md": RULE + "\n", name: RULE + "\n"})), 1)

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


# Real text from origin/main at a8c3078 (agents/review-runner.md:66-69 and agents/auto-runner.md:27-29): the gh-env
# paragraph the ticket's table lists as copied in six files. Reworded, so only the near-copy measure sees it.
BASE_RUNNER = """2. First `eval "$(python3 $BATON/context-db/bin/kit_profile.py gh-env)"` — the same line `fetch-context.sh`
   already runs, exporting `github.sandbox_token_prefix` where a sandbox needs it and nothing where `gh` is
   logged in natively — in the same Bash command as each of the five live `gh` reads below
   (`eval "$(…gh-env)" && gh api …`: an export does not survive into the next Bash call) (step 1's skipped-file read; this step's `head/AGENTS.md`
   fallback; step 4's base blob and external-repo file; step 4b's `ref()` search).
"""
BASE_AUTO = """2. First `eval "$(python3 $BATON/context-db/bin/kit_profile.py gh-env)"` — the same line `fetch-context.sh`
   already runs, exporting `github.sandbox_token_prefix` where a sandbox needs it and nothing where `gh` is
   logged in natively — in the same Bash command as each live `gh api` read below (`eval "$(…gh-env)" &&
   gh api …`: an export does not survive into the next Bash call).
"""


class RuleParagraphMarkupAndNearCopies(unittest.TestCase):
    def test_each_list_item_is_its_own_paragraph(self):
        item = "- " + RULE
        files = {"a.md": "- short one\n" + item + "\n- another short one\n", "b.md": "- first\n" + item + "\n"}
        self.assertEqual(len(kit_verify.duplicated_rule_paragraphs(files)), 1)

    def test_markup_does_not_hide_a_copy(self):
        marked = RULE.replace("A runner", "**A runner**").replace("git show", "`git show`").replace("CI log", "[CI log](x.md)")
        self.assertEqual(len(kit_verify.duplicated_rule_paragraphs({"a.md": RULE + "\n", "b.md": marked + "\n"})), 1)

    def test_a_script_header_comment_is_scanned_but_its_code_comments_are_not(self):
        header = "#!/usr/bin/env bash\n# " + RULE + "\nset -u\n# " + RULE.replace("runner", "agent") + "\n"
        errs = kit_verify.duplicated_rule_paragraphs({"agents/a.md": RULE + "\n", "skills/s/scripts/x.sh": header})
        self.assertEqual(len(errs), 1, errs)
        errs = kit_verify.duplicated_rule_paragraphs({"agents/a.md": RULE.replace("runner", "agent") + "\n", "skills/s/scripts/x.sh": header})
        self.assertEqual(errs, [])

    def test_the_real_base_gh_env_pair_is_flagged_as_a_near_copy_warning_not_an_error(self):
        files = {"agents/review-runner.md": BASE_RUNNER, "agents/auto-runner.md": BASE_AUTO}
        self.assertEqual(kit_verify.duplicated_rule_paragraphs(files), [])
        warns = kit_verify.near_duplicate_paragraphs(files)
        self.assertEqual(len(warns), 1, warns)
        self.assertIn("near copy", warns[0])

    def test_an_unrelated_pair_is_not_a_near_copy(self):
        other = ("Close the ticket only after the pull request is merged and the tracker shows the linked issue as done, then "
                 "write the one line summary with the merge commit so a later reader finds the change from the ticket alone.")
        self.assertEqual(kit_verify.near_duplicate_paragraphs({"a.md": RULE + "\n", "b.md": other + "\n"}), [])

    def test_an_allow_entry_names_a_file_and_the_paragraph_start_and_carries_a_reason(self):
        for (f, words), reason in kit_verify.RULE_PARA_ALLOW.items():
            self.assertTrue(f and words and len(reason.split()) >= 5, (f, words))
        (f, words), = kit_verify.RULE_PARA_ALLOW
        self.assertTrue(kit_verify._allowed(f, words + " and more"))
        self.assertFalse(kit_verify._allowed(f, "another paragraph"))


class FooterSurfaces(unittest.TestCase):
    """DW-3 of #807: WORKSPACE.md's footer rule and session-register name the same surfaces in the same words."""
    RULE = "- No AI attribution anywhere; every PR body and PR comment on your own PRs ends with\n  `kit_profile.py footer` only.\n"
    SKILL = FM + "The footer line. It is the last line of every PR body and PR\ncomment on your own PRs (`pr-open`, `pr-watch`).\n"

    def run_on(self, workspace: str, skill: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            kit = Path(tmp)
            (kit / "WORKSPACE.md").write_text(workspace, encoding="utf-8")
            (kit / kit_verify.FOOTER_SKILL).parent.mkdir(parents=True)
            (kit / kit_verify.FOOTER_SKILL).write_text(skill, encoding="utf-8")
            errors: list[str] = []
            kit_verify.check_footer_surfaces(errors, kit)
            return errors

    def test_the_kits_own_files_name_the_same_surfaces(self):
        errors: list[str] = []
        kit_verify.check_footer_surfaces(errors)
        self.assertEqual(errors, [])
        ws = kit_verify.footer_surfaces((kit_verify.KIT / "WORKSPACE.md").read_text(encoding="utf-8"),
                                        kit_verify.FOOTER_RULE_SURFACES)
        self.assertEqual(ws, "every PR body and PR comment on your own PRs")

    def test_same_words_across_a_line_break_pass(self):
        self.assertEqual(self.run_on(self.RULE, self.SKILL), [])

    def test_a_different_scope_fails(self):
        errors = self.run_on("- No AI attribution anywhere; own PRs/comments end with `kit_profile.py footer` only.\n", self.SKILL)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("'own PRs/comments'", errors[0])
        self.assertIn("'every PR body and PR comment on your own PRs'", errors[0])

    def test_a_missing_sentence_is_a_finding(self):
        self.assertEqual(len(self.run_on("- No AI attribution anywhere.\n", self.SKILL)), 1)
        errors = self.run_on(self.RULE, FM + "The footer is printed by the hook.\n")
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(kit_verify.FOOTER_SKILL, errors[0])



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

    def test_a_failing_gh_env_exits_3_and_never_runs_gh(self):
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
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertNotIn("args=", r.stdout)
            self.assertIn("gh-env failed (exit 5)", r.stderr)


    def kit_with_gh_env(self, parent: Path, export_line: str) -> Path:
        kit = parent / "kit"
        (kit / "bin").mkdir(parents=True)
        (kit / "context-db" / "bin").mkdir(parents=True)
        (kit / "bin" / "kgh").write_text(self.KGH.read_text())
        (kit / "bin" / "kgh").chmod(0o755)
        (kit / "context-db" / "bin" / "kit_profile.py").write_text(f"print({export_line!r})\n")
        return kit

    def echo_gh(self, d: Path) -> Path:
        gh = d / "gh"
        gh.write_text('#!/bin/sh\nprintf "token=%s\\n" "$GH_TOKEN"\n')
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        return d

    def test_the_placeholder_from_gh_env_reaches_gh(self):
        # the property the wrapper exists for: an export gh-env prints is in gh's environment (the mutation `eval` -> `:` fails here)
        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            kit = self.kit_with_gh_env(dp, "export GH_TOKEN='ph x'\"'\"'y'")
            (dp / "ghbin").mkdir()
            env = {k: v for k, v in os.environ.items() if k not in ("XDG_RUNTIME_DIR", "GH_TOKEN")}
            env["PATH"] = os.pathsep.join([str(self.echo_gh(dp / "ghbin")), "/usr/bin", "/bin"])
            r = subprocess.run([str(kit / "bin" / "kgh"), "api", "user"], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip(), "token=ph x'y")

    def test_nothing_exported_leaves_gh_unprefixed(self):
        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            kit = self.kit_with_gh_env(dp, "")
            (dp / "ghbin").mkdir()
            env = {k: v for k, v in os.environ.items() if k not in ("XDG_RUNTIME_DIR", "GH_TOKEN")}
            env["PATH"] = os.pathsep.join([str(self.echo_gh(dp / "ghbin")), "/usr/bin", "/bin"])
            r = subprocess.run([str(kit / "bin" / "kgh"), "api", "user"], capture_output=True, text=True, env=env)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "token="), r.stderr)

    def test_a_symlink_on_path_still_finds_the_kit(self):
        with tempfile.TemporaryDirectory() as d:
            dp = Path(d).resolve()
            kit = self.kit_with_gh_env(dp, "export GH_TOKEN=viaLink")
            (dp / "ghbin").mkdir()
            (dp / "linkbin").mkdir()
            (dp / "linkbin" / "kgh").symlink_to(os.path.relpath(kit / "bin" / "kgh", dp / "linkbin"))
            env = {k: v for k, v in os.environ.items() if k not in ("XDG_RUNTIME_DIR", "GH_TOKEN")}
            env["PATH"] = os.pathsep.join([str(self.echo_gh(dp / "ghbin")), str(dp / "linkbin"), "/usr/bin", "/bin"])
            r = subprocess.run(["kgh", "api", "user"], capture_output=True, text=True, env=env)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "token=viaLink"), r.stderr)

if __name__ == "__main__":
    unittest.main()
