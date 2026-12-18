"""Repo-level skills at SessionStart: `kit_profile.link_repo_skills` makes the skills of the repos that the env store's
`skills.link_repos` names (none by default) visible to a session at the workspace root. Each
`<workspace>/<repo>/.claude/skills/<skill>/` with a `SKILL.md` (depth 1) gets a folder `<workspace>/.claude/skills/<skill>/`
that holds one link per entry, without `hooks` and dot entries. What is linked from any other repo goes, with one line for
the person and the model. Nothing else there is touched and nothing is written through a symlink; a malformed setting is
one note in the log, never an error; a clone install (where `.claude` is the kit checkout) is left alone.
hooks/hooks.json's second SessionStart command calls it through `kit_profile.py link-repo-skills`. Every test works in a
throw-away workspace. Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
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

CMD = json.loads((KIT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["SessionStart"][0]["hooks"][1]["command"]
RELOAD = {"hookSpecificOutput": {"hookEventName": "SessionStart", "reloadSkills": True}}  # the hook's output with nothing to say
TAKEN = "not linked - .claude/skills holds something else under that name"
AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


def make_skill(root: Path, repo: str, name: str, *entries: str) -> Path:
    """A skill dir of `repo` with a SKILL.md and `entries`: a name with a slash is a file in a folder of the skill."""
    d = root / repo / ".claude" / "skills" / name
    for entry in ("SKILL.md", *entries):
        (d / entry).parent.mkdir(parents=True, exist_ok=True)
        (d / entry).write_text(f"{repo} {name}\n", encoding="utf-8")
    return d


class Fixture(unittest.TestCase):
    """Two repos, both named in the store (`alpha`: crafting, shared; `beta`: stash), in a workspace whose own
    `.claude/skills` holds a skill `shared` (a clash) and a link to a folder elsewhere."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.ws = self.tmp / "ws"
        self.store = self.ws / ".context"
        self.config = self.store / "reference" / "env" / "config.json"
        self.config.parent.mkdir(parents=True)
        # the store the step reads is the workspace's, not the blank one the suite runs on
        patched = mock.patch.dict(os.environ, {"CONTEXT_ROOT": str(self.store)})
        patched.start()
        self.addCleanup(patched.stop)
        self.name_repos("alpha", "beta")
        make_skill(self.ws, "alpha", "crafting", "notes.md", "scripts/go.sh")
        make_skill(self.ws, "alpha", "shared")
        self.stash = make_skill(self.ws, "beta", "stash")
        self.dst = self.ws / ".claude" / "skills"
        (self.dst / "shared").mkdir(parents=True)
        (self.dst / "shared" / "SKILL.md").write_text("own\n", encoding="utf-8")
        self.elsewhere = self.tmp / "elsewhere"
        self.elsewhere.mkdir()
        (self.dst / "foreign").symlink_to(self.elsewhere)

    def name_repos(self, *repos: str) -> None:
        self.set_skills({"link_repos": list(repos)})

    def set_skills(self, value: object) -> None:
        self.config.write_text(json.dumps({"environment": "ci", "skills": value}), encoding="utf-8")

    def linked(self) -> dict[str, str]:
        """`{name: repo}` of the skills a session at the workspace root sees from a repo."""
        real = {p.name: Path(os.path.realpath(p / "SKILL.md")) for p in sorted(self.dst.iterdir())}
        return {name: p.relative_to(self.ws).parts[0] for name, p in real.items()
                if p.is_file() and self.ws in p.parents and self.dst not in p.parents}

    def snapshot(self) -> dict[str, str]:
        return {str(p.relative_to(self.dst)): os.readlink(p) if p.is_symlink() else "" for p in sorted(self.dst.rglob("*"))}


