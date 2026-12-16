"""Repo-level skills at SessionStart: `kit_profile.link_repo_skills` links each
`<workspace>/<repo>/.claude/skills/<skill>/` (with a `SKILL.md`, depth 1) of the repos that the env store's
`skills.link_repos` names as `<workspace>/.claude/skills/<skill>`, so a session started at the workspace root sees it
before it touches a file in that repo. A repo that is not named is never linked, and links into one are removed with one
line for the session that holds the command naming the repo; the next start is silent. A skill dir that holds a
`.claude-plugin` is never linked, a malformed setting is one note and never an error. A taken name (a real dir or a link
elsewhere) is skipped with one line; a real skill dir and a link that points anywhere else are never touched; a second
run changes nothing and prints nothing; a clone install (where `.claude` is the kit checkout) is left alone.
hooks/hooks.json's SessionStart command calls it through `kit_profile.py link-repo-skills`. Every test works in a
throw-away workspace. Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
BIN = HERE.parent / "bin"
sys.path.insert(0, str(BIN))
import kit_profile  # noqa: E402
import kit_verify  # noqa: E402

CMD = json.loads((KIT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["SessionStart"][0]["hooks"][0]["command"]
RUN_THIS = "run this with only the repos they trust in the list: "  # what precedes the command in the session's line


def load_kit_health():
    spec = importlib.util.spec_from_file_location("kit_health_under_test", KIT / "skills" / "kit-health" / "kit-health.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def make_skill(root: Path, repo: str, name: str, body: bool = True) -> Path:
    d = root / repo / ".claude" / "skills" / name
    d.mkdir(parents=True)
    if body:
        (d / "SKILL.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")
    return d


class Fixture(unittest.TestCase):
    """Two repos (`alpha`: two skills, `beta`: one), both named in the store; a clash (`shared` exists as a real dir in
    the workspace's own `.claude/skills/`), a stale link (`gone`, whose repo skill lost its SKILL.md) and a foreign link
    that must stay."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve() / "ws"
        self.store = self.ws / ".context"
        self.config = self.store / "reference" / "env" / "config.json"
        self.config.parent.mkdir(parents=True)
        # the store the step reads is the workspace's, not the blank one the suite runs on
        patched = mock.patch.dict(os.environ, {"CONTEXT_ROOT": str(self.store)})
        patched.start()
        self.addCleanup(patched.stop)
        self.name_repos("alpha", "beta")
        self.dst = self.ws / ".claude" / "skills"
        self.dst.mkdir(parents=True)
        self.crafting = make_skill(self.ws, "alpha", "crafting")
        self.shared_alpha = make_skill(self.ws, "alpha", "shared")
        self.stash = make_skill(self.ws, "beta", "stash")
        (self.dst / "shared").mkdir()  # the workspace's own skill: a real dir
        (self.dst / "shared" / "SKILL.md").write_text("own\n", encoding="utf-8")
        gone = make_skill(self.ws, "beta", "gone")
        (self.dst / "gone").symlink_to(gone)
        (gone / "SKILL.md").unlink()  # the link is now stale
        self.elsewhere = Path(self._tmp.name) / "elsewhere"
        self.elsewhere.mkdir()
        (self.dst / "foreign").symlink_to(self.elsewhere)  # points outside any repo: never pruned

    def name_repos(self, *repos: str) -> None:
        self.set_skills({"link_repos": list(repos)})

    def set_skills(self, value: object) -> None:
        self.config.write_text(json.dumps({"environment": "ci", "skills": value}), encoding="utf-8")

    def links(self) -> dict[str, str]:
        """The symlinks the workspace's `.claude/skills` holds, as `{name: target}`."""
        return {p.name: os.readlink(p) for p in self.dst.iterdir() if p.is_symlink()}

    def drop_the_clash(self) -> None:
        shutil.rmtree(self.dst / "shared")


class LinkRepoSkills(Fixture):
    def test_links_the_skills_and_reports_the_clash(self):
        said, notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual(os.readlink(self.dst / "crafting"), str(self.crafting))
        self.assertEqual(os.readlink(self.dst / "stash"), str(self.stash))
        self.assertEqual(said, "")
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("shared in alpha not linked", notes[0])

    def test_a_real_skill_dir_is_never_touched(self):
        kit_profile.link_repo_skills(self.ws)
        own = self.dst / "shared"
        self.assertFalse(own.is_symlink())
        self.assertEqual((own / "SKILL.md").read_text(encoding="utf-8"), "own\n")

    def test_prunes_only_a_stale_repo_skill_link(self):
        said, _notes = kit_profile.link_repo_skills(self.ws)
        self.assertFalse((self.dst / "gone").is_symlink())  # its SKILL.md is gone
        self.assertEqual(said, "")  # its repo is named: nothing to tell the user
        self.assertTrue((self.dst / "foreign").is_symlink())  # not a repo skill link: kept
        self.assertTrue(self.elsewhere.is_dir())

    def test_a_link_to_a_live_repo_skill_that_was_renamed_is_kept(self):
        (self.dst / "renamed").symlink_to(self.stash)  # still has its SKILL.md
        kit_profile.link_repo_skills(self.ws)
        self.assertTrue((self.dst / "renamed").is_symlink())

    def test_second_run_changes_nothing_and_is_silent_apart_from_the_clash(self):
        kit_profile.link_repo_skills(self.ws)
        before = self.links()
        said, notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual(self.links(), before)
        self.assertEqual((said, len(notes)), ("", 1))  # only the standing clash, never a "linked" line

    def test_no_clash_and_nothing_to_do_is_fully_silent(self):
        for name in self.links():
            (self.dst / name).unlink()
        self.drop_the_clash()
        self.name_repos("alpha", "beta", "gamma")
        make_skill(self.ws, "gamma", "extra")
        self.assertEqual(kit_profile.link_repo_skills(self.ws), ("", []))
        self.assertEqual(kit_profile.link_repo_skills(self.ws), ("", []))
        self.assertEqual(sorted(self.links()), ["crafting", "extra", "shared", "stash"])

    def test_a_taken_name_that_is_a_link_elsewhere_is_skipped(self):
        (self.dst / "stash").symlink_to(self.elsewhere)
        _said, notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual(os.readlink(self.dst / "stash"), str(self.elsewhere))
        self.assertTrue(any("stash in beta not linked" in n for n in notes), notes)

    def test_the_first_named_repo_in_sorted_order_wins_a_clash(self):
        self.drop_the_clash()
        make_skill(self.ws, "beta", "shared")
        self.name_repos("beta", "alpha")  # the order of the setting does not decide
        _said, notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual(os.readlink(self.dst / "shared"), str(self.shared_alpha))
        self.assertEqual(notes, ["repo skills: shared in beta not linked - the name is taken in .claude/skills"])

    def test_depth_one_only(self):
        wt = self.ws / "alpha" / ".claude" / "worktrees" / "wt1" / ".claude" / "skills" / "deep"
        wt.mkdir(parents=True)
        (wt / "SKILL.md").write_text("x\n", encoding="utf-8")
        hidden = make_skill(self.ws, ".worktrees", "hidden")
        nested = self.ws / "alpha" / "sub" / ".claude" / "skills" / "nested"
        nested.mkdir(parents=True)
        (nested / "SKILL.md").write_text("x\n", encoding="utf-8")
        kit_profile.link_repo_skills(self.ws)
        for n in ("deep", "hidden", "nested"):
            self.assertFalse((self.dst / n).is_symlink(), n)
        self.assertTrue(hidden.is_dir())

    def test_a_dir_without_skill_md_is_not_linked(self):
        make_skill(self.ws, "beta", "empty", body=False)
        kit_profile.link_repo_skills(self.ws)
        self.assertFalse((self.dst / "empty").is_symlink())

    def test_creates_the_skills_dir_only_when_there_is_something_to_link(self):
        bare = self.ws.parent / "bare"
        (bare / "repo").mkdir(parents=True)
        self.name_repos("repo")
        self.assertEqual(kit_profile.link_repo_skills(bare), ("", []))
        self.assertFalse((bare / ".claude").exists())
        make_skill(bare, "repo", "one")
        self.assertEqual(kit_profile.link_repo_skills(bare), ("", []))
        self.assertTrue((bare / ".claude" / "skills" / "one").is_symlink())

    def test_a_clone_install_is_left_alone(self):
        (self.ws / ".claude" / "WORKSPACE.md").write_text("rules\n", encoding="utf-8")  # `.claude` is the kit checkout
        self.name_repos()
        self.assertEqual(kit_profile.link_repo_skills(self.ws), ("", []))
        self.assertFalse((self.dst / "crafting").exists())
        self.assertTrue((self.dst / "gone").is_symlink())  # nothing pruned either


class OnlyNamedRepos(Fixture):
    """The setting decides: the skills of a repo it names are linked, those of any other repo never are."""

    def test_an_unnamed_repo_is_never_linked(self):
        make_skill(self.ws, "gamma", "extra")
        said, notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual(sorted(self.links()), ["crafting", "foreign", "stash"])
        self.assertEqual(said, "")  # nothing was removed, so the session is told nothing
        self.assertFalse(any("gamma" in n or "extra" in n for n in notes), notes)

    def test_an_absent_or_empty_setting_links_nothing(self):
        for what in ("no store", "no key", None, {}, {"link_repos": None}, {"link_repos": []}):
            with self.subTest(setting=what):
                if what == "no store":
                    self.config.unlink()
                elif what == "no key":
                    self.config.write_text('{"environment": "ci"}', encoding="utf-8")
                else:
                    self.set_skills(what)
                self.assertEqual(kit_profile.named_repos(self.ws), ([], ""))
                self.assertEqual(kit_profile.link_repo_skills(self.ws)[1], [])
                self.assertEqual(sorted(self.links()), ["foreign"])

    def test_a_repo_is_linked_once_it_is_named(self):
        self.name_repos()
        extra = make_skill(self.ws, "gamma", "extra")
        kit_profile.link_repo_skills(self.ws)
        self.assertNotIn("extra", self.links())
        self.name_repos("gamma")
        self.assertEqual(kit_profile.link_repo_skills(self.ws), ("", []))
        self.assertEqual(self.links()["extra"], str(extra))

    def test_links_into_an_unnamed_repo_are_removed_and_said_once(self):
        self.drop_the_clash()
        kit_profile.link_repo_skills(self.ws)
        self.assertEqual(sorted(self.links()), ["crafting", "foreign", "shared", "stash"])
        self.name_repos("beta")
        said, notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual(sorted(self.links()), ["foreign", "stash"])
        self.assertEqual(notes, [])
        self.assertEqual(len(said.splitlines()), 1, said)
        self.assertTrue(said.startswith("ai-baton: removed 2 skill link(s) into alpha: "), said)
        self.assertIn("only when the user names the repo in skills.link_repos", said)
        # the command sets the whole list, so it holds the repo that is named already too
        self.assertTrue(said.endswith("""config-set skills.link_repos '["beta", "alpha"]'"""), said)
        self.assertEqual(kit_profile.link_repo_skills(self.ws), ("", []))  # nothing left to remove, nothing to say

    def test_the_troubleshooting_page_quotes_the_real_line(self):
        kit_profile.link_repo_skills(self.ws)
        self.name_repos("beta")
        said, _notes = kit_profile.link_repo_skills(self.ws)
        why = said.split(" into alpha: ", 1)[1].split(". Tell the user", 1)[0]
        page = " ".join((KIT / "docs" / "troubleshooting.md").read_text(encoding="utf-8").split())
        self.assertIn(f"`ai-baton: removed <n> skill link(s) into <repos>: {why}`", page)

    def test_every_repo_that_lost_links_is_in_the_one_line(self):
        self.drop_the_clash()
        kit_profile.link_repo_skills(self.ws)
        self.name_repos()
        said, _notes = kit_profile.link_repo_skills(self.ws)
        self.assertTrue(said.startswith("ai-baton: removed 3 skill link(s) into alpha, beta: "), said)
        self.assertEqual(sorted(self.links()), ["foreign"])

    def test_a_real_folder_and_a_foreign_link_survive_with_no_repo_named(self):
        self.name_repos()
        (self.dst / "whole-dir").symlink_to(self.ws / "alpha" / ".claude" / "skills")  # not a skill dir of the repo
        (self.dst / "sibling").symlink_to(self.dst / "shared")  # the workspace's own skill under a second name
        (self.dst / "a-file").write_text("x\n", encoding="utf-8")
        kit_profile.link_repo_skills(self.ws)
        self.assertEqual(sorted(self.links()), ["foreign", "sibling", "whole-dir"])
        self.assertEqual((self.dst / "shared" / "SKILL.md").read_text(encoding="utf-8"), "own\n")
        self.assertTrue((self.dst / "a-file").is_file())

    def test_a_link_into_a_dot_directory_is_not_the_steps_to_remove(self):
        shared = make_skill(self.ws, ".shared", "mine")  # never linked by the step, and no name the setting takes
        (self.dst / "mine").symlink_to(shared)
        self.name_repos()
        kit_profile.link_repo_skills(self.ws)
        self.assertIn("mine", self.links())

    def test_a_dangling_link_goes_without_a_word(self):
        self.drop_the_clash()
        kit_profile.link_repo_skills(self.ws)
        shutil.rmtree(self.ws / "alpha")  # the checkout is gone: no skill is lost with its links
        self.name_repos("beta")
        self.assertEqual(kit_profile.link_repo_skills(self.ws), ("", []))
        self.assertEqual(sorted(self.links()), ["foreign", "stash"])

    def test_a_relative_link_into_an_unnamed_repo_counts_too(self):
        self.name_repos("beta")
        (self.dst / "by-hand").symlink_to(Path("..", "..", "alpha", ".claude", "skills", "crafting"))
        said, _notes = kit_profile.link_repo_skills(self.ws)
        self.assertNotIn("by-hand", self.links())
        self.assertIn("removed 1 skill link(s) into alpha", said)

    def test_links_made_before_the_workspace_moved_behind_a_symlink_are_known(self):
        self.drop_the_clash()
        kit_profile.link_repo_skills(self.ws)
        moved = self.ws.parent / "moved"
        self.ws.rename(moved)
        self.ws.symlink_to(moved)  # the old spelling, which the links hold, still works
        os.environ["CONTEXT_ROOT"] = str(moved / ".context")
        before = sorted(os.listdir(moved / ".claude" / "skills"))
        self.assertEqual(kit_profile.link_repo_skills(moved), ("", []))  # still links to named repos, not taken names
        self.assertEqual(sorted(os.listdir(moved / ".claude" / "skills")), before)
        self.name_repos("beta")
        said, _notes = kit_profile.link_repo_skills(moved)
        self.assertIn("removed 2 skill link(s) into alpha", said)
        self.assertEqual(sorted(os.listdir(moved / ".claude" / "skills")), ["foreign", "stash"])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root may delete in a read-only directory")
    def test_a_link_that_cannot_be_removed_is_a_note_each_time_and_no_claim(self):
        self.drop_the_clash()
        kit_profile.link_repo_skills(self.ws)
        self.name_repos("beta")
        self.dst.chmod(0o555)
        self.addCleanup(self.dst.chmod, 0o755)
        said, notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual(said, "")  # nothing was removed
        self.assertEqual([n.split(":")[1].strip() for n in notes],
                         ["cannot remove the link crafting", "cannot remove the link shared"], notes)
        self.assertIn("crafting", self.links())

    def test_the_line_never_costs_the_session_its_rules(self):
        # Claude Code puts an output of more than 10,000 characters aside, and this line shares one with WORKSPACE.md
        self.assertLess(kit_verify.ALWAYS_ON_BUDGET["WORKSPACE.md"] + kit_profile.RESOLVED_PROFILE_BUDGET
                        + kit_profile.REMOVED_LINKS_BUDGET, 10_000)
        many = [f"a-repo-with-a-long-name-{n:02}" for n in range(40)]
        for repo in many:
            (self.dst / repo).symlink_to(make_skill(self.ws, repo, repo))
        said, _notes = kit_profile.link_repo_skills(self.ws)
        self.assertLessEqual(len(said), kit_profile.REMOVED_LINKS_BUDGET)
        self.assertEqual(len(said.splitlines()), 1)
        self.assertTrue(said.startswith("ai-baton: removed 40 skill link(s) into 40 repos: a cloned repo's skills"), said)
        self.assertIn("/kit-health lists the repos and prints the command", said)
        kh = load_kit_health()
        r = kh.Report()
        kh.repo_skills_wiring(r, self.ws)
        self.assertIn(json.dumps(["alpha", "beta", *many]), "\n".join(r.lines))  # which it does

    def test_a_long_problem_is_cut_in_the_line(self):
        self.drop_the_clash()
        kit_profile.link_repo_skills(self.ws)
        self.set_skills({"link_repos": [f"acme/repo-{n}" for n in range(200)]})
        said, notes = kit_profile.link_repo_skills(self.ws)
        self.assertLessEqual(len(said), kit_profile.REMOVED_LINKS_BUDGET)
        self.assertIn('ignored as it is: skills.link_repos holds "acme/repo-0"', said)
        self.assertIn('"acme/repo-199"', notes[0])  # the log names every one

    def test_a_folder_name_never_breaks_the_line(self):
        odd = "odd\nrepo `x` $(id)"
        (self.dst / "odd").symlink_to(make_skill(self.ws, odd, "odd"))
        said, _notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual(len(said.splitlines()), 1, said)
        self.assertIn('into "odd\\nrepo `x` $(id)": ', said)
        self.assertNotIn("odd", said.split("config-set", 1)[1])  # no name the setting takes: never in the command


class PluginFolders(Fixture):
    """A skill dir that holds a `.claude-plugin` is not linked, in a named repo either."""

    def setUp(self):
        super().setUp()
        self.drop_the_clash()

    def test_it_is_never_linked_and_one_note_says_so(self):
        for kind in ("dir", "empty dir", "link", "file"):
            with self.subTest(kind=kind):
                packed = make_skill(self.ws, "beta", "packed")
                marker = packed / ".claude-plugin"
                if kind == "file":
                    marker.write_text("{}\n", encoding="utf-8")
                elif kind == "link":
                    marker.symlink_to(self.elsewhere)
                else:
                    marker.mkdir()
                    if kind == "dir":
                        (marker / "plugin.json").write_text('{"name": "packed"}\n', encoding="utf-8")
                said, notes = kit_profile.link_repo_skills(self.ws)
                self.assertNotIn("packed", self.links())
                self.assertIn("stash", self.links())  # the repo's other skill is linked as before
                self.assertEqual((said, notes), ("", ["repo skills: packed in beta is never linked - it holds a "
                                                      ".claude-plugin directory"]))
                shutil.rmtree(packed)

    def test_an_existing_link_goes_when_its_skill_dir_gains_one(self):
        kit_profile.link_repo_skills(self.ws)
        self.assertIn("stash", self.links())
        (self.stash / ".claude-plugin").mkdir()
        said, notes = kit_profile.link_repo_skills(self.ws)
        self.assertNotIn("stash", self.links())
        self.assertEqual(said, "")  # the repo is named: the log says why the skill is not there
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("stash in beta is never linked", notes[0])
        self.assertTrue(self.stash.is_dir())  # the repo itself is never changed

    def test_in_an_unnamed_repo_the_link_goes_as_any_other(self):
        kit_profile.link_repo_skills(self.ws)
        (self.stash / ".claude-plugin").mkdir()
        self.name_repos("alpha")
        said, notes = kit_profile.link_repo_skills(self.ws)
        self.assertNotIn("stash", self.links())
        self.assertIn("removed 1 skill link(s) into beta", said)
        self.assertEqual(notes, [])


class MalformedSetting(Fixture):
    """A malformed value is ignored with one note that names it; the rest of the list still counts."""

    def setUp(self):
        super().setUp()
        self.drop_the_clash()

    def test_an_entry_that_is_no_folder_name_is_ignored_and_named(self):
        for bad in ("a/b", "..", ".", "/abs", "../beta", "alpha/", ".hidden", "", "a\nb", "a\u0000b", "\ud800", 5, None, True,
                    ["alpha"], {"alpha": 1}):
            with self.subTest(entry=bad):
                self.set_skills({"link_repos": [bad, "beta"]})
                names, problem = kit_profile.named_repos(self.ws)
                self.assertEqual(names, ["beta"])
                self.assertIn(json.dumps(bad), problem)
                _said, notes = kit_profile.link_repo_skills(self.ws)
                self.assertEqual(notes, [f"repo skills: ignored in the env store: {problem}"])
                self.assertEqual(len(notes[0].splitlines()), 1)
                self.assertEqual(sorted(self.links()), ["foreign", "stash"])

    def test_several_bad_entries_are_still_one_note(self):
        self.set_skills({"link_repos": ["a/b", "alpha", ".git", "alpha"]})
        names, problem = kit_profile.named_repos(self.ws)
        self.assertEqual(names, ["alpha"])
        self.assertIn('holds "a/b", ".git": ', problem)
        self.assertEqual(len(kit_profile.link_repo_skills(self.ws)[1]), 1)

    def test_a_value_of_the_wrong_type_names_no_repo(self):
        for value in ("alpha", {"alpha": True}, 1, True):
            with self.subTest(link_repos=value):
                self.set_skills({"link_repos": value})
                self.assertIn(json.dumps(value), kit_profile.named_repos(self.ws)[1])
                self.assertEqual(len(kit_profile.link_repo_skills(self.ws)[1]), 1)
                self.assertEqual(sorted(self.links()), ["foreign"])
        for value in ("alpha", ["alpha"], 1):
            with self.subTest(skills=value):
                self.set_skills(value)
                names, problem = kit_profile.named_repos(self.ws)
                self.assertEqual(names, [])
                self.assertIn("not an object", problem)

    def test_a_long_value_is_cut_in_the_note(self):
        self.set_skills({"link_repos": "x" * 5000})
        self.assertLess(len(kit_profile.named_repos(self.ws)[1]), 200)

    def test_a_store_that_cannot_be_read_names_no_repo_and_says_why(self):
        kit_profile.link_repo_skills(self.ws)
        for text in (b'{"skills": {"link_repos": ["alpha"]}', b"\xff\xfe", b"[]", b'"alpha"'):
            with self.subTest(text=text):
                self.config.write_bytes(text)
                names, problem = kit_profile.named_repos(self.ws)
                self.assertEqual(names, [])
                self.assertIn(str(self.config), problem)
        said, notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual(sorted(self.links()), ["foreign"])  # what cannot be read names nothing
        self.assertIn(f"ignored as it is: {self.config}", said)  # and the line does not blame the user's choice
        self.assertEqual(len(notes), 1, notes)


class WhichStore(Fixture):
    def test_a_session_started_in_a_repo_with_its_own_context_dir_reads_the_workspaces_store(self):
        (self.ws / "beta" / ".context").mkdir()
        del os.environ["CONTEXT_ROOT"]
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.ws / "beta")}):
            self.assertEqual(kit_profile.named_repos(self.ws), (["alpha", "beta"], ""))
            # there kb.py would find the repo's own .context/, so the command names the store it means
            self.assertTrue(kit_profile.name_repos_command(self.ws, ["alpha"]).startswith(f"CONTEXT_ROOT={self.store} "))

    def test_the_documented_command_names_no_store_where_kb_py_finds_it(self):
        self.assertEqual(kit_profile.name_repos_command(self.ws, ["alpha"]),
                         """python3 $BATON/context-db/bin/kb.py config-set skills.link_repos '["alpha"]'""")