class LinkRepoSkills(Fixture):
    def test_a_skill_is_a_folder_of_links_without_what_claude_code_loads_by_itself(self):
        make_skill(self.ws, "beta", "packed", "agents/a.md", "hooks/hooks.json", ".claude-plugin/plugin.json", ".mcp.json",
                   ".claude/skills/inner/SKILL.md")
        make_skill(self.ws, "beta", "upper", "Hooks/hooks.json")  # the same folder on a disk that ignores case
        output, notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual((output, notes), (RELOAD, [f"repo skills: shared in alpha {TAKEN}"]))
        self.assertEqual(self.linked(), {"crafting": "alpha", "packed": "beta", "stash": "beta", "upper": "beta"})
        self.assertFalse((self.dst / "crafting").is_symlink())
        self.assertEqual({p.name: os.readlink(p) for p in (self.dst / "crafting").iterdir()},
                         {e: f"../../../alpha/.claude/skills/crafting/{e}" for e in ("SKILL.md", "notes.md", "scripts")})
        self.assertEqual(sorted(os.listdir(self.dst / "packed")), ["SKILL.md", "agents"])
        self.assertEqual(os.listdir(self.dst / "upper"), ["SKILL.md"])

    def test_each_start_brings_the_links_up_to_date_and_is_silent_when_they_are(self):
        self.name_repos("beta")
        kit_profile.link_repo_skills(self.ws)
        (self.stash / "SKILL.md").replace(self.stash / "old.md")
        make_skill(self.ws, "beta", "stash", "new.md")
        self.assertEqual(kit_profile.link_repo_skills(self.ws), (RELOAD, []))
        self.assertEqual(sorted(os.listdir(self.dst / "stash")), ["SKILL.md", "new.md", "old.md"])
        (self.stash / "old.md").unlink()
        kit_profile.link_repo_skills(self.ws)
        self.assertEqual(sorted(os.listdir(self.dst / "stash")), ["SKILL.md", "new.md"])
        before = self.snapshot()
        self.assertEqual(kit_profile.link_repo_skills(self.ws), ({}, []))
        self.assertEqual(self.snapshot(), before)

    def test_a_link_to_a_whole_skill_dir_becomes_a_folder_of_links(self):
        (self.dst / "stash").symlink_to(self.stash)  # as v0.13.0 to v0.18.0 made it
        (self.dst / "renamed").symlink_to(self.stash)
        self.assertEqual(kit_profile.link_repo_skills(self.ws)[0], RELOAD)
        for name in ("stash", "renamed"):
            self.assertFalse((self.dst / name).is_symlink())
            self.assertEqual(os.readlink(self.dst / name / "SKILL.md"), "../../../beta/.claude/skills/stash/SKILL.md")

    def test_only_a_repo_that_is_named_is_linked(self):
        for setting in (None, {}, {"link_repos": None}, {"link_repos": []}, {"link_repos": ["gamma", "Alpha"]}):
            with self.subTest(setting=setting):
                self.set_skills(setting)
                self.assertEqual(kit_profile.link_repo_skills(self.ws), ({}, []))
        self.config.unlink()
        self.assertEqual(kit_profile.link_repo_skills(self.ws), ({}, []))
        self.assertEqual(self.linked(), {})

    def test_what_is_linked_from_a_repo_that_is_not_named_goes_and_is_said_once(self):
        self.name_repos("alpha")
        kit_profile.link_repo_skills(self.ws)
        self.name_repos("beta")
        (self.dst / "by-hand").symlink_to(Path("..", "..", "gamma", ".claude", "skills", "extra"))
        (self.dst / "old").symlink_to(make_skill(self.ws, "gamma", "extra"))
        output, notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual(self.linked(), {"stash": "beta"})
        said, context = output["systemMessage"], output["hookSpecificOutput"].pop("additionalContext")
        self.assertEqual({**output, "systemMessage": ""}, {**RELOAD, "systemMessage": ""})
        self.assertTrue(said.startswith("ai-baton: 3 skill(s) of alpha, gamma no longer load in this workspace: "), said)
        self.assertIn("only when you name the repo in skills.link_repos", said)
        self.assertIn("This session had read the links before they were removed: restart Claude Code", said)
        # the command sets the whole list, so it holds the repo that is named already too
        self.assertTrue(said.endswith("""kb.py config-set skills.link_repos '["beta", "alpha", "gamma"]'"""), said)
        self.assertEqual(context, f"Tell the user, and run the command only on their word - {said}")
        self.assertEqual(notes, [said])  # the log keeps it: another session may have been the first to start
        page = (KIT / "docs" / "troubleshooting.md").read_text(encoding="utf-8")
        self.assertTrue("`ai-baton: <n> skill(s) of <repos> no longer load in this workspace: …`" in page)
        self.assertEqual(kit_profile.link_repo_skills(self.ws), ({}, []))

    def test_nothing_else_there_is_touched(self):
        kit_profile.link_repo_skills(self.ws)
        (self.dst / "stash" / "state.json").write_text("{}\n", encoding="utf-8")  # a folder that holds more than links
        (self.dst / "whole-dir").symlink_to(self.ws / "alpha" / ".claude" / "skills")
        (self.dst / "theirs").symlink_to(make_skill(self.tmp / "other-ws", "alpha", "theirs"))
        (self.dst / "hidden").symlink_to(make_skill(self.ws, ".shared", "hidden"))  # no repo, and no name the setting takes
        (self.dst / "a-file").write_text("x\n", encoding="utf-8")
        (self.dst / "empty").mkdir()
        shutil.rmtree(self.dst / "crafting")
        before = self.snapshot()
        self.name_repos()
        self.assertEqual(kit_profile.link_repo_skills(self.ws), ({}, []))
        self.assertEqual(self.snapshot(), before)

    def test_a_taken_name_is_one_note_and_the_first_repo_in_sorted_order_wins(self):
        make_skill(self.ws, "beta", "crafting")
        self.name_repos("beta", "alpha")  # the order of the setting does not decide
        _output, notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual(self.linked(), {"crafting": "alpha", "stash": "beta"})
        self.assertEqual(notes, [f"repo skills: shared in alpha {TAKEN}", f"repo skills: crafting in beta {TAKEN}"])
        self.name_repos("beta")  # a name that this start frees is linked in the same start
        kit_profile.link_repo_skills(self.ws)
        self.assertEqual(self.linked(), {"crafting": "beta", "stash": "beta"})

    def test_a_skill_that_its_repo_no_longer_has_goes_without_a_word(self):
        kit_profile.link_repo_skills(self.ws)
        (self.stash / "SKILL.md").unlink()
        shutil.rmtree(self.ws / "alpha")
        self.name_repos("beta")
        self.assertEqual(kit_profile.link_repo_skills(self.ws), (RELOAD, []))
        self.assertEqual(sorted(os.listdir(self.dst)), ["foreign", "shared"])

    def test_depth_one_only_and_only_a_folder_with_a_skill_md(self):
        for repo, name in (("alpha/.claude/worktrees/wt1", "deep"), ("alpha/sub", "nested"), (".worktrees", "tree"),
                           ("alpha", ".draft")):
            make_skill(self.ws, repo, name)
        (make_skill(self.ws, "beta", "no-skill", "notes.md") / "SKILL.md").unlink()
        kit_profile.link_repo_skills(self.ws)
        self.assertEqual(sorted(os.listdir(self.dst)), ["crafting", "foreign", "shared", "stash"])

    def test_the_skills_dir_is_created_only_when_there_is_something_to_link(self):
        shutil.rmtree(self.ws / ".claude")
        self.name_repos("gamma")
        (self.ws / "gamma").mkdir()
        self.assertEqual(kit_profile.link_repo_skills(self.ws), ({}, []))
        self.assertFalse((self.ws / ".claude").exists())
        make_skill(self.ws, "gamma", "extra")
        kit_profile.link_repo_skills(self.ws)
        self.assertEqual(self.linked(), {"extra": "gamma"})

    def test_a_clone_install_is_left_alone(self):
        (self.ws / ".claude" / "WORKSPACE.md").write_text("rules\n", encoding="utf-8")  # `.claude` is the kit checkout
        self.assertEqual(kit_profile.link_repo_skills(self.ws), ({}, []))
        self.assertEqual(self.linked(), {})

    def test_nothing_is_written_through_a_symlink(self):
        # a repo with a store of its own is a workspace root too, and what it brings may lead into the one around it
        kit_profile.link_repo_skills(self.ws)
        (self.dst / "relative").symlink_to(Path("..", "..", "beta", ".claude", "skills", "stash"))
        before = self.snapshot()
        repo = self.ws / "gamma"
        make_skill(repo, "parts", "extra")
        env = repo / ".context" / "reference" / "env"
        env.mkdir(parents=True)
        (env / "config.json").write_text('{"skills": {"link_repos": ["parts"]}}', encoding="utf-8")
        del os.environ["CONTEXT_ROOT"]
        for link, target in ((".claude", "../.claude"), (".claude/skills", "../../.claude/skills")):
            with self.subTest(link=link):
                (repo / link).parent.mkdir(exist_ok=True)
                (repo / link).symlink_to(target)
                self.assertEqual(kit_profile.link_repo_skills(repo), ({}, [
                    f"repo skills: nothing is linked - {repo / '.claude' / 'skills'} leads through a symlink"]))
                self.assertEqual(self.snapshot(), before)
                (repo / link).unlink()

    def test_a_workspace_that_moved_keeps_its_links_and_knows_the_old_ones(self):
        kit_profile.link_repo_skills(self.ws)
        extra = make_skill(self.ws, "gamma", "extra")
        moved = self.tmp / "moved"
        self.ws.rename(moved)
        os.environ["CONTEXT_ROOT"] = str(moved / ".context")
        skills = moved / ".claude" / "skills"
        for left_behind in (False, True):  # the old place is gone, or a symlink there still works
            with self.subTest(left_behind=left_behind):
                if left_behind:
                    self.ws.symlink_to(moved)
                (skills / "old").symlink_to(extra)
                output, _notes = kit_profile.link_repo_skills(moved)
                self.assertIn("1 skill(s) of gamma", output["systemMessage"])
                self.assertEqual(sorted(os.listdir(skills)), ["crafting", "foreign", "shared", "stash"])
                self.assertEqual((skills / "stash" / "SKILL.md").read_text(encoding="utf-8"), "beta stash\n")
        self.assertEqual(kit_profile.link_repo_skills(self.ws)[0], {})  # nor is anything to do through that symlink

    @unittest.skipIf(AS_ROOT, "root may write in a read-only directory")
    def test_what_cannot_be_linked_or_removed_is_one_note_and_no_claim(self):
        (self.dst / "old").symlink_to(make_skill(self.ws, "gamma", "x\ny"))
        self.name_repos("beta")
        self.dst.chmod(0o555)
        self.addCleanup(self.dst.chmod, 0o755)
        output, notes = kit_profile.link_repo_skills(self.ws)
        self.assertEqual((output, len(notes)), ({}, 2), notes)
        self.assertTrue(notes[0].startswith("repo skills: cannot update old from gamma: "), notes)
        self.assertTrue(notes[1].startswith("repo skills: cannot link stash in beta: "), notes)

    def test_a_folder_name_reaches_every_message_on_one_line(self):
        odd = "odd\nrepo `x` $(id)"
        (self.dst / "odd").symlink_to(make_skill(self.ws, odd, "odd"))
        make_skill(self.ws, "beta", "two\nlines")
        (self.dst / "two\nlines").mkdir()
        output, notes = kit_profile.link_repo_skills(self.ws)
        self.assertIn('skill(s) of "odd\\nrepo `x` $(id)" no longer', output["systemMessage"])
        self.assertNotIn("odd", output["systemMessage"].split("config-set", 1)[1])  # no name the setting takes
        self.assertIn(f'repo skills: "two\\nlines" in beta {TAKEN}', notes)
        self.assertTrue(all(len(note.splitlines()) == 1 for note in notes), notes)


class MalformedSetting(Fixture):
    """A malformed value is ignored with one note that names it; the rest of the list still counts."""

    def test_an_entry_that_is_no_folder_name_is_ignored_and_named(self):
        for bad in ("a/b", "..", ".", "/abs", "../beta", "alpha/", ".hidden", "", "a\nb", "a\u0000b", "\ud800", 5, None, True,
                    ["alpha"], {"alpha": 1}):
            with self.subTest(entry=bad):
                self.set_skills({"link_repos": [bad, "beta", ".git", "beta"]})
                names, problem = kit_profile.named_repos(self.ws)
                self.assertEqual(names, ["beta"])
                self.assertIn(f'{json.dumps(bad)}, ".git": ', problem)
                self.assertEqual(kit_profile.link_repo_skills(self.ws)[1], [f"repo skills: ignored in the env store: {problem}"])
                self.assertEqual(self.linked(), {"stash": "beta"})

    def test_a_value_of_the_wrong_type_names_no_repo(self):
        for value in ("alpha", ["alpha"], 1, {"link_repos": "alpha"}, {"link_repos": {"alpha": True}},
                      {"link_repos": "x" * 5000}):
            with self.subTest(skills=value):
                self.set_skills(value)
                names, problem = kit_profile.named_repos(self.ws)
                self.assertEqual(names, [])
                self.assertRegex(problem, r"^skills(\.link_repos)? is not a")
                self.assertLess(len(problem), 200)

    def test_a_store_that_cannot_be_read_names_no_repo_and_says_why(self):
        for text in (b'{"skills": {"link_repos": ["alpha"]}', b"\xff\xfe", b"[]", None):
            with self.subTest(text=text):
                self.name_repos("beta")
                kit_profile.link_repo_skills(self.ws)
                self.config.unlink()
                self.config.mkdir() if text is None else self.config.write_bytes(text)
                output, notes = kit_profile.link_repo_skills(self.ws)
                self.assertEqual(self.linked(), {})  # what cannot be read names nothing
                self.assertIn(f"(ignored as it is: {self.config} ", output["systemMessage"])
                self.assertIn("repair it first", notes[0])
                if text is None:
                    self.config.rmdir()