class UnlinkedRepoSkills(Fixture):
    def test_names_the_clash_and_the_not_yet_linked(self):
        (make_skill(self.ws, "beta", "packed") / ".claude-plugin").mkdir()
        got = {n: (repo, why) for n, repo, why in kit_profile.unlinked_repo_skills(self.ws, ["alpha", "beta"])}
        self.assertEqual(got, {"shared": ("alpha", "taken"), "crafting": ("alpha", "missing"), "stash": ("beta", "missing"),
                               "packed": ("beta", "plugin")})

    def test_only_the_clash_remains_after_linking(self):
        kit_profile.link_repo_skills(self.ws)
        self.assertEqual(kit_profile.unlinked_repo_skills(self.ws, ["alpha", "beta"]), [("shared", "alpha", "taken")])

    def test_a_repo_that_is_not_named_is_counted_apart(self):
        (make_skill(self.ws, "beta", "packed") / ".claude-plugin").mkdir()
        self.assertEqual(kit_profile.unlinked_repo_skills(self.ws, []), [])
        self.assertEqual(kit_profile.unnamed_skill_repos(self.ws, []), {"alpha": 2, "beta": 1})  # what naming it would link
        self.assertEqual(kit_profile.unnamed_skill_repos(self.ws, ["alpha"]), {"beta": 1})


class SymlinkedWorkspace(Fixture):
    """The hook links from the resolved workspace path, while a caller (kit-health) may hold the workspace as a
    symlinked spelling: both must agree that a linked skill is linked."""

    def setUp(self):
        super().setUp()
        self.alias = self.ws.parent / "alias"
        self.alias.symlink_to(self.ws)

    def test_nothing_linked_is_reported_unlinked_through_a_symlinked_root(self):
        kit_profile.link_repo_skills(self.alias)
        self.assertEqual(kit_profile.unlinked_repo_skills(self.alias, ["alpha", "beta"]), [("shared", "alpha", "taken")])
        self.assertEqual(kit_profile.link_repo_skills(self.alias), kit_profile.link_repo_skills(self.ws))

    def test_kit_health_sees_the_links_through_a_symlinked_root(self):
        self.drop_the_clash()
        kit_profile.link_repo_skills(self.ws)
        self.assertEqual(kit_profile.unlinked_repo_skills(self.alias, ["alpha", "beta"]), [])
        kh = load_kit_health()
        r = kh.Report()
        kh.repo_skills_wiring(r, self.alias)
        self.assertEqual((r.counts[kh.ERR], r.counts[kh.WARN], r.counts[kh.OK]), (0, 0, 1), "\n".join(r.lines))

    def test_a_stale_link_is_pruned_through_a_symlinked_root(self):
        kit_profile.link_repo_skills(self.alias)
        self.assertFalse((self.dst / "gone").is_symlink())