class SessionStartHook(Fixture):
    """hooks/hooks.json's second SessionStart command, run the way Claude Code runs it."""

    def setUp(self):
        super().setUp()
        shutil.rmtree(self.dst / "shared")
        self.log = self.tmp / "scratch" / "hooks.log"

    def start(self, at: Path | None = None) -> dict:
        """One session start: exit 0, and the JSON the hook printed ({} when it printed nothing)."""
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "WORKSPACE_"))}
        r = subprocess.run(["sh", "-c", CMD], capture_output=True, text=True,
                           env={**env, "CLAUDE_PLUGIN_ROOT": str(KIT), "KIT_SCRATCH": str(self.log.parent),
                                "CLAUDE_PROJECT_DIR": str(at or self.ws)})
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return json.loads(r.stdout or "{}")

    def logged(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def test_a_start_links_says_what_it_took_away_and_never_writes_the_setting(self):
        self.assertEqual(self.start(self.ws / "beta"), RELOAD)  # a session started in a repo of the workspace counts too
        self.assertEqual(self.linked(), {"crafting": "alpha", "shared": "alpha", "stash": "beta"})
        self.assertEqual((self.start(), self.logged()), ({}, []))
        self.name_repos("beta")
        before = self.config.read_bytes()
        said = self.start()["systemMessage"]
        self.assertIn("2 skill(s) of alpha no longer load", said)
        self.assertEqual((self.linked(), self.logged()), ({"stash": "beta"}, [said]))
        self.assertEqual((self.start(), self.config.read_bytes()), ({}, before))

    def test_the_printed_command_names_the_repos_from_any_directory(self):
        odd = "it's $(id) `x` \"q\" größe　-n"
        (self.dst / "odd").symlink_to(make_skill(self.ws, odd, "odd"))
        said = self.start()["systemMessage"]
        self.assertNotIn("odd", self.linked())
        # run as it is printed, by a shell that knows neither the session's variables nor the workspace: were the store
        # not in the command, it would go to this throw-away one and the check below would miss it
        command = said.split("trust in the list: ", 1)[1]
        r = subprocess.run(["sh", "-c", command], capture_output=True, text=True, cwd=self.elsewhere,
                           env={**os.environ, "CONTEXT_ROOT": str(self.elsewhere / ".context")})
        self.assertEqual((r.returncode, r.stderr, os.listdir(self.elsewhere)), (0, "", []))
        self.assertEqual(kit_profile.named_repos(self.ws), (["alpha", "beta", odd], ""))
        self.assertEqual(self.start(), RELOAD)
        self.assertEqual(self.linked()["odd"], odd)

    def test_a_repo_with_a_context_dir_but_no_store_does_not_hide_the_workspaces(self):
        (self.ws / "beta" / ".context").mkdir()
        del os.environ["CONTEXT_ROOT"]
        self.start(self.ws / "beta")
        self.assertIn("crafting", self.linked())

    def test_outside_a_workspace_nothing_is_linked(self):
        plain = self.tmp / "plain"
        make_skill(plain, "alpha", "one")  # a name the store has: the folder is still no workspace
        self.assertEqual(self.start(plain), {})
        self.assertFalse((plain / ".claude").exists())

    def test_an_unexpected_failure_is_one_log_line_and_exit_0(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import kit_profile as k\n"
                "def boom(root): raise RuntimeError('no such luck')\n"
                "k.link_repo_skills = boom\n"
                "sys.exit(k.cli(['kit_profile.py', 'link-repo-skills']))")
        r = subprocess.run([sys.executable, "-I", "-c", code, str(BIN)], capture_output=True, text=True,
                           env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.ws)})
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertEqual(r.stderr, "repo skills: the session-start step failed: RuntimeError: no such luck\n")


if __name__ == "__main__":
    unittest.main()