class SessionStartHook(Fixture):
    """hooks/hooks.json's first SessionStart command, run the way Claude Code runs it."""

    def setUp(self):
        super().setUp()
        self.log = self.ws.parent / "scratch" / "hooks.log"

    def run_hook(self, **env: str) -> subprocess.CompletedProcess:
        base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "WORKSPACE_"))}
        return subprocess.run(["sh", "-c", CMD], capture_output=True, text=True,
                              env={**base, "CLAUDE_PLUGIN_ROOT": str(KIT), "CONTEXT_ROOT": str(self.store),
                                   "KIT_SCRATCH": str(self.log.parent), **env})

    def start(self) -> list[str]:
        """One session start at the workspace root: exit 0, and the kit's own lines in the session's context."""
        r = self.run_hook(CLAUDE_PROJECT_DIR=str(self.ws))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return [line for line in r.stdout.splitlines() if line.startswith("ai-baton:") or "repo skills" in line]

    def logged(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    def test_the_hook_links_the_skills_and_prints_nothing_to_the_session(self):
        self.assertEqual(self.start(), [])  # stdout is the session's context
        self.assertEqual(os.readlink(self.dst / "crafting"), str(self.crafting))
        self.assertEqual(os.readlink(self.dst / "stash"), str(self.stash))
        self.assertIn("shared in alpha not linked", self.logged())

    def test_removed_links_are_one_line_in_the_session_and_the_next_start_is_silent(self):
        self.start()
        self.name_repos("beta")
        said = self.start()
        self.assertEqual(len(said), 1, said)
        self.assertIn("removed 1 skill link(s) into alpha", said[0])
        self.assertIn("config-set skills.link_repos", said[0])
        self.assertEqual(sorted(self.links()), ["foreign", "stash"])
        self.assertEqual(self.start(), [])

    def test_the_printed_command_names_the_repos_from_any_directory(self):
        self.drop_the_clash()
        self.start()
        self.name_repos("beta")
        [said] = self.start()
        command = said.split(RUN_THIS, 1)[1]
        self.assertIn(str(BIN / "kb.py"), command)
        # run as it is printed, by a shell that knows neither the session's variables nor the workspace: were the store
        # not in the command, it would go to the suite's throw-away one and the check below would miss it
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "WORKSPACE_")) and k != "BATON"}
        r = subprocess.run(["sh", "-c", command], capture_output=True, text=True, cwd=self.elsewhere,
                           env={**env, "CONTEXT_ROOT": str(self.elsewhere / ".context")})
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(os.listdir(self.elsewhere), [])
        self.assertEqual(kit_profile.named_repos(self.ws), (["beta", "alpha"], ""))
        self.assertEqual(self.start(), [])
        self.assertEqual(sorted(self.links()), ["crafting", "foreign", "shared", "stash"])

    def test_the_printed_command_carries_any_legal_folder_name(self):
        odd = "it's $(id) `x` \"q\" gr\u00f6\u00dfe\u3000-n"
        link = make_skill(self.ws, odd, "odd")
        (self.dst / "odd").symlink_to(link)
        [said] = self.start()
        self.assertNotIn("odd", self.links())
        r = subprocess.run(["sh", "-c", said.split(RUN_THIS, 1)[1]], capture_output=True, text=True, cwd=self.elsewhere)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(kit_profile.named_repos(self.ws), (["alpha", "beta", odd], ""))
        self.assertEqual(self.start(), [])
        self.assertEqual(self.links()["odd"], str(link))

    def test_the_hook_never_writes_the_setting(self):
        for setting in ({"link_repos": []}, {"link_repos": "alpha"}, {"link_repos": ["beta", "../x"]}):
            with self.subTest(setting=setting):
                self.set_skills(setting)
                before = self.config.read_bytes()
                self.start()
                self.assertEqual(self.config.read_bytes(), before)

    def test_a_malformed_setting_or_store_never_breaks_the_start(self):
        (self.dst / "gone").unlink()  # so that no start has a link to remove, and stdout stays empty
        for text in ('{"skills": {"link_repos": "alpha"}}', '{"skills": ["alpha"]}', '{"skills": {"link_repos": ["../x"]}}',
                     "{not json"):
            with self.subTest(text=text):
                self.log.unlink(missing_ok=True)
                self.config.write_text(text, encoding="utf-8")
                self.assertEqual(self.start(), [])
                notes = [line for line in self.logged().splitlines() if line.startswith("repo skills: ")]
                self.assertEqual(len(notes), 1, self.logged())
                self.assertIn("ignored in the env store", notes[0])
                self.assertEqual(sorted(self.links()), ["foreign"])

    def test_an_unexpected_failure_is_one_log_line_and_exit_0(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import kit_profile as k\n"
                "def boom(root): raise RuntimeError('no such luck')\n"
                "k.link_repo_skills = boom\n"
                "sys.exit(k.cli(['kit_profile.py', 'link-repo-skills']))")
        r = subprocess.run([sys.executable, "-c", code, str(BIN)], capture_output=True, text=True,
                           env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.ws)})
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertEqual(r.stderr, "repo skills: the session-start step failed: RuntimeError: no such luck\n")

    def test_a_session_started_inside_a_repo_links_into_the_workspace(self):
        r = self.run_hook(CLAUDE_PROJECT_DIR=str(self.ws / "beta"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.dst / "crafting").is_symlink())

    def test_outside_a_workspace_the_hook_links_nothing(self):
        elsewhere = Path(self._tmp.name) / "plain"
        make_skill(elsewhere, "alpha", "one")  # a name the store has: the folder is still no workspace
        r = self.run_hook(CLAUDE_PROJECT_DIR=str(elsewhere))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((elsewhere / ".claude").exists())


if __name__ == "__main__":
    unittest.main()
