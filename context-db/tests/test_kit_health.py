"""kit-health.py's deterministic helpers and the shared leak shapes: separated streams, no token exemption,
tracker-aware ticket shape, anchored allow-list, loader errors reported, a plain run that never writes the DB.
Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import hashlib
import io
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
BIN = KIT / "context-db" / "bin"
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(KIT / "context-db"))

import kb  # noqa: E402
import kit_profile  # noqa: E402
import leak_shapes  # noqa: E402

from tests import hermetic_env  # noqa: E402

LEAK = "C0" + "AB12CD3EF"  # a Slack-shaped id, assembled so no scanner reads this file as a leak
TICKET = "DATA-" + "1234"  # a ticket-shaped key, likewise
PROJ = "PROJ-" + "42"


def load_kit_health():
    spec = importlib.util.spec_from_file_location("kit_health_under_test", KIT / "skills" / "kit-health" / "kit-health.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


class Shapes(unittest.TestCase):
    def hits(self, text: str, **kw) -> list[str]:
        return [what for _n, what, _hit in leak_shapes.scan(text, shapes=leak_shapes.shapes(**kw))]

    def test_ticket_shape_ignores_acronyms_and_week_numbers(self):
        for s in ("AES-256", "RSA-2048", "ARM-64", "W37-2026", "SHA-256", "HMAC-256", "GPT-40", "UTF-16"):
            self.assertEqual(self.hits(s), [], s)
        self.assertEqual(self.hits(f"see {TICKET}"), ["ticket key"])
        self.assertEqual(self.hits(f"see {PROJ}"), ["ticket key"])
        self.assertEqual(self.hits("see KEY-123"), [])  # the docs' placeholder key stays exempt, as before

    def test_tracker_aware_shapes(self):
        # the generic shape stays on every tracker (a key from ANOTHER environment is the leak a shared kit risks);
        # a Jira-style tracker's own key_regex is ADDED as a second shape, never swapped in
        self.assertEqual(self.hits(f"see {TICKET}", tracker_kind="github"), ["ticket key"])
        self.assertEqual(self.hits(f"see {TICKET}", tracker_kind="jira", key_regex=r"\b(PROJ-\d+)\b"), ["ticket key"])
        own = "PROJ-" + "7"  # fits the regex but not the generic shape (one digit)
        self.assertEqual(self.hits(f"see {own}", tracker_kind="jira", key_regex=r"\b(PROJ-\d+)\b"), ["ticket key (tracker.key_regex)"])
        self.assertEqual(self.hits(f"see {own}", tracker_kind="github", key_regex=r"\b(PROJ-\d+)\b"), [])  # GitHub: no regex added
        self.assertEqual(self.hits(f"see {TICKET}", tracker_kind="jira", key_regex=r"\b(PROJ-\d+"), ["ticket key"])  # invalid: nothing added
        self.assertEqual(len(leak_shapes.shapes()), len(leak_shapes.LEAK_SHAPES))
        self.assertEqual(len(leak_shapes.shapes("jira", r"\b(PROJ-\d+)\b")), len(leak_shapes.LEAK_SHAPES) + 1)

    def test_a_key_fitting_both_ticket_shapes_is_one_hit(self):
        # both scanners stop at the first shape per line, so a key the generic shape AND tracker.key_regex match
        # is one row (the generic one), never two
        hits = leak_shapes.scan(f"see {PROJ}\n", shapes=leak_shapes.shapes("jira", r"\b(PROJ-\d+)\b"))
        self.assertEqual(hits, [(1, "ticket key", PROJ)])

    def test_no_token_exempts_a_line(self):
        # the bare `kit-health` token used to exempt every line mentioning the skill
        kh = load_kit_health()
        self.assertIs(kh.SKIP_LINE, leak_shapes.SKIP_LINE)
        self.assertEqual(len(leak_shapes.scan(f"kit-health posts to {LEAK}\n")), 1)
        self.assertEqual(leak_shapes.scan(f'  facts: "slack.channel {LEAK}"\n'), [])

    def test_allow_list_is_anchored(self):
        # `README.md:acme` must not allow `docs/README.md:acme…`; a prefix entry still allows its own path
        pats = (re.compile("skills/x/SKILL.md:C0"), re.compile(r"docs/a\.md:acme1$"))
        self.assertTrue(leak_shapes.is_allowed("skills/x/SKILL.md", LEAK, pats))
        self.assertFalse(leak_shapes.is_allowed("docs/skills/x/SKILL.md", LEAK, pats))
        self.assertTrue(leak_shapes.is_allowed("docs/a.md", "acme1", pats))
        self.assertFalse(leak_shapes.is_allowed("docs/a.md", "acme12", pats))

    def test_real_number_behind_a_placeholder_prefix(self):
        # #92: `KEY-` / `ABC-` are exempt from the ticket-key shape, so a real number behind them needs its own shape
        for line in ("see KEY-" + "9876 for why", "ABC-" + "77 did it", "file key-" + "9876-foo-bar.md", "topic key-" + "9876-fix"):
            with self.subTest(line=line):
                self.assertTrue(self.hits(line), line)
        for line in ("see KEY-123 and KEY-456", "ABC-123", "file key-123-<slug>.md", "KEY-123-commit-msg.txt", "topic key-123-fix"):
            with self.subTest(line=line):
                self.assertEqual(self.hits(line), [], line)

    def test_install_specific_mcp_ids_and_sandbox_cli(self):
        # #94: a concrete connector tool id or a sandbox product's CLI name is a hit; the placeholder form is not
        for line in ("tools: Read, mcp__claude_" + "ai_Acme_Jira_2__getIssue", "run it in " + "sb" + "x first"):
            with self.subTest(line=line):
                self.assertTrue(self.hits(line), line)
        for line in ("tools: `mcp__<server>__<tool>`", "mcp__github_inline_comment__create_inline_comment", "sbxtool", "a sandbox shell"):
            with self.subTest(line=line):
                self.assertEqual(self.hits(line), [], line)

    def test_third_party_attribution(self):
        # #95: a colleague's or former employer's repo named as the source is a hit; a placeholder or a plain mention is not
        for line in ("adapted from a colle" + "ague's `widgets` repo", "ported from my former emp" + "loyer's acme/tools",
                     "a team" + "mate\u2019s `x`"):
            with self.subTest(line=line):
                self.assertTrue(self.hits(line), line)
        for line in ("adapted from a colleague's `<repo>`", "ask a colleague for review", "the teammate who owns it",
                     "colleagues' logins stay in the env store"):
            with self.subTest(line=line):
                self.assertEqual(self.hits(line), [], line)

    def kinds(self, text: str) -> list[str]:
        return [what.split(" (")[0] for what in self.hits(text)]

    def test_universal_sandbox_wording_shape(self):
        # a sandbox stated as the universe is a leak of one machine; a conditional or the config key is not
        sb = "sand" + "box"  # assembled so this file never reads as a hit itself
        for s in (f"This {sb} cannot run it", f"The {sb} has no browser", f"works from the {sb}", f"shared by every session on this {sb}",
                  f"the {sb} token lacks the scope", f"a variable that is {sb}-only", f"the {sb} lacks a keyring", f"{sb} can't sign"):
            self.assertEqual(self.kinds(s), ["universal sandbox wording"], s)
        for s in (f"where gh works through a token-injecting proxy (a {sb}), the token", f"github.{sb}_token_prefix",
                  f"a {sb} recreate wipes ~/.claude", f"a {sb} whose proxy injects credentials", f"{sb}ed processes"):
            self.assertEqual(self.kinds(s), [], s)

    def test_sandbox_only_path_and_variable_shapes(self):
        # the mount path and the per-job directory variable exist on one kind of machine only — any expansion of the
        # variable is a hit now (before: only a path under it), a read through os.environ in the resolver is not
        sb = "sand" + "box"
        self.assertEqual(self.kinds("check for " + "/run/" + sb + "/source"), [f"{sb}-only path"])
        self.assertEqual(self.kinds("`" + "/run/" + sb + "`"), [f"{sb}-only path"])
        var = "CLAUDE_JOB" + "_DIR"
        self.assertEqual(self.kinds(f"`${var}` is unset on a host"), [f"{sb}-only variable"])
        self.assertEqual(self.kinds("${" + var + "}/tmp/x"), [f"{sb}-only variable"])
        self.assertEqual(self.kinds(f'os.environ.get("{var}")'), [])
        self.assertEqual(self.kinds("a path like /run/lock or /run/user/1000"), [])

    def test_memory_note_pointer_shapes(self):
        # every form a pointer to a personal note took in the kit; the harness auto-memory feature named generically is not one
        note = "some-" + "note"
        mn, mem = "memory " + "note", "Memor" + "ies:"  # the pointer forms themselves, assembled so this file is no hit
        for s in (f"(memory `{note}`)", f"in the {mn} `{note}.md`", f"{mem} `{note}`, `other`", f"live in the {mn}",
                  f"see the {mn}s for the history", mem):
            self.assertEqual(self.kinds(s), ["memory-note pointer"], s)
        for s in ("If you added a memory note, confirm it has a `MEMORY.md` line", "the `MEMORY.md` index if a memory note changed",
                  "auto-memory in `.context/memory/`", "never type a profile from memory into `kb set`", "Memory notes live in .context"):
            self.assertEqual(self.kinds(s), [], s)

    def test_mcp_backed_is_a_subset_of_systems(self):
        # kit-health reads the MCP-backed list from kb.py, beside the flag list it must stay a subset of
        self.assertTrue(set(kb.MCP_BACKED) <= set(kb.SYSTEMS), kb.MCP_BACKED)
        self.assertNotIn("aws_sso", kb.MCP_BACKED)
        self.assertNotIn("lattice", kb.MCP_BACKED)

    def test_allow_txt_ships_no_login_or_readme_entry(self):
        # the kit's own repo name is exempt by kit_repo()/kit_dependencies(); allow.txt carries no identity
        lines = [ln.split("#", 1)[0].strip() for ln in (KIT / "skills" / "kit-health" / "allow.txt").read_text(encoding="utf-8").splitlines()]
        self.assertFalse([ln for ln in lines if ln.startswith("README.md:")], lines)


class Helpers(unittest.TestCase):
    def test_sh_keeps_stdout_and_stderr_apart(self):
        kh = load_kit_health()
        rc, out, err = kh.sh([sys.executable, "-c", "import sys; print('summary'); print('~ stale: x', file=sys.stderr)"])
        self.assertEqual((rc, out, err), (0, "summary", "~ stale: x"))
        rc, out, err = kh.sh(["/no/such/binary"])
        self.assertEqual((rc, out), (127, ""))
        self.assertTrue(err)
        self.assertEqual(kh.both("a", ""), "a")
        self.assertEqual(kh.both("a", "b"), "a\nb")

    def test_loader_failure_is_an_error_line_not_silence(self):
        kh = load_kit_health()
        saved = kh.kb.all_facts
        kh.kb.all_facts = lambda: (_ for _ in ()).throw(ValueError("bad table"))
        try:
            pats, errors = kh.configured_values()
        finally:
            kh.kb.all_facts = saved
        self.assertTrue(any("env-store tables could not be read (bad table)" in e for e in errors), errors)
        self.assertIsInstance(pats, list)


class GitIgnoredScan(unittest.TestCase):
    """`git_ignored()` — the fallback that drops a git-ignored vendored/build tree from `scan_files()` beyond the
    fixed `SKIP_DIRS` list (`node_modules` there catches the common case; this catches any other one this
    environment's own `.gitignore` names)."""

    def test_reports_the_paths_the_gitignore_excludes(self):
        kh = load_kit_health()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True, env=hermetic_env(root))
            (root / "vendor").mkdir()
            (root / "vendor" / "x.js").write_text("x", encoding="utf-8")
            (root / "kept.md").write_text("x", encoding="utf-8")
            (root / ".gitignore").write_text("vendor/\n", encoding="utf-8")
            self.assertEqual(kh.git_ignored(root, ["vendor/x.js", "kept.md"]), {"vendor/x.js"})

    def test_falls_back_to_empty_without_a_git_checkout(self):
        # a plugin install has no `.git` — check-ignore has nothing to compare against, so scan_files() keeps
        # scanning everything SKIP_DIRS/SKIP_FILES don't already exclude, exactly as before this existed
        kh = load_kit_health()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "x.md").write_text("x", encoding="utf-8")
            self.assertEqual(kh.git_ignored(root, ["x.md"]), set())

    def test_empty_input_short_circuits(self):
        kh = load_kit_health()
        self.assertEqual(kh.git_ignored(KIT, []), set())

    def test_a_parent_repo_that_ignores_the_kit_never_empties_the_scan(self):
        # the kit has no .git of its own and sits inside a repo whose .gitignore excludes it: that parent's rules
        # are not the kit's, and honouring them would drop every kit file and read as a clean GREEN scan
        kh = load_kit_health()
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td)
            subprocess.run(["git", "init", "-q"], cwd=parent, check=True, env=hermetic_env(parent))
            (parent / ".gitignore").write_text("kit/\n", encoding="utf-8")
            root = parent / "kit"
            root.mkdir()
            (root / "SKILL.md").write_text("x", encoding="utf-8")
            with mock.patch.dict(os.environ, hermetic_env(parent)):
                self.assertEqual(kh.git_ignored(root, ["SKILL.md"]), set())


class AutoCompactCheck(unittest.TestCase):
    """`autocompact_wiring()`: the real backstop is env `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, env
    `CLAUDE_CODE_DISABLE_1M_CONTEXT=1`, or a top-level `autoCompactWindow` (or an `env` block carrying
    either variable) in `~/.claude/settings.json`, the workspace's `.claude/settings.json` (a clone's own
    copy of the kit's `settings.json` — already set there) or `.claude/settings.local.json`. Unset
    everywhere is a WARN; a match anywhere is OK. Always hermetic: a temp HOME and a temp workspace
    (`CONTEXT_ROOT` pointed at `<workspace>/.context`), never the real `~/.claude`."""

    def run_check(self, home: Path, workspace: Path, extra_env: dict | None = None):
        kh = load_kit_health()
        r = kh.Report()
        env = dict(os.environ)
        env.pop("CLAUDE_CODE_AUTO_COMPACT_WINDOW", None)
        env.pop("CLAUDE_CODE_DISABLE_1M_CONTEXT", None)
        env["CONTEXT_ROOT"] = str(workspace / ".context")
        env.update(extra_env or {})
        with mock.patch.object(kh.Path, "home", return_value=home), \
             mock.patch.dict(os.environ, env, clear=True):
            kh.autocompact_wiring(r)
        return kh, r

    def test_unset_everywhere_warns(self):
        with tempfile.TemporaryDirectory() as td:
            home, workspace = Path(td) / "home", Path(td) / "work"
            home.mkdir()
            workspace.mkdir()
            kh, r = self.run_check(home, workspace)
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 1, text)
        self.assertIn("auto-compact backstop unset", text)

    def test_user_settings_json_set_is_ok(self):
        with tempfile.TemporaryDirectory() as td:
            home, workspace = Path(td) / "home", Path(td) / "work"
            (home / ".claude").mkdir(parents=True)
            (home / ".claude" / "settings.json").write_text(json.dumps({"autoCompactWindow": 200000}), encoding="utf-8")
            workspace.mkdir()
            kh, r = self.run_check(home, workspace)
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 0, text)
        self.assertIn("autoCompactWindow", text)
        self.assertIn("~/.claude/settings.json", text)

    def test_cloud_env_var_set_is_ok_without_reading_settings(self):
        with tempfile.TemporaryDirectory() as td:
            home, workspace = Path(td) / "home", Path(td) / "work"  # no settings files at all — the env var alone must suffice
            home.mkdir()
            workspace.mkdir()
            kh, r = self.run_check(home, workspace, {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "300000"})
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 0, text)
        self.assertIn("CLAUDE_CODE_AUTO_COMPACT_WINDOW", text)

    def test_a_session_capped_at_200k_is_ok_without_either(self):
        with tempfile.TemporaryDirectory() as td:
            home, workspace = Path(td) / "home", Path(td) / "work"
            home.mkdir()
            workspace.mkdir()
            kh, r = self.run_check(home, workspace, {"CLAUDE_CODE_DISABLE_1M_CONTEXT": "1"})
        self.assertEqual(r.counts[kh.WARN], 0, "\n".join(r.lines))
        self.assertIn("CLAUDE_CODE_DISABLE_1M_CONTEXT", "\n".join(r.lines))

    def test_project_settings_key_is_ok(self):
        """A clone install: the kit's own `settings.json` lands at `<workspace>/.claude/settings.json`."""
        with tempfile.TemporaryDirectory() as td:
            home, workspace = Path(td) / "home", Path(td) / "work"
            home.mkdir()
            (workspace / ".claude").mkdir(parents=True)
            (workspace / ".claude" / "settings.json").write_text(json.dumps({"autoCompactWindow": 200000}), encoding="utf-8")
            kh, r = self.run_check(home, workspace)
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 0, text)
        self.assertIn("autoCompactWindow", text)
        self.assertIn("workspace", text)

    def test_local_settings_env_block_is_ok(self):
        with tempfile.TemporaryDirectory() as td:
            home, workspace = Path(td) / "home", Path(td) / "work"
            home.mkdir()
            (workspace / ".claude").mkdir(parents=True)
            (workspace / ".claude" / "settings.local.json").write_text(
                json.dumps({"env": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "200000"}}), encoding="utf-8")
            kh, r = self.run_check(home, workspace)
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 0, text)
        self.assertIn("CLAUDE_CODE_AUTO_COMPACT_WINDOW", text)
        self.assertNotIn("200000", text)  # never print settings.local.json contents

    def test_user_settings_env_block_disable_1m_is_ok(self):
        with tempfile.TemporaryDirectory() as td:
            home, workspace = Path(td) / "home", Path(td) / "work"
            (home / ".claude").mkdir(parents=True)
            (home / ".claude" / "settings.json").write_text(
                json.dumps({"env": {"CLAUDE_CODE_DISABLE_1M_CONTEXT": "1"}}), encoding="utf-8")
            workspace.mkdir()
            kh, r = self.run_check(home, workspace)
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 0, text)
        self.assertIn("CLAUDE_CODE_DISABLE_1M_CONTEXT", text)

    def test_settings_json_as_a_list_warns_without_exception(self):
        """A settings.json whose top level is a JSON array (not an object) reads as unset — no exception."""
        with tempfile.TemporaryDirectory() as td:
            home, workspace = Path(td) / "home", Path(td) / "work"
            (home / ".claude").mkdir(parents=True)
            (home / ".claude" / "settings.json").write_text(json.dumps([1, 2, 3]), encoding="utf-8")
            workspace.mkdir()
            kh, r = self.run_check(home, workspace)
        self.assertEqual(r.counts[kh.WARN], 1, "\n".join(r.lines))

    def test_non_utf8_settings_json_warns_without_exception(self):
        """Non-UTF-8 bytes in a settings file must not raise — they read as unset, like a missing file."""
        with tempfile.TemporaryDirectory() as td:
            home, workspace = Path(td) / "home", Path(td) / "work"
            (home / ".claude").mkdir(parents=True)
            (home / ".claude" / "settings.json").write_bytes(b"\xff\xfe\x00\xff not json either")
            workspace.mkdir()
            kh, r = self.run_check(home, workspace)
        self.assertEqual(r.counts[kh.WARN], 1, "\n".join(r.lines))


class RepoSkillsWiring(unittest.TestCase):
    """`repo_skills_wiring()`: § 4 lists the repo skills linked into the workspace's `.claude/skills/`, an ERR only for a
    link that should not be there (into a repo `skills.link_repos` does not name, or to a folder that holds a
    `.claude-plugin`). Everything else is a plain line, the repos that are not named with the command that names them; a
    clone install says nothing."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name).resolve()
        self.store = self.ws / ".context"
        (self.store / "reference" / "env").mkdir(parents=True)
        patched = mock.patch.dict(os.environ, {"CONTEXT_ROOT": str(self.store)})
        patched.start()
        self.addCleanup(patched.stop)
        self.name_repos("alpha", "beta")
        for repo, name in (("alpha", "crafting"), ("alpha", "shared"), ("beta", "stash")):
            self.skill(repo, name)
        self.dst = self.ws / ".claude" / "skills"
        (self.dst / "shared").mkdir(parents=True)  # the workspace's own: a name clash
        self.kh = load_kit_health()

    def skill(self, repo: str, name: str) -> Path:
        d = self.ws / repo / ".claude" / "skills" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")
        return d

    def name_repos(self, *repos: str) -> None:
        (self.store / "reference" / "env" / "config.json").write_text(
            json.dumps({"environment": "ci", "skills": {"link_repos": list(repos)}}), encoding="utf-8")

    def check(self):
        r = self.kh.Report()
        self.kh.repo_skills_wiring(r, self.ws)
        return r, "\n".join(r.lines)

    def counts(self, r) -> tuple[int, int, int]:
        return r.counts[self.kh.ERR], r.counts[self.kh.WARN], r.counts[self.kh.OK]

    def test_the_linked_skills_are_listed_by_repo(self):
        (self.dst / "shared").rmdir()
        kit_profile.link_repo_skills(self.ws)
        r, text = self.check()
        self.assertEqual(self.counts(r), (0, 0, 1), text)
        self.assertIn("3 linked into `.claude/skills` — `alpha`: `crafting`, `shared`; `beta`: `stash`", text)
        self.assertEqual(len(r.lines), 1, text)

    def test_a_name_clash_and_a_skill_not_linked_yet_are_plain_lines_with_the_reason(self):
        r, text = self.check()
        self.assertEqual(self.counts(r), (0, 0, 0), text)
        self.assertIn("the name is taken in `.claude/skills` (rename one of the two to have both): `shared` in `alpha`", text)
        self.assertIn("not linked yet, the next session start does it: `crafting` in `alpha`, `stash` in `beta`", text)
        kit_profile.link_repo_skills(self.ws)
        r, text = self.check()
        self.assertEqual(self.counts(r), (0, 0, 1), text)
        self.assertIn("2 linked", text)
        self.assertIn("`shared` in `alpha`", text)
        self.assertNotIn("not linked yet", text)

    def test_a_repo_that_is_not_named_is_information_with_the_command(self):
        self.name_repos("beta")
        self.skill("gamma", "extra")
        kit_profile.link_repo_skills(self.ws)
        r, text = self.check()
        self.assertEqual(self.counts(r), (0, 0, 1), text)  # no finding: nothing to walk
        self.assertEqual(r.findings, [])
        self.assertIn("`alpha` (2), `gamma` (1) — skills of repos that `skills.link_repos` does not name", text)
        self.assertIn("""`python3 $BATON/context-db/bin/kb.py config-set skills.link_repos '["beta", "alpha", "gamma"]'`""", text)

    def test_nothing_named_and_no_repo_with_skills_says_nothing(self):
        for repo in ("alpha", "beta"):
            shutil.rmtree(self.ws / repo)
        self.name_repos()
        r, text = self.check()
        self.assertEqual(r.lines, [], text)

    def test_a_named_repo_without_a_skill_is_information(self):
        self.name_repos("alpha", "beta", "not-cloned-here")
        r, text = self.check()
        self.assertEqual(self.counts(r), (0, 0, 0), text)
        self.assertIn("with no skill to link in this workspace: `not-cloned-here`", text)

    def test_a_link_into_a_repo_that_is_not_named_is_an_error(self):
        kit_profile.link_repo_skills(self.ws)
        self.name_repos("alpha")  # and no session start has removed the link, or none could
        r, text = self.check()
        self.assertEqual(self.counts(r), (1, 0, 1), text)
        self.assertIn("the link `stash` in `.claude/skills` should not be there: it leads into `beta`, a repo that "
                      "`skills.link_repos` does not name — delete the link", r.findings[0][2])
        self.assertIn("1 linked into `.claude/skills` — `alpha`: `crafting`", text)

    def test_a_link_to_a_folder_that_holds_a_claude_plugin_dir_is_an_error(self):
        kit_profile.link_repo_skills(self.ws)
        (self.ws / "beta" / ".claude" / "skills" / "stash" / ".claude-plugin").mkdir()
        r, text = self.check()
        self.assertEqual(self.counts(r), (1, 0, 1), text)
        self.assertIn("the link `stash`", r.findings[0][2])
        self.assertIn("its folder in `beta` holds a `.claude-plugin` directory", r.findings[0][2])
        self.assertNotIn("never linked", text)  # not while the link is there
        kit_profile.link_repo_skills(self.ws)  # the next session start
        r, text = self.check()
        self.assertEqual(self.counts(r), (0, 0, 1), text)
        self.assertIn("never linked, the folder holds a `.claude-plugin` directory: `stash` in `beta`", text)

    def test_a_folder_name_reaches_the_report_spelled_on_one_line(self):
        self.skill("alpha", "two\nlines")
        r, text = self.check()
        self.assertIn('`"two\\nlines"` in `alpha`', text)
        self.assertTrue(all(len(line.splitlines()) == 1 for line in r.lines), r.lines)

    def test_a_clone_install_says_nothing(self):
        (self.ws / ".claude" / "WORKSPACE.md").write_text("rules\n", encoding="utf-8")
        r, text = self.check()
        self.assertEqual((r.counts[self.kh.WARN], r.lines), (0, []), text)


class MemoryWiring(unittest.TestCase):
    """`memory_wiring()`: § 4 runs `memory-prune`'s `memory_check.py` — past its budget one WARN naming
    `/memory-prune`, within it an OK line, no memory dir a plain (uncounted) line. `MEMORY_DIR` names the fixture."""

    def run_check(self, mem: Path, **env: str):
        kh = load_kit_health()
        r = kh.Report()
        with mock.patch.dict(os.environ, dict(MEMORY_DIR=str(mem), **env)):
            kh.memory_wiring(r)
        return kh, r

    def fixture(self, td: str, line: str) -> Path:
        mem = Path(td) / "memory"
        mem.mkdir()
        (mem / "a.md").write_text('---\nname: a\ndescription: "d"\nmetadata:\n  type: user\n---\nbody\n', encoding="utf-8")
        (mem / "MEMORY.md").write_text(f"# Memory index\n\n- [A](a.md) — {line}\n", encoding="utf-8")
        return mem

    def test_over_budget_warns_and_names_the_skill(self):
        with tempfile.TemporaryDirectory() as td:
            kh, r = self.run_check(self.fixture(td, "x" * 200), MEMORY_LINE_WARN="150")
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 1, text)
        self.assertIn("/memory-prune", text)

    def test_a_secret_within_budget_warns_and_names_the_skill(self):
        with tempfile.TemporaryDirectory() as td:
            mem = self.fixture(td, "short")
            (mem / "a.md").write_text('---\nname: a\ndescription: "d"\nmetadata:\n  type: user\n---\ntoken '
                                      + "gh" + "p_" + "A1b2C3d4" * 4 + "\n", encoding="utf-8")
            kh, r = self.run_check(mem, MEMORY_LINE_WARN="150")
        text = "\n".join(r.lines)
        self.assertEqual((r.counts[kh.WARN], r.counts[kh.OK]), (1, 0), text)
        self.assertIn("secret-shaped", text)
        self.assertIn("/memory-prune", text)
        self.assertNotIn("within budget", text)

    def test_near_budget_warns_before_the_overflow(self):
        with tempfile.TemporaryDirectory() as td:
            mem = self.fixture(td, "short")
            size = len((mem / "MEMORY.md").read_bytes())
            kh, r = self.run_check(mem, MEMORY_LINE_WARN="150", MEMORY_INDEX_WARN=str(size + 2))
        text = "\n".join(r.lines)
        self.assertEqual((r.counts[kh.WARN], r.counts[kh.OK]), (1, 0), text)
        self.assertIn("near its index budget", text)
        self.assertIn("/memory-prune", text)

    def test_within_budget_is_ok(self):
        with tempfile.TemporaryDirectory() as td:
            kh, r = self.run_check(self.fixture(td, "short"), MEMORY_LINE_WARN="150")
        self.assertEqual((r.counts[kh.WARN], r.counts[kh.OK]), (0, 1), "\n".join(r.lines))

    def test_missing_dir_is_not_a_finding(self):
        with tempfile.TemporaryDirectory() as td:
            kh, r = self.run_check(Path(td) / "nope")
        self.assertEqual((r.counts[kh.WARN], r.counts[kh.OK], r.counts[kh.ERR]), (0, 0, 0), "\n".join(r.lines))
        self.assertIn("no memory dir", "\n".join(r.lines))


class EnvFileCheck(unittest.TestCase):
    """`env_file_wiring()`: a stale `$CLAUDE_ENV_FILE` — a `BATON`/`CLAUDE_PROJECT_DIR` line whose path no
    longer exists, or an `export BATON=` line sitting outside the `kit_profile.SESSION_ENV_BEGIN`/`SESSION_ENV_END`
    block the SessionStart hook replaces (pre-upgrade residue the block-replace never touches). Unset, missing
    or unreadable: silent. Each test builds its own temp env file and passes `CLAUDE_ENV_FILE` explicitly."""

    def run_check(self, env: dict):
        kh = load_kit_health()
        r = kh.Report()
        with mock.patch.dict(os.environ, env, clear=True):
            kh.env_file_wiring(r)
        return kh, r

    def test_unset_is_silent(self):
        kh, r = self.run_check({})
        self.assertEqual(r.lines, [])

    def test_missing_file_is_silent(self):
        with tempfile.TemporaryDirectory() as td:
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(Path(td) / "nope")})
        self.assertEqual(r.lines, [])

    def test_the_file_is_found_through_the_path_the_block_exports(self):
        """The Bash tool gets no `CLAUDE_ENV_FILE`; the block's own `BATON_ENV_FILE` is the fallback."""
        with tempfile.TemporaryDirectory() as td:
            envfile = Path(td) / "env"
            envfile.write_text(f"export BATON={td}/gone\n", encoding="utf-8")
            kh, r = self.run_check({"BATON_ENV_FILE": str(envfile)})
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 1, text)
        self.assertIn("outside the session-env block", text)
        self.assertIn(f"`{envfile}`", text, "the finding names the file, the variable is unset in a Bash call")

    def test_the_harness_variable_wins_over_the_exported_path(self):
        with tempfile.TemporaryDirectory() as td:
            stale, clean = Path(td) / "stale", Path(td) / "clean"
            stale.write_text(f"export BATON={td}/gone\n", encoding="utf-8")
            clean.write_text("", encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(clean), "BATON_ENV_FILE": str(stale)})
        self.assertEqual(r.lines, [])

    def test_unreadable_file_is_silent_not_a_crash(self):
        if os.geteuid() == 0:
            self.skipTest("root bypasses permission bits")
        with tempfile.TemporaryDirectory() as td:
            envfile = Path(td) / "env"
            envfile.write_text("export BATON=/nonexistent\n", encoding="utf-8")
            envfile.chmod(0o000)
            try:
                kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
            finally:
                envfile.chmod(0o644)
        self.assertEqual(r.lines, [])

    def test_paths_inside_the_block_that_exist_are_silent(self):
        with tempfile.TemporaryDirectory() as td:
            kept = Path(td) / "kept"
            kept.mkdir()
            envfile = Path(td) / "env"
            envfile.write_text(
                f"{kit_profile.SESSION_ENV_BEGIN}\nexport BATON={kept}\nexport CLAUDE_PROJECT_DIR={kept}\n"
                f"{kit_profile.SESSION_ENV_END}\n", encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        self.assertEqual(r.counts[kh.WARN], 0, "\n".join(r.lines))

    def test_a_baton_path_that_no_longer_exists_warns(self):
        with tempfile.TemporaryDirectory() as td:
            gone = Path(td) / "gone"  # never created
            envfile = Path(td) / "env"
            envfile.write_text(
                f"{kit_profile.SESSION_ENV_BEGIN}\nexport BATON={gone}\n{kit_profile.SESSION_ENV_END}\n",
                encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 1, text)
        self.assertIn("BATON", text)
        self.assertIn(str(gone), text)

    def test_a_project_dir_path_that_no_longer_exists_warns(self):
        with tempfile.TemporaryDirectory() as td:
            gone = Path(td) / "gone"
            envfile = Path(td) / "env"
            envfile.write_text(
                f"{kit_profile.SESSION_ENV_BEGIN}\nexport CLAUDE_PROJECT_DIR={gone}\n{kit_profile.SESSION_ENV_END}\n",
                encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 1, text)
        self.assertIn("CLAUDE_PROJECT_DIR", text)
        self.assertIn(str(gone), text)

    def test_a_baton_line_outside_the_block_warns_even_if_the_path_exists(self):
        with tempfile.TemporaryDirectory() as td:
            kept = Path(td) / "kept"
            kept.mkdir()
            envfile = Path(td) / "env"
            envfile.write_text(f"export BATON={kept}\n", encoding="utf-8")  # no block at all — stray residue
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 1, text)
        self.assertIn("outside the session-env block", text)

    def test_a_stray_baton_line_whose_path_is_gone_warns_once_with_the_delete_advice(self):
        with tempfile.TemporaryDirectory() as td:
            gone = Path(td) / "gone"
            envfile = Path(td) / "env"
            envfile.write_text(f"export BATON={gone}\n", encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 1, text)
        self.assertIn("delete the stray line", text)
        self.assertIn("does not exist", text)
        self.assertNotIn("start a new session", text)

    def test_a_stray_project_dir_line_warns_only_when_its_path_is_gone(self):
        with tempfile.TemporaryDirectory() as td:
            kept = Path(td) / "kept"
            kept.mkdir()
            gone = Path(td) / "gone"
            envfile = Path(td) / "env"
            envfile.write_text(f"export CLAUDE_PROJECT_DIR={kept}\n", encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
            self.assertEqual(r.counts[kh.WARN], 0, "\n".join(r.lines))
            envfile.write_text(f"export CLAUDE_PROJECT_DIR={gone}\n", encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 1, text)
        self.assertIn("delete the stray line", text)
        self.assertNotIn("start a new session", text)

    def test_a_quoted_path_with_a_space_is_read_as_one_path(self):
        with tempfile.TemporaryDirectory() as td:
            kept = Path(td) / "with space"
            kept.mkdir()
            envfile = Path(td) / "env"
            envfile.write_text(
                f"{kit_profile.SESSION_ENV_BEGIN}\nexport BATON='{kept}'\n{kit_profile.SESSION_ENV_END}\n",
                encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        self.assertEqual(r.counts[kh.WARN], 0, "\n".join(r.lines))

    def test_bytes_that_are_not_utf8_do_not_crash_the_check(self):
        with tempfile.TemporaryDirectory() as td:
            gone = Path(td) / "gone"
            envfile = Path(td) / "env"
            envfile.write_bytes(
                b"export OTHER=\xff\xfe\n" + f"{kit_profile.SESSION_ENV_BEGIN}\nexport BATON={gone}\n"
                f"{kit_profile.SESSION_ENV_END}\n".encode("utf-8"))
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        self.assertEqual(r.counts[kh.WARN], 1, "\n".join(r.lines))

    def test_other_file_content_never_prints(self):
        with tempfile.TemporaryDirectory() as td:
            gone = Path(td) / "gone"
            envfile = Path(td) / "env"
            envfile.write_text(
                f"export WORKSPACE_SECRET=do-not-print\n{kit_profile.SESSION_ENV_BEGIN}\nexport BATON={gone}\n"
                f"{kit_profile.SESSION_ENV_END}\n", encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 1, text)
        self.assertNotIn("do-not-print", text)

    def test_a_line_that_does_not_split_prints_none_of_its_text(self):
        with tempfile.TemporaryDirectory() as td:
            envfile = Path(td) / "env"
            envfile.write_text(f'export BATON="{td}/gone; export OTHER=do-not-print\n', encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 1, text)
        self.assertIn("`BATON=…`", text)
        self.assertNotIn("do-not-print", text)
        self.assertNotIn("does not exist", text)

    def test_a_trailing_comment_is_not_part_of_the_path(self):
        with tempfile.TemporaryDirectory() as td:
            kept = Path(td) / "kept"
            kept.mkdir()
            envfile = Path(td) / "env"
            envfile.write_text(
                f"{kit_profile.SESSION_ENV_BEGIN}\nexport BATON='{kept}' # don't print this\n"
                f"export CLAUDE_PROJECT_DIR={kept}; export OTHER=do-not-print\n{kit_profile.SESSION_ENV_END}\n",
                encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        self.assertEqual(r.lines, [])

    def test_a_value_only_a_shell_can_resolve_is_not_called_gone(self):
        with tempfile.TemporaryDirectory() as td:
            envfile = Path(td) / "env"
            envfile.write_text(
                "export CLAUDE_PROJECT_DIR=$HOME\nexport CLAUDE_PROJECT_DIR=~\nexport CLAUDE_PROJECT_DIR=rel/dir\n"
                "export CLAUDE_PROJECT_DIR=\n", encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        self.assertEqual(r.lines, [])

    def test_a_stray_project_dir_after_the_block_warns_though_its_path_exists(self):
        with tempfile.TemporaryDirectory() as td:
            kept, other = Path(td) / "kept", Path(td) / "other"
            kept.mkdir()
            other.mkdir()
            block = f"{kit_profile.SESSION_ENV_BEGIN}\nexport CLAUDE_PROJECT_DIR={kept}\n{kit_profile.SESSION_ENV_END}\n"
            envfile = Path(td) / "env"
            envfile.write_text(f"export CLAUDE_PROJECT_DIR={other}\n" + block, encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
            self.assertEqual(r.lines, [], "before the block the hook's value wins")
            envfile.write_text(block + f"export CLAUDE_PROJECT_DIR={other}\n", encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 1, text)
        self.assertIn("overrides the hook's value", text)
        self.assertIn("delete the stray line", text)

    def test_a_begin_marker_without_its_end_is_no_block(self):
        with tempfile.TemporaryDirectory() as td:
            gone = Path(td) / "gone"
            envfile = Path(td) / "env"
            envfile.write_text(f"{kit_profile.SESSION_ENV_BEGIN}\nexport BATON={gone}\n", encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 1, text)
        self.assertIn("delete the stray line", text)
        self.assertNotIn("start a new session", text)

    def test_a_line_without_export_or_with_wider_spacing_is_still_read(self):
        with tempfile.TemporaryDirectory() as td:
            envfile = Path(td) / "env"
            envfile.write_text(f"BATON={td}/gone\nexport   BATON={td}/gone\n", encoding="utf-8")
            kh, r = self.run_check({"CLAUDE_ENV_FILE": str(envfile)})
        self.assertEqual(r.counts[kh.WARN], 2, "\n".join(r.lines))


class DiskCheck(unittest.TestCase):
    """`disk_wiring()` — free-disk on `/`, `$HOME` and the scratch root, plus the top-cache sizes above
    `DISK_WARN_PCT` (a sandbox root overlay filled silently from an untended build cache; the first symptom was
    an ENOSPC inside an unrelated skill step, so kit-health looks at the machine, not only at the kit)."""

    def test_human_size(self):
        kh = load_kit_health()
        self.assertEqual(kh.human_size(0), "0B")
        self.assertEqual(kh.human_size(512), "512B")
        self.assertEqual(kh.human_size(2048), "2.0K")
        self.assertEqual(kh.human_size(5 * 1024 * 1024), "5.0M")

    def test_du_sums_file_sizes_recursively(self):
        kh = load_kit_health()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.o").write_bytes(b"x" * 100)
            (root / "sub").mkdir()
            (root / "sub" / "b.o").write_bytes(b"y" * 50)
            self.assertEqual(kh.du(root), 150)

    def test_below_threshold_is_ok_and_lists_no_caches(self):
        kh = load_kit_health()
        r = kh.Report()
        Usage = type(kh.shutil.disk_usage(Path.cwd()))  # the real namedtuple type, any real path will do
        with mock.patch.object(kh.shutil, "disk_usage", return_value=Usage(total=100, used=50, free=50)):
            kh.disk_wiring(r, targets=[("/", Path("/"))])
        text = "\n".join(r.lines)
        self.assertIn("✅", text)
        self.assertIn("50% full on `/`", text)
        self.assertEqual(r.counts[kh.WARN], 0)

    def test_above_threshold_warns_and_lists_cache_sizes_once(self):
        kh = load_kit_health()
        r = kh.Report()
        Usage = type(kh.shutil.disk_usage(Path.cwd()))
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / ".cache" / "go-build").mkdir(parents=True)
            (home / ".cache" / "go-build" / "b.o").write_bytes(b"x" * 4096)
            (home / ".npm").mkdir()  # present but empty — no size, no line
            with mock.patch.object(kh.shutil, "disk_usage", return_value=Usage(total=100, used=96, free=4)), \
                 mock.patch.object(kh.Path, "home", return_value=home):
                kh.disk_wiring(r, targets=[("/", home), ("$HOME", home / ".cache")])
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.WARN], 2)  # both targets over DISK_WARN_PCT
        self.assertIn("96% full on `/`", text)
        self.assertIn("96% full on `$HOME`", text)
        self.assertIn("go-build", text)
        self.assertIn("rm -rf ~/.cache/go-build", text)
        self.assertEqual(text.count("safe to remove"), 1)  # listed once, not once per over-threshold target
        self.assertNotIn("~/.npm`", text)  # empty cache dir: no size to report, no line at all

    def test_caches_on_another_filesystem_are_not_pointed_at(self):
        kh = load_kit_health()
        r = kh.Report()
        Usage = type(kh.shutil.disk_usage(Path.cwd()))
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / ".cache" / "go-build").mkdir(parents=True)
            (home / ".cache" / "go-build" / "b.o").write_bytes(b"x" * 4096)
            full = home / "full"
            full.mkdir()
            real_stat = os.stat

            def fake_stat(p, *a, **k):  # `full` is its own filesystem
                st = real_stat(p, *a, **k)
                if str(p).startswith(str(full)):
                    return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1) + tuple(st)[3:])
                return st
            with mock.patch.object(kh.shutil, "disk_usage", return_value=Usage(total=100, used=96, free=4)), \
                 mock.patch.object(kh.Path, "home", return_value=home), mock.patch.object(kh.os, "stat", fake_stat):
                kh.disk_wiring(r, targets=[("scratch", full)])
                text_other = "\n".join(r.lines)
                r2 = kh.Report()
                kh.disk_wiring(r2, targets=[("$HOME", home)])
        self.assertEqual(r.counts[kh.WARN], 1)
        self.assertNotIn("go-build", text_other)
        self.assertIn("go-build", "\n".join(r2.lines))


class EndedSessionScratch(unittest.TestCase):
    """Section 4 lists ended sessions' scratch dirs with sizes and `--sweep-scratch` removes exactly those —
    on throw-away scratch and content roots, never the live ones."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.root = t / "scratch"
        self.ctx = t / "ctx"
        (self.ctx / "sessions" / "archive").mkdir(parents=True)
        self.old = time.time() - 7200  # well past the default grace

        def session(dirname, name, status, size, id_only=False, archived=None, age=None):
            d = self.root / dirname
            d.mkdir(parents=True)
            (d / "blob.bin").write_bytes(b"x" * size)
            (d / "next.md").write_text("p\n")
            if not id_only:
                (d / "session-name").write_text(name + "\n")
            if name:
                row = f"---\nsession: {name}\nsession_id: {dirname}\nstatus: {status}\n---\n"
                if archived:
                    (self.ctx / "sessions" / "archive" / archived).write_text(row)
                else:
                    (self.ctx / "sessions" / f"{name}.md").write_text(row)
            t_ = self.old if age is None else age
            for p in [*d.iterdir(), d]:
                os.utime(p, (t_, t_))
        self.session = session
        session("sid-ended", "alpha-ended", "ended", 3000)
        session("sid-byid", "beta-byid", "ended", 2000, id_only=True)   # no session-name file: matched by session_id
        session("sid-archived", "gamma-arch", "ended", 1000, archived="gamma-arch.md")
        session("sid-dated", "eta-dated", "ended", 900, archived="eta-dated-20261001.md")      # gen_sessions' suffixed shape
        session("sid-dated2", "eta-dated", "ended", 800, archived="eta-dated-20261001-2.md")
        session("sid-arch-byid", "theta-id", "ended", 700, id_only=True, archived="theta-id-20261002.md")  # id found in archive/
        session("sid-live", "delta-live", "active", 5000)
        session("sid-anon", "", "", 4000)                                # never registered
        session("sid-self", "eps-self", "ended", 6000)                   # this session's own dir
        session("sid-recent", "iota-recent", "ended", 600, age=time.time())  # ended row, but still being written
        session("pid-4242", "kappa-pid", "ended", 500)
        session(f"uid-{os.getuid()}", "lambda-shared", "ended", 400)
        (self.root / "stray-link").symlink_to(t)
        self.keep = self.root / "sid-self"
        self.kh = load_kit_health()
        self.swept = ["sid-archived", "sid-arch-byid", "sid-byid", "sid-dated", "sid-dated2", "sid-ended"]
        self.kept = ["pid-4242", "sid-anon", "sid-live", "sid-recent", "sid-self", "stray-link", f"uid-{os.getuid()}"]

    def tearDown(self):
        self.tmp.cleanup()

    def gone(self):
        """Patch os.kill so every pid looks dead, except in a test that says otherwise."""
        return mock.patch.object(self.kh.os, "kill", side_effect=ProcessLookupError)

    def test_lists_ended_dirs_with_sizes_and_the_fix(self):
        r = self.kh.Report()
        with self.gone():
            self.kh.scratch_wiring(r, self.root, self.ctx, self.keep)
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[self.kh.WARN], 1)
        self.assertIn("7 ended session(s)", text)  # the six above plus the pid dir, whose process is gone
        for n in ("alpha-ended", "beta-byid", "gamma-arch", "eta-dated", "theta-id", "kappa-pid"):
            self.assertIn(f"`{n}`", text)
        for n in ("delta-live", "sid-anon", "eps-self", "iota-recent", "lambda-shared"):
            self.assertNotIn(n, text)
        self.assertIn("--sweep-scratch", text)
        self.assertIn("4 other dir(s) kept", text)  # live, unregistered, recent and shared; own dir and the symlink are not counted

    def test_all_clear_when_nothing_ended(self):
        r = self.kh.Report()
        self.kh.scratch_wiring(r, self.root / "absent", self.ctx, self.keep)
        self.assertEqual(r.counts[self.kh.WARN], 0)
        self.assertIn("no ended session", "\n".join(r.lines))

    def test_sweep_removes_only_ended_dirs(self):
        with self.gone():
            removed, failed = self.kh.sweep_scratch(self.root, self.ctx, self.keep)
        self.assertEqual(failed, [])
        self.assertEqual(sorted(n for n, _ in removed), sorted(self.swept + ["pid-4242"]))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), sorted(x for x in self.kept if x != "pid-4242"))
        self.assertTrue((self.root.parent / "ctx" / "sessions").is_dir())
        with self.gone():
            self.assertEqual(self.kh.sweep_scratch(self.root, self.ctx, self.keep), ([], []))

    def test_grace_period_keeps_a_recently_touched_dir_and_is_overridable(self):
        with self.gone():
            removed, _ = self.kh.sweep_scratch(self.root, self.ctx, self.keep)
        self.assertNotIn("sid-recent", [n for n, _ in removed])
        self.assertTrue((self.root / "sid-recent").is_dir())
        with self.gone():
            removed, _ = self.kh.sweep_scratch(self.root, self.ctx, self.keep, grace=0)
        self.assertEqual([n for n, _ in removed], ["sid-recent"])

    def test_a_file_deep_in_the_tree_counts_as_recent(self):
        deep = self.root / "sid-ended" / "pr-review" / "x" / "1"
        deep.mkdir(parents=True)
        (deep / "late.txt").write_text("fresh")  # new file, old dirs above it
        os.utime(deep.parent.parent, (self.old, self.old))
        with self.gone():
            removed, _ = self.kh.sweep_scratch(self.root, self.ctx, self.keep)
        self.assertNotIn("sid-ended", [n for n, _ in removed])

    def test_a_pid_dir_is_kept_while_its_process_lives(self):
        with mock.patch.object(self.kh.os, "kill", return_value=None) as k:
            removed, _ = self.kh.sweep_scratch(self.root, self.ctx, self.keep)
        k.assert_called_once_with(4242, 0)
        self.assertNotIn("pid-4242", [n for n, _ in removed])
        with mock.patch.object(self.kh.os, "kill", side_effect=PermissionError):  # exists, another user's
            removed, _ = self.kh.sweep_scratch(self.root, self.ctx, self.keep)
        self.assertTrue((self.root / "pid-4242").is_dir())

    def test_the_shared_uid_dir_is_never_swept_even_with_no_grace(self):
        with self.gone():
            removed, _ = self.kh.sweep_scratch(self.root, self.ctx, self.keep, grace=0)
        self.assertNotIn(f"uid-{os.getuid()}", [n for n, _ in removed])
        self.assertTrue((self.root / f"uid-{os.getuid()}").is_dir())

    def test_a_dir_that_will_not_go_is_reported_failed_not_removed(self):
        with self.gone(), mock.patch.object(self.kh.shutil, "rmtree"):  # removes nothing
            removed, failed = self.kh.sweep_scratch(self.root, self.ctx, self.keep)
        self.assertEqual(removed, [])
        self.assertEqual(sorted(n for n, _ in failed), sorted(self.swept + ["pid-4242"]))

    def test_a_live_row_beats_an_archived_one(self):
        # a resumed session re-registered: the live row says active although an old archived copy says ended
        (self.ctx / "sessions" / "archive" / "delta-live-20261001.md").write_text("---\nsession: delta-live\nstatus: ended\n---\n")
        with self.gone():
            removed, _ = self.kh.sweep_scratch(self.root, self.ctx, self.keep)
        self.assertNotIn("sid-live", [n for n, _ in removed])

    def test_an_unresolvable_own_dir_stops_the_sweep(self):
        with mock.patch.object(self.kh.kit_profile, "scratch", side_effect=self.kh.kit_profile.ScratchError("nope")), \
             mock.patch.object(self.kh.kit_profile, "session_scratch_root", return_value=self.root):
            with self.assertRaises(self.kh.kit_profile.ScratchError):
                self.kh.sweep_scratch(self.root, self.ctx)
            r = self.kh.Report()
            self.kh.scratch_wiring(r, self.root, self.ctx)
        self.assertEqual(len(list(self.root.iterdir())), 13)  # nothing was touched
        self.assertIn("cannot be resolved", "\n".join(r.lines))


class ReadOnlyRun(unittest.TestCase):
    def engine_section(self, root: Path, stamping: bool = False) -> str:
        """kit-health's section 5 alone, on a temp CONTEXT_ROOT — no gh/aws probes, no network (the workspace is
        resolved when the section runs, #91, so the section runs inside the patch)."""
        import unittest.mock
        with unittest.mock.patch.dict(os.environ, {"CONTEXT_ROOT": str(root)}):
            kh = load_kit_health()
            r = kh.Report()
            kh.sec_engine(r, stamping=stamping)
        return "\n".join(r.lines)

    def test_plain_run_never_rewrites_index(self):
        # a plain run executed `make verify index` on the live DB; now it reports the stale index instead
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".context"
            env = {k: v for k, v in os.environ.items() if k != "WORKSPACE_TZ"}
            env["CONTEXT_ROOT"] = str(root)
            subprocess.run([sys.executable, str(BIN / "kb.py"), "init", "--blank"], env=env, check=True, capture_output=True)
            (root / "repos").mkdir()
            (root / "repos" / "a.md").write_text("---\ntitle: A\ntype: epic\ndomain: repos\nstatus: active\nupdated: 2026-09-26\n---\n", encoding="utf-8")
            (root / "INDEX.md").write_text("stale by hand\n", encoding="utf-8")
            report = self.engine_section(root)
            self.assertEqual((root / "INDEX.md").read_text(encoding="utf-8"), "stale by hand\n")  # untouched
            self.assertIn("⚠️ `.context/INDEX.md` is stale", report)
            self.assertIn("a plain run never writes the DB", report)
            self.assertIn("this run re-indexes after the stamp", self.engine_section(root, stamping=True))
            # an oversized doc adds `- <path>: NNKB` notes on stderr; a stale index next to it is still the WARN, not an ERR
            (root / "repos" / "big.md").write_text("---\ntitle: Big\ntype: repo\ndomain: repos\nstatus: active\nupdated: 2026-09-26\n---\n" + "x" * 40_000 + "\n", encoding="utf-8")
            report = self.engine_section(root)
            self.assertIn("⚠️ `.context/INDEX.md` is stale", report)
            self.assertNotIn("❌ `make verify` failed", report)
            # a real schema problem is the ERR
            (root / "repos" / "bad.md").write_text("---\ntitle: Bad\ntype: novel\ndomain: repos\nstatus: active\nupdated: 2026-09-26\n---\n", encoding="utf-8")
            self.assertIn("❌ `make verify` failed", self.engine_section(root))

    def verified_store(self, tmp: str, body: str) -> Path:
        """A blank store with one active doc and a current INDEX.md, so `make verify` exits 0."""
        root = Path(tmp) / ".context"
        env = {k: v for k, v in os.environ.items() if k != "WORKSPACE_TZ"}
        env["CONTEXT_ROOT"] = str(root)
        subprocess.run([sys.executable, str(BIN / "kb.py"), "init", "--blank"], env=env, check=True, capture_output=True)
        (root / "repos").mkdir()
        (root / "repos" / "a.md").write_text("---\ntitle: A\ntype: epic\ndomain: repos\nstatus: active\nupdated: 2026-09-26\n---\n" + body + "\n", encoding="utf-8")
        subprocess.run([sys.executable, str(BIN / "gen_index.py")], env=env, check=True, capture_output=True)
        return root

    def test_a_warning_of_a_passing_verify_is_a_warn_row(self):
        # verify exits 0 on an oversized active doc and says so on stderr only; a WARN row is what turns the
        # verdict AMBER, and it keeps the fix the warning names and the doc verify lists under it
        with tempfile.TemporaryDirectory() as tmp:
            report = self.engine_section(self.verified_store(tmp, "x" * 40_000))
            self.assertIn("- ✅ `make verify`", report)
            self.assertRegex(report, r"(?m)^- ⚠️ 1 doc\(s\) over budget .*trim to keep re-reads cheap.* repos: 1 doc over budget, largest a \(\d+ KB\)")

    def test_a_passing_verify_without_warnings_adds_no_warn_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = self.engine_section(self.verified_store(tmp, "small"))
            rows = report.splitlines()
            verify_row = next(i for i, row in enumerate(rows) if row.startswith("- ✅ `make verify`"))
            self.assertTrue(rows[verify_row + 1].startswith("- ✅ "), rows[verify_row + 1])


class CtxStoreCheck(unittest.TestCase):
    """§ 5 reports whether `.context/` is an adopted ctx store, from `ctx_adapter.py adopt --check` (read-only)."""

    def check(self, rc: int, out: str) -> tuple[str, str]:
        kh = load_kit_health()
        calls = []
        def fake_sh(cmd, **kw):
            calls.append(cmd)
            return rc, out, ""
        r = kh.Report()
        with mock.patch.object(kh, "sh", fake_sh):
            kh.ctx_store(r)
        self.assertEqual(calls[0][-2:], ["adopt", "--check"])  # the probe, never the bootstrap itself
        [level] = [k for k, n in r.counts.items() if n]
        return level, r.lines[-1]

    def test_each_answer_maps_to_a_finding_with_its_fix(self):
        self.assertEqual(self.check(0, "store /x: ok: 3 docs checked")[0], "OK")
        level, line = self.check(4, "not adopted: /x is not a ctx store")
        self.assertEqual(level, "WARN")
        self.assertIn("store not adopted", line)
        self.assertIn("ctx_adapter.py adopt`", line)
        self.assertEqual(self.check(1, "")[0], "WARN")
        self.assertIn("ctx_adapter.py install", self.check(1, "")[1])
        level, line = self.check(3, "store /x: …\nfinding: SCHEMA_VIOLATION d/bad status: schema violation")
        self.assertEqual(level, "WARN")
        self.assertIn("1 finding(s)", line)
        self.assertIn("SCHEMA_VIOLATION d/bad", line)
        self.assertEqual(self.check(2, "")[0], "ERR")

    def test_a_behind_store_is_warn_naming_adopt(self):
        # exit 6: adopted and every doc validates, but the recorded digest of the kit's settings/types is
        # stale or missing (ctx_adapter.py's own `behind` — distinct from "not adopted", exit 4)
        level, line = self.check(6, "store /x: ok: 3 docs checked\nbehind: the store's settings or types "
                                    "predate the kit's — `python3 $BATON/context-db/bin/ctx_adapter.py adopt`")
        self.assertEqual(level, "WARN")
        self.assertIn("behind", line)
        self.assertIn("ctx_adapter.py adopt`", line)

    DRIFT = ("drift: resolve.key_regex is \"x\" in the store, \"y\" from the env config — `python3 "
             "$BATON/context-db/bin/ctx_adapter.py adopt` (`--replace` when this store's ctx-store.json was edited here)")

    def test_a_drifted_resolve_rule_is_warn_quoting_the_drift_and_naming_replace(self):
        # exit 7: not `behind` — a plain `adopt` keeps an edited ctx-store.json, so the advice must name --replace
        level, line = self.check(7, "store /x: ok: 3 docs checked\n" + self.DRIFT)
        self.assertEqual(level, "WARN")
        self.assertIn('drift: resolve.key_regex is "x" in the store, "y" from the env config', line)
        self.assertIn("ctx_adapter.py adopt --replace`", line)
        self.assertNotIn("store behind", line)

    def test_drift_next_to_behind_warns_for_both(self):
        r = self.run_ctx_store(7, "store /x: ok\nbehind: the store's settings or types predate the kit's — `x adopt`\n"
                                  + self.DRIFT)
        self.assertEqual(r.counts["WARN"], 2)
        self.assertIn("resolve rule drifted", r.lines[-2])
        self.assertIn("store behind", r.lines[-1])

    def test_findings_with_a_drift_line_forward_the_drift_too(self):
        r = self.run_ctx_store(3, "store /x: …\nfinding: SCHEMA_VIOLATION d/bad status: schema violation\n" + self.DRIFT)
        self.assertEqual(r.counts["WARN"], 2)
        self.assertIn("1 finding(s)", r.lines[-2])
        self.assertIn("resolve rule drifted", r.lines[-1])
        self.assertIn('drift: resolve.key_regex is "x"', r.lines[-1])
        self.assertIn("adopt --replace", r.lines[-1])

    def test_a_kept_file_is_ok_naming_it_not_a_warn(self):
        # exit 5: adopted, every doc validates, the recorded digest matches — but `ctx init --upgrade` kept a
        # locally edited store file at the last full adopt; that is a deliberate local edit, not drift to warn on
        level, line = self.check(5, "store /x: ok: 3 docs checked\ndiffers: .ctx/types/epic.json — kept (edited "
                                    "here); `ctx_adapter.py adopt --replace` takes the kit's")
        self.assertEqual(level, "OK")
        self.assertIn("`.ctx/types/epic.json`", line)
        self.assertIn("edited here and kept", line)
        self.assertIn("adopt --replace", line)

    def test_a_kept_file_with_no_differs_line_still_names_something(self):
        # belt and braces: an exit 5 whose stdout the adapter did not shape as expected still reads as OK,
        # never crashes, falling back to a generic "a store file" rather than an empty name
        level, line = self.check(5, "store /x: ok: 3 docs checked")
        self.assertEqual(level, "OK")
        self.assertIn("a store file was edited here and kept", line)

    def run_ctx_store(self, rc: int, out: str) -> "Report":
        kh = load_kit_health()
        with mock.patch.object(kh, "sh", lambda cmd, **kw: (rc, out, "")):
            r = kh.Report()
            kh.ctx_store(r)
        return r

    def test_findings_with_a_behind_line_adds_both_warns(self):
        # exit 3 (findings) must not hide a store that is also behind: both the findings WARN and the same
        # `store behind` WARN exit 6 uses reach the report
        r = self.run_ctx_store(3, "store /x: …\nfinding: SCHEMA_VIOLATION d/bad status: schema violation\n"
                                   "behind: the store's settings or types predate the kit's — "
                                   "`python3 $BATON/context-db/bin/ctx_adapter.py adopt`")
        self.assertEqual(r.counts["WARN"], 2)
        self.assertIn("1 finding(s)", r.lines[-2])
        self.assertIn("store behind", r.lines[-1])
        self.assertIn("ctx_adapter.py adopt`", r.lines[-1])

    def test_findings_without_a_behind_line_adds_only_the_findings_warn(self):
        r = self.run_ctx_store(3, "store /x: …\nfinding: SCHEMA_VIOLATION d/bad status: schema violation")
        self.assertEqual(r.counts["WARN"], 1)
        self.assertIn("1 finding(s)", r.lines[-1])
        self.assertNotIn("store behind", "\n".join(r.lines))


class SecKitSyncDedup(unittest.TestCase):
    """§ 1 (`sec_kit`) forwards every `sync-check.sh` line as a WARN — except the content-store-behind one, which
    § 5's `ctx_store` (`adopt --check` exit 6) already reports under its own fix; forwarding it from both sections
    would read as two findings for the one behind store. `sync-check.sh` itself is untouched: its own line still
    goes out exactly as before, so session registration (which reads that script directly) sees it unchanged."""

    CONTENT_STORE_LINE = ("WARN kit sync: content store predates the kit's settings/types — `python3 "
                           "$BATON/context-db/bin/ctx_adapter.py adopt` (records a fresh digest, brings the "
                           "store's settings/types forward)")
    DRIFT_LINE = ("WARN kit sync: content store's resolve rule drifted from the derived one — `ctx resolve <key>` "
                  "misses the context doc: `python3 $BATON/context-db/bin/ctx_adapter.py adopt` rewrites it")
    OTHER_LINE = "WARN kit sync: 2 local commit(s) on main that will never be pushed — main is PR-only"

    def run_sec_kit(self, sync_err: str, adopt_check: tuple[int, str, str] | None = None) -> "Report":
        kh = load_kit_health()

        def fake_sh(cmd, **kw):
            if len(cmd) > 1 and str(cmd[1]).endswith("kit_verify.py"):
                return 0, "OK\n", ""
            if cmd[0] == "sh" and str(cmd[-1]).endswith("sync-check.sh"):
                return 0, "", sync_err
            if adopt_check is not None and cmd[-2:] == ["adopt", "--check"]:
                return adopt_check
            return 0, "", ""

        r = kh.Report()
        with mock.patch.object(kh, "sh", fake_sh), \
             mock.patch.object(kh.kit_profile, "plugin_install", lambda *a, **k: None), \
             mock.patch.object(kh, "install_mode_check", lambda *a, **k: None), \
             mock.patch.object(kh, "release_check", lambda *a, **k: ("", None, False)), \
             mock.patch.object(kh, "clone_channel_report", lambda *a, **k: None), \
             mock.patch.object(kh, "review_ratio", lambda *a, **k: None):
            kh.sec_kit(r, 90)
            if adopt_check is not None:
                kh.ctx_store(r)
        return r

    def test_the_content_store_line_alone_adds_no_warn(self):
        r = self.run_sec_kit(self.CONTENT_STORE_LINE)
        self.assertEqual(r.counts["WARN"], 0)
        self.assertTrue(any("in step with origin" in ln for ln in r.lines))

    def test_another_sync_warning_still_forwards(self):
        r = self.run_sec_kit(self.CONTENT_STORE_LINE + "\n" + self.OTHER_LINE)
        self.assertEqual(r.counts["WARN"], 1)
        self.assertTrue(any("local commit(s) on main" in ln for ln in r.lines))
        self.assertFalse(any("content store predates" in ln for ln in r.lines))

    def test_a_behind_store_yields_exactly_one_warn_in_the_report(self):
        r = self.run_sec_kit(self.CONTENT_STORE_LINE, adopt_check=(
            6, "store /x: ok: 3 docs checked\nbehind: the store's settings or types predate the kit's — "
               "`python3 $BATON/context-db/bin/ctx_adapter.py adopt`", ""))
        self.assertEqual(r.counts["WARN"], 1)
        warn_lines = [ln for ln in r.lines if ln.startswith("- ⚠️")]
        self.assertEqual(len(warn_lines), 1)
        self.assertIn("store behind", warn_lines[0])

    def test_the_drift_line_alone_adds_no_warn(self):
        r = self.run_sec_kit(self.DRIFT_LINE)
        self.assertEqual(r.counts["WARN"], 0)

    def test_a_behind_and_drifted_store_yields_exactly_both_warns_once(self):
        """Exit 7 with a `behind:` line: sync-check prints both lines (§ 1 drops them), § 5 adds both WARNs."""
        r = self.run_sec_kit(self.CONTENT_STORE_LINE + "\n" + self.DRIFT_LINE, adopt_check=(
            7, "behind: the store's settings or types predate the kit's — "
               "`python3 $BATON/context-db/bin/ctx_adapter.py adopt`\n"
               "drift: resolve.fields is null in the store, [\"key\"] from the kit — "
               "`python3 $BATON/context-db/bin/ctx_adapter.py adopt`", ""))
        warn_lines = [ln for ln in r.lines if ln.startswith("- ⚠️")]
        self.assertEqual(r.counts["WARN"], 2, warn_lines)
        self.assertTrue(any("store behind" in ln for ln in warn_lines))
        self.assertTrue(any("store resolve rule drifted" in ln for ln in warn_lines))
        self.assertFalse(any("content store" in ln for ln in r.lines))


GOOD_SHA = "ab" * 32  # a made-up 64-hex wheel sha256, not a real ctx-store wheel's — only its shape matters here
OTHER_SHA = "cd" * 32
GOOD_PIN = f"version 0.4.0\nwheel ctx_store-0.4.0-py3-none-any.whl\nsha256 {GOOD_SHA}"


class CtxPinCheck(unittest.TestCase):
    """§ 5 also checks the ctx AT THE PIN, not just whether `.context/` is adopted: `where` finds the pinned
    executable (never installs it), then `<ctx> --version` is run directly and compared against the API
    `ctx_adapter.py version`'s second line names — no adopted store is needed for either call. Once the api
    matches, `ctx_adapter.py pin` reports the release and wheel digest the install at the pin recorded — also
    read-only, no second download — and is folded into the same single finding."""

    def check(self, **answers) -> tuple[str, str]:
        kh = load_kit_health()

        def fake_sh(cmd, **kw):
            if cmd[-1] == "version":
                return answers.get("adapter_version", (0, f"0.4.0\napi 1\nsha256 {GOOD_SHA}", ""))
            if cmd[-1] == "where":
                return answers.get("where", (0, "/opt/ctx", ""))
            if cmd[-1] == "--version":
                return answers.get("ctx_version", (0, "ctx 0.4.0 (api 1)", ""))
            if cmd[-1] == "pin":
                return answers.get("pin", (0, GOOD_PIN, ""))
            raise AssertionError(cmd)

        r = kh.Report()
        with mock.patch.object(kh, "sh", fake_sh), mock.patch.dict(os.environ, {"KIT_CTX": ""}):
            if "kit_ctx" in answers:
                os.environ["KIT_CTX"] = answers["kit_ctx"]
            kh.ctx_pin_check(r)
        [level] = [k for k, n in r.counts.items() if n]
        return level, r.lines[-1]

    def test_a_matching_install_is_ok(self):
        level, line = self.check()
        self.assertEqual(level, "OK")
        self.assertIn("api 1", line)
        self.assertIn(f"0.4.0 wheel sha256 {GOOD_SHA} verified", line)

    def test_pin_missing_is_a_warning_with_the_fix(self):
        level, line = self.check(where=(1, "", "not installed"))
        self.assertEqual(level, "WARN")
        self.assertIn("ctx_adapter.py install && ", line)
        self.assertIn("ctx_adapter.py adopt`", line)

    def test_a_different_api_is_a_warning_naming_both(self):
        level, line = self.check(ctx_version=(0, "ctx 0.3.0 (api 0)", ""))
        self.assertEqual(level, "WARN")
        self.assertIn("api 0", line)
        self.assertIn("expects api 1", line)
        self.assertIn("remove `", line)  # `install` keeps a usable copy at the pin: removing it is part of the fix
        self.assertIn("ctx_adapter.py adopt`", line)

    def test_a_different_api_under_kit_ctx_names_the_override(self):
        level, line = self.check(kit_ctx="/opt/other/ctx", ctx_version=(0, "ctx 9.0.0 (api 2)", ""))
        self.assertEqual(level, "WARN")
        self.assertIn("`KIT_CTX` points at it", line)
        self.assertNotIn("install &&", line)  # install would not clear it: KIT_CTX overrides the pin

    def test_unparseable_ctx_version_output_is_a_warning(self):
        level, line = self.check(ctx_version=(0, "garbage", ""))
        self.assertEqual(level, "WARN")
        self.assertIn("api none", line)

    def test_matching_api_under_kit_ctx_skips_the_digest_check(self):
        # the install record describes the pinned cache, not whatever KIT_CTX points at — irrelevant here
        level, line = self.check(kit_ctx="/opt/other/ctx", pin=(1, "", "should not be called"))
        self.assertEqual(level, "OK")
        self.assertNotIn("sha256", line)

    def test_no_record_is_a_warning_the_install_predates_the_check(self):
        level, line = self.check(pin=(1, "", "no install record"))
        self.assertEqual(level, "WARN")
        self.assertIn("api 1", line)
        self.assertIn("no wheel digest recorded", line)
        self.assertIn("remove `/opt`", line)  # `install` alone returns the copy at the pin untouched
        self.assertIn("ctx_adapter.py adopt`", line)

    def test_a_stale_digest_is_a_warning_naming_both(self):
        level, line = self.check(pin=(0, GOOD_PIN.replace(GOOD_SHA, OTHER_SHA), ""))
        self.assertEqual(level, "WARN")
        self.assertIn(f"sha256 {OTHER_SHA}", line)
        self.assertIn(f"now pins 0.4.0 with sha256 {GOOD_SHA}", line)
        self.assertIn("remove `/opt`", line)

    def test_a_stale_version_is_a_warning_too(self):
        level, line = self.check(pin=(0, GOOD_PIN.replace("version 0.4.0", "version 0.3.9"), ""))
        self.assertEqual(level, "WARN")
        self.assertIn("this install is 0.3.9", line)
        self.assertIn("remove `/opt`", line)

    def test_an_adapter_without_a_digest_pin_names_the_constant_not_a_reinstall(self):
        level, line = self.check(adapter_version=(0, "0.4.0\napi 1\nsha256 ", ""), pin=(1, "", "not called"))
        self.assertEqual(level, "WARN")
        self.assertIn("`CTX_WHEEL_SHA256` is empty", line)
        self.assertNotIn("install &&", line)  # no fetch can verify against a pin that is not there


class TemplateOverrideCheck(unittest.TestCase):
    """§5 (engine): an environment's `_templates/<type>.md` override must not drop a `## ` heading its type
    declares in `sections` — a throwaway `ctx-store/types` + env-store fixture (never the live kit's types
    or template overrides), the `ConfigSection`/`StoreCase` pattern test_kb_store.py uses."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.types_dir = Path(self.tmp.name) / "types"
        self.types_dir.mkdir()
        self.templates_dir = Path(self.tmp.name) / "env_templates"
        self.templates_dir.mkdir()
        self.kh = load_kit_health()
        self._saved = (self.kh.type_template.TYPES_DIR, self.kh.kit_profile.TEMPLATES_DIR)
        self.kh.type_template.TYPES_DIR = self.types_dir
        self.kh.kit_profile.TEMPLATES_DIR = self.templates_dir

    def tearDown(self):
        self.kh.type_template.TYPES_DIR, self.kh.kit_profile.TEMPLATES_DIR = self._saved
        self.tmp.cleanup()

    def write_type(self, sections: list[str], log_section: str | None = None) -> None:
        data: dict = {"sections": sections}
        if log_section is not None:
            data["log"] = {"section": log_section}
        (self.types_dir / "widget.json").write_text(json.dumps(data), encoding="utf-8")

    def run_check(self) -> tuple[str | None, str]:
        r = self.kh.Report()
        self.kh.template_override_check(r)
        levels = [k for k, n in r.counts.items() if n]
        return (levels[0] if levels else None), (r.lines[-1] if r.lines else "")

    def test_no_override_is_silent(self):
        self.write_type(["Goal"])
        level, line = self.run_check()
        self.assertIsNone(level)
        self.assertEqual(line, "")

    def test_a_type_with_no_declared_sections_is_never_checked(self):
        self.write_type([])
        (self.templates_dir / "widget.md").write_text("## Nothing\n", encoding="utf-8")
        level, _line = self.run_check()
        self.assertIsNone(level)

    def test_override_keeping_every_section_is_ok(self):
        self.write_type(["Goal", "Notes"])
        (self.templates_dir / "widget.md").write_text("## Goal\n\n## Notes\n", encoding="utf-8")
        level, line = self.run_check()
        self.assertEqual(level, "OK")
        self.assertIn("widget", line)

    def test_override_dropping_a_section_warns_naming_it_and_the_fix(self):
        self.write_type(["Goal", "Notes"])
        (self.templates_dir / "widget.md").write_text("## Goal\n", encoding="utf-8")
        level, line = self.run_check()
        self.assertEqual(level, "WARN")
        self.assertIn("Notes", line)
        self.assertIn("widget", line)
        self.assertIn("fall back to the engine template", line)

    def test_override_with_a_section_only_inside_fenced_code_warns(self):
        self.write_type(["Goal", "Notes"])
        (self.templates_dir / "widget.md").write_text("## Goal\n\n```\n## Notes\n```\n", encoding="utf-8")
        level, line = self.run_check()
        self.assertEqual(level, "WARN")
        self.assertIn("drops Notes", line)

    def test_override_naming_a_section_twice_warns(self):
        self.write_type(["Goal", "Notes"])
        (self.templates_dir / "widget.md").write_text("## Goal\n\n## Notes\n\n## Goal\n", encoding="utf-8")
        level, line = self.run_check()
        self.assertEqual(level, "WARN")
        self.assertIn("Goal more than once", line)

    def test_an_override_that_cannot_be_read_warns_instead_of_crashing(self):
        self.write_type(["Goal"])
        (self.templates_dir / "widget.md").write_bytes(b"## Goal\n\xff\xfe\n")
        level, line = self.run_check()
        self.assertEqual(level, "WARN")
        self.assertIn("cannot be read", line)


class ConfigSection(unittest.TestCase):
    """kit-health § 3 (config) on a throw-away store — never the live one (kb.ENV / kit_profile.ENV_DIR
    patched directly, the StoreCase pattern test_kb_store.py uses)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = Path(self.tmp.name) / "reference" / "env"
        self._saved = (kb.ENV, kit_profile.ENV_DIR)
        kb.ENV = self.env
        kit_profile.ENV_DIR = self.env
        kb.init_blank()
        kit_profile.env_config.cache_clear()
        kit_profile.load.cache_clear()

    def tearDown(self):
        kb.ENV, kit_profile.ENV_DIR = self._saved
        kit_profile.env_config.cache_clear()
        kit_profile.load.cache_clear()
        self.tmp.cleanup()

    def config_report(self) -> str:
        # sec_config reads through `kit_profile.get` (cached, zero-arg) — clear so it sees this test's store,
        # never a prior test's cached one, and clear again after so the next test starts clean too.
        kit_profile.env_config.cache_clear()
        kit_profile.load.cache_clear()
        try:
            kh = load_kit_health()
            r = kh.Report()
            kh.sec_config(r)
            return "\n".join(r.lines)
        finally:
            kit_profile.env_config.cache_clear()
            kit_profile.load.cache_clear()

    def test_disagreeing_deprecated_slack_enabled_warns_loudly(self):
        # one flag per capability: `systems.slack` is the single source pr-open and every other reader gate on now — a store that
        # still carries the retired `slack.enabled` and disagrees with `systems.slack` is exactly the split read
        # this refactor closes; kit-health must say so loudly, not just note the leftover key.
        cfg = kb.load_config()
        cfg["slack"]["enabled"] = True
        cfg["systems"]["slack"] = False
        kb.save_config(cfg)
        report = self.config_report()
        self.assertIn("slack.enabled", report)
        self.assertIn("systems.slack", report)
        self.assertIn("DISAGREE", report)

    def test_agreeing_deprecated_key_still_warns_but_not_loudly(self):
        cfg = kb.load_config()
        cfg["github"]["signed_commits"] = True
        cfg["systems"]["signed_commits"] = True
        kb.save_config(cfg)
        report = self.config_report()
        self.assertIn("github.signed_commits", report)
        self.assertIn("systems.signed_commits", report)
        self.assertNotIn("DISAGREE", report)

    def test_clean_store_has_no_deprecated_key_warning(self):
        self.assertNotIn("deprecated", self.config_report())


class ReviewFindings(unittest.TestCase):
    """the fixed finding shape is counted per level and rule — resolved thread = acted on, open = dismissed."""

    def test_finding_stats_counts_only_bot_findings_in_shape(self):
        kh = load_kit_health()

        def th(body, resolved, login="claude"):
            return {"isResolved": resolved, "comments": {"nodes": [{"author": {"login": login}, "body": body}]}}
        prs = [{"number": 1, "reviewThreads": {"nodes": [
                    th("[STOP] skills/x/SKILL.md:12 — names a workplace (REVIEW.md § 2.1)", True),
                    th("[WARN] setup.sh:40 — is the emptiness meaningful? (REVIEW.md § 2.3)", False),
                    th("[NIT] README.md:3 — typo (REVIEW.md § 3)", True),
                    th("free-form comment without the shape", False),
                    th("[STOP] a.md:1 — from a human, not the bot (x)", False, login="someone")]}},
               {"number": 2, "reviewThreads": {"nodes": [th("**WARN** — old style", False), th("  [WARN] b.sh:2 — no rule given", False)]}}]
        st = kh.finding_stats(prs)
        self.assertEqual((st["prs"], st["findings"], st["acted"], st["dismissed"]), (2, 4, 2, 2))
        self.assertEqual(st["levels"]["STOP"], {"acted": 1, "dismissed": 0})
        self.assertEqual(st["levels"]["WARN"], {"acted": 0, "dismissed": 2})
        self.assertEqual(st["rules"]["REVIEW.md § 2.3"], {"acted": 0, "dismissed": 1})
        self.assertEqual(st["rules"]["unnamed rule"], {"acted": 0, "dismissed": 1})
        self.assertEqual(kh.finding_stats([]), {"prs": 0, "findings": 0, "acted": 0, "dismissed": 0, "levels": {}, "rules": {}})

    def test_review_ratio_is_silent_without_gh_or_remote(self):
        kh = load_kit_health()
        r = kh.Report()
        with mock.patch.object(kh.shutil, "which", return_value=None):
            kh.review_ratio(r)
        self.assertEqual(r.lines, [])


class Seeds(unittest.TestCase):
    """a seeded copy older than its template's last commit is stale; the check never reads git when a time function
    is injected, and a missing file on either side is not stale."""

    def test_stale_seeds_compares_template_commit_time_with_copy_mtime(self):
        kh = load_kit_health()
        with tempfile.TemporaryDirectory() as tmp:
            tpl = Path(tmp) / "tpl.md"; copy = Path(tmp) / "copy.md"; missing = Path(tmp) / "none.md"
            tpl.write_text("t\n"); copy.write_text("c\n")
            os.utime(copy, (1_000_000_000, 1_000_000_000))
            pairs = [(tpl, copy), (tpl, missing)]
            self.assertEqual(kh.stale_seeds(pairs, template_time=lambda p: 2_000_000_000), ([(tpl, copy)], []))
            self.assertEqual(kh.stale_seeds(pairs, template_time=lambda p: 0), ([], [(tpl, copy)]))  # no git: not compared, never "fresh"
            self.assertEqual(kh.stale_seeds(pairs, template_time=lambda p: 999_999_999), ([], []))
            self.assertEqual(len(kh.seed_pairs()), 4)
            r = kh.Report()
            with mock.patch.object(kh, "stale_seeds", return_value=([], [(tpl, copy)])):
                kh.seed_wiring(r)
            self.assertTrue(any("not checked" in l for l in r.lines) and not any("not older" in l for l in r.lines))


class PrReviewExampleUnchanged(unittest.TestCase):
    """The kit's own `pr-review/config.example.json` is never the file a user edits — `setup.sh` seeds a copy
    at `.context/state/pr-review/config.json` once and the skill reads that copy — so an edited example is a
    no-op mistake that shows up as a kit diff; kit-health flags it like a leak."""

    def test_the_kits_own_example_still_holds_its_placeholders(self):
        kh = load_kit_health()
        self.assertEqual(kh.pr_review_example_edited(), [])

    def test_a_hand_edited_example_is_flagged_by_key(self):
        kh = load_kit_health()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.example.json"
            p.write_text(json.dumps({"sweep_repos": ["acme/real-repo"]}), encoding="utf-8")
            self.assertEqual(kh.pr_review_example_edited(p), ["sweep_repos"])
            p.write_text(json.dumps({"sweep_repos": ["<org>/<repo-a>"]}), encoding="utf-8")
            self.assertEqual(kh.pr_review_example_edited(p), [])

    def test_a_fact_key_put_back_into_the_example_is_flagged(self):
        # #48: login / owner / bots / owner_teams are facts read through kit_profile.py review-facts, never config keys
        kh = load_kit_health()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.example.json"
            p.write_text(json.dumps({"login": "<x>", "bots": [], "auto_approve": {"owner_teams": []}}), encoding="utf-8")
            self.assertEqual(kh.pr_review_example_edited(p), ["login", "bots", "auto_approve.owner_teams"])

    def test_missing_or_unparseable_example_is_not_flagged(self):
        kh = load_kit_health()
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "none.json"
            self.assertEqual(kh.pr_review_example_edited(missing), [])
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            self.assertEqual(kh.pr_review_example_edited(bad), [])


class Verdict(unittest.TestCase):
    """the stamp refuses on un-accepted leak hits, the value scan skips common-word kinds and short plain words,
    every reported value is redacted, the changed-units list comes from git."""

    def test_may_stamp_needs_no_errors_and_no_leak_hits(self):
        kh = load_kit_health()
        r = kh.Report()
        self.assertTrue(kh.may_stamp(r))
        r.leak_hits = 1
        self.assertFalse(kh.may_stamp(r))
        r.leak_hits = 0; r.add(kh.ERR, "x", "boom")
        self.assertFalse(kh.may_stamp(r))

    def test_keep_value_skips_common_kinds_short_words_and_placeholders(self):
        kh = load_kit_health()
        common = {"github.person", "github.team"}
        self.assertFalse(kh.keep_value("Mark", "github.person", common))         # common-word kind, plain single word
        self.assertFalse(kh.keep_value("Marianne", "github.person", common))     # long, still one plain word in a common-word kind
        self.assertTrue(kh.keep_value("First Last", "github.person", common))    # a space: the display name is scanned
        self.assertTrue(kh.keep_value("acme-platform", "github.team", common))   # a hyphen: the team slug is scanned
        self.assertFalse(kh.keep_value("data", "github.label-set", common))      # a plain word under six letters, any kind
        self.assertFalse(kh.keep_value("<owner>", "tracker.repos", common))
        self.assertFalse(kh.keep_value("12345", "aws.account", common))          # short number
        self.assertTrue(kh.keep_value("acme-platform", "slack.channel", common))
        self.assertTrue(kh.keep_value("C0" + "AB12CD3", "slack.channel", common))  # an id from four chars
        self.assertFalse(kh.keep_value("Mark", "slack.user", common))            # a short plain word, kind not flagged
        self.assertTrue(kh.keep_value("acme", ""))                               # a config/identity value keeps the four-char floor
        self.assertTrue(kh.keep_value("Mark", ""))
        self.assertEqual(kh.common_word_kinds() >= {"github.person", "github.team", "github.label-set"}, True)

    def test_fresh_personal_store_does_not_flood_the_scan(self):
        # #118: `setup.sh --personal` lists every `gh repo list` repo; a `config` repo must not make the word a leak,
        # and the user's own login in the kit's `<owner>/<repo>` address is not a colleague login
        kh = load_kit_health()
        cfg = {"github": {"display_names": {"octo-maint": "Octo"}},
               "tracker": {"repos": ["octo-maint/config", "octo-maint/secret-bot"]}}
        with mock.patch.object(kh.kb, "all_facts", return_value={}), \
             mock.patch.object(kh.kit_profile, "load", return_value=cfg), \
             mock.patch.object(kh, "kit_dependencies", return_value=frozenset({"ai-baton"})), \
             mock.patch.object(kh, "identity_env", return_value={}):
            pats, errors = kh.configured_values()
        self.assertEqual(errors, [])

        def hits(line: str) -> list[str]:
            return [what for rx, what in pats if rx.search(line)]
        self.assertEqual(hits("read the pr-review config first"), [])
        self.assertEqual(hits("claude plugin marketplace add octo-maint/ai-baton"), [])
        self.assertIn("tracker.repos", hits("clone octo-maint/config"))              # the full slug still scans
        self.assertIn("tracker.repos (repo name)", hits("the secret-bot runbook"))   # a distinctive name still scans
        self.assertIn("colleague login (github.display_names)", hits("ask octo-maint"))

    def test_leaks_markers_join_the_value_scan(self):
        # #95: `leaks.markers` carries what no generic shape knows (a sandbox product's CLI, a team name)
        kh = load_kit_health()
        cfg = {"leaks": {"markers": ["widgetbox-cli", "ab"]}}
        with mock.patch.object(kh.kb, "all_facts", return_value={}), \
             mock.patch.object(kh.kit_profile, "load", return_value=cfg), \
             mock.patch.object(kh, "identity_env", return_value={}):
            pats, errors = kh.configured_values()
        self.assertEqual(errors, [])
        hits = lambda line: [what for rx, what in pats if rx.search(line)]
        self.assertEqual(hits("run widgetbox-cli first"), ["leaks.markers"])
        self.assertEqual(hits("ab testing"), [])  # a marker under four characters would match everywhere: skipped

    def test_redact_names_the_kind_and_two_characters(self):
        kh = load_kit_health()
        self.assertEqual(kh.redact("Slack channel/DM id", "C0" + "AB12CD3EF"), "Slack channel/DM id:C0…")
        self.assertEqual(kh.redact("env fact `slack.channel`", "team-alerts"), "slack.channel:te…")
        self.assertEqual(kh.redact("tracker.repos (repo name)", "ab"), "tracker.repos:…")
        self.assertNotIn("AB12CD3EF", kh.redact("Slack channel/DM id", "C0" + "AB12CD3EF"))

    def test_codeowners_names_the_kit_owner_without_a_leak(self):
        # #5: the maintainer's `@<owner>` in .github/CODEOWNERS is the kit's own config; another login there, or the
        # owner's handle in any other file, is still a hit
        kh = load_kit_health()
        with mock.patch.object(kh, "identity_env", return_value={"WORKSPACE_GITHUB_LOGIN": "octo-maint"}):
            (rx, _what), = kh.identity_values()

        def hit(frel: str, line: str, owner: str = "octo-maint") -> bool:
            m = rx.search(line)
            return bool(m) and not kh.kit_owner_handle(frel, line, m, owner)
        self.assertFalse(hit(".github/CODEOWNERS", "/.github/workflows/ @octo-maint"))
        self.assertFalse(hit(".github/CODEOWNERS", "/.github/CODEOWNERS @Octo-Maint"))
        self.assertTrue(hit(".github/CODEOWNERS", "/.github/ @octo-maint", owner="someone-else"))  # not the kit's owner
        self.assertTrue(hit(".github/CODEOWNERS", "# maintainer: octo-maint"))                   # not an owner entry
        self.assertTrue(hit("docs/contributing.md", "ask @octo-maint"))                          # not CODEOWNERS
        self.assertTrue(hit(".github/CODEOWNERS", "/.github/ @octo-maint", owner=""))            # owner unknown

    def test_header_time_is_the_users_local_date(self):
        # #12: 01:04 UTC is still the previous evening at UTC-4 — the header names the day the log slug names (a
        # fixed-offset zone: a real zone name in a kit file is a leak shape)
        from zoneinfo import ZoneInfo
        kh = load_kit_health()
        minus4 = kh.dt.timezone(kh.dt.timedelta(hours=-4), "EDT")
        at = kh.dt.datetime(2026, 9, 27, 1, 4, tzinfo=kh.dt.timezone.utc)
        with mock.patch.object(kh.kit_profile, "zone", return_value=(minus4, "")):
            self.assertEqual(kh.header_time(at), "2026-09-26 21:04 EDT")
        with mock.patch.object(kh.kit_profile, "zone", return_value=(ZoneInfo("UTC"), " (UTC — WORKSPACE_TZ 'Mars/Base' unknown)")):
            self.assertEqual(kh.header_time(at), "2026-09-27 01:04 UTC (UTC — WORKSPACE_TZ 'Mars/Base' unknown)")

    def test_changed_units_groups_by_skill_dir(self):
        kh = load_kit_health()
        with mock.patch.object(kh, "sh", return_value=(0, "skills/a/SKILL.md\nskills/a/run.sh\nagents/t.md\nWORKSPACE.md\n", "")):
            self.assertEqual(kh.changed_units("abc"), ["skills/a", "agents/t.md", "WORKSPACE.md"])
        with mock.patch.object(kh, "sh", return_value=(128, "", "unknown revision")):
            self.assertIsNone(kh.changed_units("abc"))  # not "nothing changed": the caller reports it as unknown
        with mock.patch.object(kh, "sh", return_value=(0, "", "")):
            self.assertEqual(kh.changed_units("abc"), [])

    def test_changed_units_remote_reads_the_compare_api(self):
        # #13: a plugin install has no git history — GitHub's compare API names the changed files, grouped the same way
        kh = load_kit_health()
        files = "skills/a/SKILL.md\nskills/a/run.sh\ncontext-db/bin/kb.py\nagents/t.md\nWORKSPACE.md\nREADME.md\n"
        with mock.patch.object(kh.shutil, "which", return_value="/usr/bin/gh"), \
             mock.patch.object(kh, "sh", return_value=(0, files, "")) as sh:
            self.assertEqual(kh.changed_units_remote("octo/kit", "aaa", "bbb"), ["skills/a", "agents/t.md", "WORKSPACE.md"])
        self.assertEqual(sh.call_args[0][0][:3], ["gh", "api", "repos/octo/kit/compare/aaa...bbb"])
        with mock.patch.object(kh.shutil, "which", return_value="/usr/bin/gh"), \
             mock.patch.object(kh, "sh", return_value=(1, "", "HTTP 404")):
            self.assertIsNone(kh.changed_units_remote("octo/kit", "aaa", "bbb"))  # offline / unknown commit: unknown
        with mock.patch.object(kh.shutil, "which", return_value=None):
            self.assertIsNone(kh.changed_units_remote("octo/kit", "aaa", "bbb"))  # no gh
        self.assertIsNone(kh.changed_units_remote("", "aaa", "bbb"))            # repo unknown

    def test_plugin_stamp_lists_remote_units(self):
        kh = load_kit_health()
        r = kh.Report()
        plugin = {"repo": "octo/kit", "commit": "b" * 40, "version": "1.0.0"}
        with mock.patch.object(kh, "read_health", return_value={"kit_commit": "a" * 40, "last_green": "x"}), \
             mock.patch.object(kh, "sh", return_value=(128, "", "no git")), \
             mock.patch.object(kh, "kit_head", return_value="b" * 40), \
             mock.patch.object(kh.kit_profile, "plugin_install", return_value=plugin), \
             mock.patch.object(kh, "changed_units_remote", return_value=["skills/a"]) as remote:
            kh.sec_stamp(r, "env")
        remote.assert_called_once_with("octo/kit", "a" * 40, "b" * 40)
        self.assertTrue(any("re-reads these): `skills/a`" in ln for ln in r.lines), r.lines)
        r = kh.Report()
        with mock.patch.object(kh, "read_health", return_value={"kit_commit": "b" * 40, "last_green": "x"}), \
             mock.patch.object(kh, "sh", return_value=(128, "", "no git")), \
             mock.patch.object(kh, "kit_head", return_value="b" * 40), \
             mock.patch.object(kh.kit_profile, "plugin_install", return_value=plugin):
            kh.sec_stamp(r, "env")
        self.assertTrue(any("= HEAD" in ln for ln in r.lines) and any("nothing to re-read" in ln for ln in r.lines), r.lines)


class Release(unittest.TestCase):
    """#33: § 1 warns when a newer kit release is out, with the update command for the install mode; a lookup that
    fails is an informational `latest release unknown` line, never a ✅."""
    PLUGIN = {"repo": "owner/kit", "commit": "", "version": "0.2.2", "updated": ""}

    def plugin_run(self, sh_result, gh="/usr/bin/gh"):
        kh = load_kit_health()
        r = kh.Report()
        with mock.patch.object(kh.shutil, "which", return_value=gh), \
             mock.patch.object(kh, "sh", return_value=sh_result) as sh:
            kh.release_check(r, dict(self.PLUGIN), "plugin")
        return kh, r, sh

    def test_plugin_newer_release_warns_with_the_update_command(self):
        out = '{"tagName": "v0.3.0", "publishedAt": "2026-09-27T10:00:00Z", "url": "https://example.invalid/r/v0.3.0"}'
        kh, r, sh = self.plugin_run((0, out, ""))
        self.assertEqual(sh.call_args[0][0][:5], ["gh", "release", "view", "-R", "owner/kit"])
        self.assertEqual(r.counts[kh.WARN], 1, r.lines)
        text = r.findings[0][2]
        for part in ("v0.3.0 available", "installed v0.2.2", "published 2026-09-27", "claude plugin marketplace update ai-baton-kit",
                     "claude plugin update ai-baton@ai-baton-kit", "restart", "https://example.invalid/r/v0.3.0"):
            self.assertIn(part, text)

    def test_plugin_up_to_date_is_ok(self):
        kh, r, _ = self.plugin_run((0, '{"tagName": "v0.2.2", "publishedAt": "", "url": ""}', ""))
        self.assertEqual((r.counts[kh.OK], r.counts[kh.WARN]), (1, 0), r.lines)
        self.assertIn("v0.2.2 = latest release", r.lines[-1])

    def test_plugin_lookup_failure_is_unknown_never_ok(self):
        for result, gh in (((1, "", "HTTP 401: Bad credentials"), "/usr/bin/gh"), ((0, "", ""), None), ((0, "not json", ""), "/usr/bin/gh")):
            kh, r, _ = self.plugin_run(result, gh)
            self.assertEqual((r.counts[kh.OK], r.counts[kh.WARN], r.counts[kh.ERR]), (0, 0, 0), r.lines)
            self.assertIn("latest release unknown", r.lines[-1])
        self.assertIn("`gh` not installed", self.plugin_run((0, "", ""), None)[1].lines[-1])

    def test_plugin_non_version_latest_tag_is_unknown_not_a_crash(self):
        kh, r, _ = self.plugin_run((0, '{"tagName": "v0.3.0-rc1", "publishedAt": "", "url": ""}', ""))
        self.assertEqual((r.counts[kh.OK], r.counts[kh.WARN], r.counts[kh.ERR]), (0, 0, 0), r.lines)
        self.assertIn("cannot compare", r.lines[-1])

    def clone_run(self, remote, describe="v0.2.2", mode="clone"):
        kh = load_kit_health()
        r = kh.Report()

        def fake(cmd, *a, **kw):
            if "ls-remote" in cmd:
                return remote
            if "describe" in cmd:
                return (0, describe, "") if describe else (128, "", "No names found")
            return (0, "", "")
        with mock.patch.object(kh, "sh", side_effect=fake):
            kh.release_check(r, None, mode)
        return kh, r

    def test_clone_newer_tag_on_origin_warns_with_claude_sync(self):
        tags = "a\trefs/tags/v0.2.2\nb\trefs/tags/v0.10.0\nc\trefs/tags/v0.9.1\nd\trefs/tags/vnext\n"
        kh, r = self.clone_run((0, tags, ""))
        self.assertEqual(r.counts[kh.WARN], 1, r.lines)
        self.assertIn("v0.10.0 available (installed v0.2.2)", r.findings[0][2])  # numeric, not lexical, order
        self.assertIn("make claude_sync", r.findings[0][2])

    def test_clone_up_to_date_and_unknown(self):
        kh, r = self.clone_run((0, "a\trefs/tags/v0.2.2\n", ""))
        self.assertEqual((r.counts[kh.OK], r.counts[kh.WARN]), (1, 0), r.lines)
        kh, r = self.clone_run((128, "", "fatal: unable to access origin"))
        self.assertEqual(r.counts[kh.OK] + r.counts[kh.WARN], 0, r.lines)
        self.assertIn("latest release unknown", r.lines[-1])
        kh, r = self.clone_run((0, "a\trefs/tags/v0.2.2\n", ""), describe="")
        self.assertEqual(r.counts[kh.OK] + r.counts[kh.WARN], 0, r.lines)
        self.assertIn("cannot compare", r.lines[-1])

    def test_dev_checkout_updates_with_git_pull_not_claude_sync(self):
        # #34: the update command comes from the mode table — a dev checkout follows its own branch
        kh, r = self.clone_run((0, "a\trefs/tags/v0.3.0\n", ""), mode="dev-checkout")
        self.assertEqual(r.counts[kh.WARN], 1, r.lines)
        text = r.findings[0][2]
        self.assertIn(f"git -C {kh.KIT} pull --ff-only", text)
        self.assertNotIn("run `make claude_sync`", text)


class CloneChannelReport(unittest.TestCase):
    """A clone install's channel, installed tag and held preview (`.sync-preview`, shown verbatim — it
    already names the tag and the apply command); the durable mark in `.sync-unverified` (not `.sync-status`,
    which only carries the word for the one run that applied it) gets its own WARN naming the hand-verify
    command."""

    def run_report(self, channel_rc=1, channel_out="", describe="v0.3.0", preview_text=None, status_text=None,
                   unverified_text=None, head="abc1234"):
        kh = load_kit_health()
        with tempfile.TemporaryDirectory() as tmp:
            kh.KIT = Path(tmp)
            if preview_text is not None:
                (kh.KIT / ".sync-preview").write_text(preview_text, encoding="utf-8")
            if status_text is not None:
                (kh.KIT / ".sync-status").write_text(status_text, encoding="utf-8")
            if unverified_text is not None:
                (kh.KIT / ".sync-unverified").write_text(unverified_text, encoding="utf-8")
            r = kh.Report()

            def fake(cmd, *a, **kw):
                if "config" in cmd:
                    return (channel_rc, channel_out, "")
                if "describe" in cmd:
                    return (0, describe, "") if describe else (128, "", "no tag")
                if "remote" in cmd:
                    return (0, "https://github.com/example/kit.git", "")
                if "rev-parse" in cmd:
                    return (0, head + "\n", "") if head else (128, "", "not a git repository")
                return (0, "", "")
            with mock.patch.object(kh, "sh", side_effect=fake):
                kh.clone_channel_report(r)
            return kh, r

    def test_channel_tag_and_held_preview_are_shown(self):
        preview = "release v0.4.0 held — `make claude_sync` applies it (or `sh sync.sh --accept`)\n\ncommits:\n...\n"
        kh, r = self.run_report(describe="v0.3.0", preview_text=preview)
        self.assertEqual(len(r.lines), 1, r.lines)
        line = r.lines[0]
        self.assertIn("channel: release tags (default)", line)
        self.assertIn("installed release: `v0.3.0`", line)
        self.assertIn("release v0.4.0 held", line)
        self.assertIn("make claude_sync", line)

    def test_main_channel_is_named(self):
        kh, r = self.run_report(channel_rc=0, channel_out="main", describe="v0.2.0")
        self.assertIn("`main` (tracks origin/main directly)", r.lines[0])

    def test_no_preview_is_silent_about_holding(self):
        kh, r = self.run_report(describe="v0.3.0")
        self.assertNotIn("held", r.lines[0])

    def test_unverified_last_sync_warns_with_the_hand_verify_command(self):
        kh, r = self.run_report(describe="v0.3.0", unverified_text="abc1234 unverified (offline, no gh)\n")
        self.assertEqual(r.counts[kh.WARN], 1, r.lines)
        text = r.findings[0][2]
        self.assertIn("unverified (offline, no gh)", text)
        self.assertIn("gh attestation verify", text)
        self.assertIn("gh release download", text)
        self.assertIn("example/kit", text)
        self.assertIn("make claude_sync", text)

    def test_hand_verify_command_downloads_into_a_scratch_dir(self):
        # run from the checkout, a bare download would leave manifest.txt in the clone root
        for text_kind in ("abc1234 unverified (offline, no gh)\n", "abc1234 rejected attestation verify rejected it\n"):
            kh, r = self.run_report(describe="v0.3.0", unverified_text=text_kind)
            text = r.findings[0][2]
            self.assertIn("d=$(mktemp -d)", text)
            self.assertIn('--dir "$d"', text)
            self.assertIn('gh attestation verify "$d/manifest.txt"', text)
            self.assertNotIn("verify manifest.txt", text)

    def test_a_mark_for_another_commit_never_warns(self):
        # HEAD moved without a sync run since: the mark says nothing about the commit checked out now
        mark = "abc1234 unverified (offline, no gh)\n"
        kh, r = self.run_report(describe="v0.3.0", unverified_text=mark, head="abc1234")
        self.assertEqual(r.counts[kh.WARN], 1, "the same mark warns while HEAD is the commit it names")
        kh, r = self.run_report(describe="v0.3.0", unverified_text=mark, head="def5678")
        self.assertEqual(r.counts[kh.WARN], 0, r.lines)

    def test_a_rejected_mark_is_an_error(self):
        # a later check ran on the applied release and failed: louder than "could not check"
        text = "abc1234 rejected (attestation verify rejected it: HTTP 404)\n"
        kh, r = self.run_report(describe="v0.3.0", unverified_text=text)
        self.assertEqual((r.counts[kh.ERR], r.counts[kh.WARN]), (1, 0), r.lines)
        finding = r.findings[0][2]
        self.assertIn("failed a later manifest check (attestation verify rejected it: HTTP 404)", finding)
        self.assertIn("still applied", finding)
        self.assertIn("gh attestation verify", finding)
        kh, r = self.run_report(describe="v0.3.0", unverified_text=text, head="def5678")
        self.assertEqual(r.counts[kh.ERR], 0, "a rejected mark for another commit says nothing either")

    def test_a_mark_still_warns_when_head_cannot_be_read(self):
        kh, r = self.run_report(describe="v0.3.0", unverified_text="abc1234 unverified (offline, no gh)\n", head="")
        self.assertEqual(r.counts[kh.WARN], 1, r.lines)

    def test_a_stale_status_line_alone_never_warns(self):
        # only the dedicated file is the durable mark: an `unverified` word left in .sync-status by a
        # run long past is not read
        kh, r = self.run_report(describe="v0.3.0", status_text="2026-10-01T00:00:00Z ok unverified (offline, no gh)\n")
        self.assertEqual(r.counts[kh.WARN], 0, r.lines)

    def test_a_plain_ok_sync_never_warns(self):
        kh, r = self.run_report(describe="v0.3.0", status_text="2026-10-01T00:00:00Z ok kit@abc1234\n")
        self.assertEqual(r.counts[kh.WARN], 0, r.lines)


GH_STUB = """#!/bin/sh
# stub gh for kit-health's manifest-check tests: only understands the two subcommands manifest_check and
# pending_update_check call, never touches the network.
cmd="$1 $2"
case "$cmd" in
  "release download")
    tag="$3"
    shift 3
    dir=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --dir) dir="$2"; shift 2 ;;
        *) shift ;;
      esac
    done
    if [ -n "${GH_STUB_NO_ASSET:-}" ]; then echo "$GH_STUB_NO_ASSET" >&2; exit 1; fi
    [ "${GH_STUB_EMPTY_DOWNLOAD:-}" = "1" ] && exit 0
    [ -n "${GH_STUB_CALLS:-}" ] && echo "download $tag" >>"$GH_STUB_CALLS"
    if [ "${GH_STUB_DOWNLOAD_FAIL:-}" = "1" ]; then echo "${GH_STUB_DOWNLOAD_ERR:-stub: download failed}" >&2; exit 1; fi
    case "$tag" in
      v0.3.0) content="${GH_STUB_MANIFEST_OLD:-$GH_STUB_MANIFEST}" ;;
      v0.4.0) content="${GH_STUB_MANIFEST_NEW:-$GH_STUB_MANIFEST}" ;;
      *) content="$GH_STUB_MANIFEST" ;;
    esac
    printf '%s' "$content" >"$dir/manifest.txt"
    exit 0
    ;;
  "attestation verify")
    [ "$3" = "--help" ] && exit "${GH_STUB_ATTEST_HELP_RC:-0}"
    if [ "${GH_STUB_ATTEST_RC:-0}" != "0" ]; then echo "${GH_STUB_ATTEST_ERR:-stub: attestation failed}" >&2; fi
    exit "${GH_STUB_ATTEST_RC:-0}"
    ;;
esac
exit 0
"""


class ManifestCheck(unittest.TestCase):
    """A plugin install's cache checked against the installed release's attested manifest — `gh release
    download` + `gh attestation verify` + `release_manifest.verify_no_git`, a stub `gh` on PATH, never the real
    `gh`, never the network."""

    PLUGIN = {"repo": "example/kit", "commit": "", "version": "0.3.0", "updated": ""}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.cache = self.tmp_path / "cache"
        self.cache.mkdir()
        (self.cache / "a.txt").write_text("alpha\n", encoding="utf-8")
        self.stub_dir = self.tmp_path / "stubbin"
        self.stub_dir.mkdir()
        stub = self.stub_dir / "gh"
        stub.write_text(GH_STUB, encoding="utf-8")
        stub.chmod(0o755)
        self.manifest_text = "commit cafef00d\n" + hashlib.sha256(b"alpha\n").hexdigest() + "  a.txt\n"

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self, installed="v0.3.0", extra_env=None, path=None):
        kh = load_kit_health()
        kh.KIT = self.cache
        r = kh.Report()
        env = {"PATH": path or f"{self.stub_dir}{os.pathsep}{os.environ['PATH']}", "GH_STUB_MANIFEST": self.manifest_text}
        if extra_env:
            env.update(extra_env)
        with mock.patch.dict(os.environ, env):
            kh.manifest_check(r, dict(self.PLUGIN), installed)
        return kh, r

    def test_matching_cache_is_ok(self):
        kh, r = self.run_check()
        self.assertEqual((r.counts[kh.OK], r.counts[kh.WARN], r.counts[kh.ERR]), (1, 0, 0), r.lines)
        self.assertIn("matches the attested `v0.3.0` manifest", r.lines[-1])

    def test_tampered_file_is_err(self):
        (self.cache / "a.txt").write_text("tampered\n", encoding="utf-8")
        kh, r = self.run_check()
        self.assertEqual(r.counts[kh.ERR], 1, r.lines)
        self.assertIn("hash mismatch: a.txt", r.findings[0][2])

    def test_attestation_failure_is_err(self):
        kh, r = self.run_check(extra_env={"GH_STUB_ATTEST_RC": "1"})
        self.assertEqual(r.counts[kh.ERR], 1, r.lines)
        self.assertIn("attestation FAILED", r.findings[0][2])

    def test_gh_without_attestation_command_is_warn(self):
        kh, r = self.run_check(extra_env={"GH_STUB_ATTEST_HELP_RC": "1"})
        self.assertEqual((r.counts[kh.WARN], r.counts[kh.ERR]), (1, 0), r.lines)
        self.assertIn("cannot check", r.findings[0][2])
        self.assertIn("no `attestation` command", r.findings[0][2])

    def test_attestation_without_an_answer_is_warn(self):
        for err in ('Post "https://api.github.com/graphql": dial tcp: lookup api.github.com: no such host',
                    "To get started with GitHub CLI, please run:  gh auth login"):
            with self.subTest(err=err):
                kh, r = self.run_check(extra_env={"GH_STUB_ATTEST_RC": "1", "GH_STUB_ATTEST_ERR": err})
                self.assertEqual((r.counts[kh.WARN], r.counts[kh.ERR]), (1, 0), r.lines)
                self.assertIn("cannot check", r.findings[0][2])
                self.assertIn("got no answer", r.findings[0][2])

    def test_no_gh_is_warn(self):
        empty_bin = self.tmp_path / "empty-bin"
        empty_bin.mkdir()
        kh, r = self.run_check(path=str(empty_bin))
        self.assertEqual(r.counts[kh.WARN], 1, r.lines)
        self.assertIn("`gh` not installed", r.findings[0][2])

    def test_attestation_rate_limit_or_server_error_is_warn(self):
        for err in ("HTTP 403: API rate limit exceeded for user ID 1 (https://api.github.com/x)",
                    "HTTP 429: Too Many Requests", "HTTP 502: Bad Gateway", "HTTP 401: Bad credentials"):
            with self.subTest(err=err):
                kh, r = self.run_check(extra_env={"GH_STUB_ATTEST_RC": "1", "GH_STUB_ATTEST_ERR": err})
                self.assertEqual((r.counts[kh.WARN], r.counts[kh.ERR]), (1, 0), r.lines)
                self.assertIn("got no answer", r.findings[0][2])

    def test_attestation_not_found_is_err(self):
        kh, r = self.run_check(extra_env={"GH_STUB_ATTEST_RC": "1", "GH_STUB_ATTEST_ERR": "HTTP 404: Not Found"})
        self.assertEqual((r.counts[kh.WARN], r.counts[kh.ERR]), (0, 1), r.lines)

    def test_no_manifest_asset_is_warn(self):
        """`gh release download` exits 1 with one of two wordings when the release has no such asset."""
        for said in ("no assets match the file pattern", "no assets to download"):
            with self.subTest(said=said):
                kh, r = self.run_check(extra_env={"GH_STUB_NO_ASSET": said})
                self.assertEqual((r.counts[kh.WARN], r.counts[kh.ERR]), (1, 0), r.lines)
                self.assertIn("no `manifest.txt` release asset", r.findings[0][2])

    def test_a_download_that_leaves_no_file_is_warn(self):
        kh, r = self.run_check(extra_env={"GH_STUB_EMPTY_DOWNLOAD": "1"})
        self.assertEqual((r.counts[kh.WARN], r.counts[kh.ERR]), (1, 0), r.lines)
        self.assertIn("no `manifest.txt` release asset", r.findings[0][2])

    def test_a_failed_release_lookup_is_warn_without_a_second_ask(self):
        calls = self.tmp_path / "calls"
        kh = load_kit_health()
        kh.KIT = self.cache
        r = kh.Report()
        env = {"PATH": f"{self.stub_dir}{os.pathsep}{os.environ['PATH']}", "GH_STUB_MANIFEST": self.manifest_text,
               "GH_STUB_CALLS": str(calls)}
        with mock.patch.dict(os.environ, env):
            kh.manifest_check(r, dict(self.PLUGIN), "v0.3.0", lookup_ok=False)
        self.assertEqual((r.counts[kh.WARN], r.counts[kh.ERR]), (1, 0), r.lines)
        self.assertIn("release lookup above failed", r.findings[0][2])
        self.assertFalse(calls.exists(), "gh was asked again")

    def test_the_installed_manifest_is_downloaded_once_per_run(self):
        calls = self.tmp_path / "calls"
        kh = load_kit_health()
        kh.KIT = self.cache
        r = kh.Report()
        env = {"PATH": f"{self.stub_dir}{os.pathsep}{os.environ['PATH']}", "GH_STUB_MANIFEST": self.manifest_text,
               "GH_STUB_CALLS": str(calls)}
        with mock.patch.dict(os.environ, env):
            kh.manifest_check(r, dict(self.PLUGIN), "v0.3.0")
            kh.pending_update_check(r, dict(self.PLUGIN), "v0.3.0", {"tag": "v0.4.0", "published": "", "url": ""})
        self.assertEqual(calls.read_text(encoding="utf-8").split("\n")[:-1], ["download v0.3.0", "download v0.4.0"])

    def test_no_answer_on_a_download_stops_further_downloads(self):
        calls = self.tmp_path / "calls"
        kh = load_kit_health()
        kh.KIT = self.cache
        r = kh.Report()
        env = {"PATH": f"{self.stub_dir}{os.pathsep}{os.environ['PATH']}", "GH_STUB_CALLS": str(calls),
               "GH_STUB_DOWNLOAD_FAIL": "1", "GH_STUB_DOWNLOAD_ERR": "dial tcp: lookup api.github.com: no such host"}
        with mock.patch.dict(os.environ, env):
            kh.manifest_check(r, dict(self.PLUGIN), "v0.3.0")
            kh.pending_update_check(r, dict(self.PLUGIN), "v0.3.0", {"tag": "v0.4.0", "published": "", "url": ""})
        self.assertEqual((r.counts[kh.WARN], r.counts[kh.ERR]), (1, 0), r.lines)
        self.assertEqual(calls.read_text(encoding="utf-8").split("\n")[:-1], ["download v0.3.0"])


class PendingUpdateCheck(unittest.TestCase):
    """When a newer release is out, the files a pending update would change — a path-level diff between the
    installed and the newer release's manifests."""

    PLUGIN = {"repo": "example/kit", "commit": "", "version": "0.3.0", "updated": ""}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.cache = self.tmp_path / "cache"
        self.cache.mkdir()
        self.stub_dir = self.tmp_path / "stubbin"
        self.stub_dir.mkdir()
        stub = self.stub_dir / "gh"
        stub.write_text(GH_STUB, encoding="utf-8")
        stub.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self, old_manifest, new_manifest, latest_tag="v0.4.0", extra_env=None):
        kh = load_kit_health()
        kh.KIT = self.cache
        r = kh.Report()
        env = {"PATH": f"{self.stub_dir}{os.pathsep}{os.environ['PATH']}",
               "GH_STUB_MANIFEST_OLD": old_manifest, "GH_STUB_MANIFEST_NEW": new_manifest}
        if extra_env:
            env.update(extra_env)
        latest = {"tag": latest_tag, "published": "", "url": ""}
        with mock.patch.dict(os.environ, env):
            kh.pending_update_check(r, dict(self.PLUGIN), "v0.3.0", latest)
        return kh, r

    def test_lists_added_removed_and_changed_files(self):
        old = ("commit aaa\n" + hashlib.sha256(b"alpha\n").hexdigest() + "  a.txt\n"
               + hashlib.sha256(b"x\n").hexdigest() + "  old.txt\n")
        new = ("commit bbb\n" + hashlib.sha256(b"ALPHA\n").hexdigest() + "  a.txt\n"
               + hashlib.sha256(b"y\n").hexdigest() + "  new.txt\n")
        kh, r = self.run_check(old, new)
        self.assertEqual(len(r.lines), 1, r.lines)
        text = r.lines[0]
        self.assertIn("v0.4.0", text)
        self.assertIn("3 file(s) changed", text)
        self.assertIn("added `new.txt`", text)
        self.assertIn("removed `old.txt`", text)
        self.assertIn("changed `a.txt`", text)

    def test_cannot_fetch_is_one_line_not_a_failure(self):
        kh, r = self.run_check("commit a\n", "commit b\n", extra_env={"GH_STUB_DOWNLOAD_FAIL": "1"})
        self.assertEqual((r.counts[kh.OK], r.counts[kh.WARN], r.counts[kh.ERR]), (0, 0, 0), r.lines)
        self.assertEqual(len(r.lines), 1, r.lines)
        self.assertIn("files changed not listed", r.lines[0])


class LazyWorkspace(unittest.TestCase):
    """#91: kit-health resolves the workspace when a section runs, not at import, so a test that points `KIT` at a
    fixture never reads the developer's live `.context/` (or its `settings.local.json`) beside the real kit."""

    def test_a_fixture_kit_never_reaches_the_live_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            live = Path(tmp) / "live" / ".context"          # stands in for the populated workspace beside the real kit
            (live / "reference" / "env").mkdir(parents=True)
            (live / "reference" / "env" / "config.json").write_text('{"environment": "live-marker-91"}')
            fixture = Path(tmp) / "fixture" / "kit"
            fixture.mkdir(parents=True)
            env = {k: v for k, v in os.environ.items() if k != "CONTEXT_ROOT"}
            with mock.patch.dict(os.environ, env, clear=True):
                kh = load_kit_health()                          # import resolves nothing any more
                with mock.patch.object(kh.kit_profile, "context_root", return_value=live):
                    self.assertEqual(kh.ctx(), live)            # the shipped kit: context_root() as before
                    kh.KIT = fixture
                    self.assertEqual(kh.ctx(), fixture.parent / ".context")
                    self.assertEqual(kh.root(), fixture.parent)
                    self.assertNotIn("live", str(kh.settings_local_path()))
                    kh.CTX = live                               # an explicit override still wins
                    self.assertEqual(kh.ctx(), live)
class SandboxMarkers(unittest.TestCase):
    """#94: kit-health's sandbox probe reads `kit.sandbox_markers` from the env store; the kit names no sandbox product of its own."""

    def test_markers_are_paths_or_env_vars_and_none_means_no_check(self):
        kh = load_kit_health()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"KIT_TEST_SANDBOX": "1"}):
            os.environ.pop("KIT_TEST_UNSET", None)
            self.assertFalse(kh.sandbox_detected([]))
            self.assertTrue(kh.sandbox_detected([tmp]))                       # an absolute path that exists
            self.assertFalse(kh.sandbox_detected([tmp + "/missing"]))
            self.assertTrue(kh.sandbox_detected(["KIT_TEST_UNSET", "KIT_TEST_SANDBOX"]))  # any set variable
            self.assertFalse(kh.sandbox_detected(["KIT_TEST_UNSET", ""]))


class NoTraceback(unittest.TestCase):
    """kit-health degrades to a RED finding, always leaves its report, and exits with the verdict."""

    def blank(self, tmp: str) -> tuple[Path, dict]:
        root = Path(tmp) / ".context"
        env = {k: v for k, v in os.environ.items() if not k.startswith("WORKSPACE_")}
        env["CONTEXT_ROOT"] = str(root)
        subprocess.run([sys.executable, str(KIT / "context-db" / "bin" / "kb.py"), "init", "--blank"], env=env, check=True, capture_output=True)
        return root, env

    def test_a_null_config_section_is_no_crash(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root, env = self.blank(tmp)
            cfg_path = next(root.rglob("config.json"))
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg.update(github=None, slack=None, tracker=None)
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            report = Path(tmp) / "out" / "report.md"
            p = subprocess.run([sys.executable, str(KIT / "skills" / "kit-health" / "kit-health.py"), "--ci", "--report", str(report)],
                               env=env, capture_output=True, text=True, cwd=KIT)
            self.assertNotIn("Traceback", p.stderr)
            self.assertIn(p.returncode, (0, 2), p.stdout + p.stderr)
            self.assertTrue(report.is_file())

    def test_a_crashing_section_is_a_red_finding_and_the_report_is_written(self):
        kh = load_kit_health()
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "r.md"

            def boom(_r):
                raise TypeError("'NoneType' object is not iterable")
            argv = ["kit-health.py", "--ci", "--quiet", "--report", str(report)]
            with mock.patch.object(kh, "sec_config", boom), mock.patch.object(sys, "argv", argv), \
                    mock.patch("builtins.print"):
                rc = kh.main()
            self.assertEqual(rc, 2)
            text = report.read_text(encoding="utf-8")
            self.assertIn("section crashed: `TypeError", text)
            self.assertIn("**RED** (CI)", text)

    def test_a_crash_outside_the_sections_still_writes_the_report(self):
        kh = load_kit_health()
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "r.md"
            argv = ["kit-health.py", "--ci", "--report", str(report)]
            with mock.patch.object(kh, "header_time", side_effect=RuntimeError("clock")), mock.patch.object(sys, "argv", argv):
                with self.assertRaises(RuntimeError):
                    kh.main()
            self.assertTrue(report.is_file())

    def test_every_flag_has_help(self):
        p = subprocess.run([sys.executable, str(KIT / "skills" / "kit-health" / "kit-health.py"), "--help"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)
        self.assertIn("--stale DAYS", p.stdout)
        self.assertIn("metadata.reviewed", p.stdout)
        self.assertIn("exit 0 GREEN", p.stdout)

class CtxDependency(unittest.TestCase):
    """The ctx adapter's pinned upstream is a dependency the kit calls, not an environment value: the
    `<org>/<repo>` path shape must skip it, as it skips workflow `uses:` repos."""

    def test_the_pinned_ctx_repo_is_a_kit_dependency(self):
        kh = load_kit_health()
        kh.kit_dependencies.cache_clear()
        m = re.search(r'^CTX_REPO\s*=\s*"[^"]*/([\w.-]+)"', (kh.KIT / "context-db" / "bin" / "ctx_adapter.py")
                      .read_text(encoding="utf-8"), re.M)
        self.assertIsNotNone(m, "ctx_adapter.py names its upstream as CTX_REPO")
        self.assertIn(m.group(1), kh.kit_dependencies())

    def test_the_org_path_shape_skips_it_and_still_catches_other_repos(self):
        kh = load_kit_health()
        org = "o" + "rgx" * 2
        cfg = {"github": {"org": org}}
        with mock.patch.object(kh.kb, "all_facts", return_value={}), \
             mock.patch.object(kh.kit_profile, "load", return_value=cfg), \
             mock.patch.object(kh, "kit_dependencies", return_value=frozenset({"ctx-store"})), \
             mock.patch.object(kh, "identity_env", return_value={}):
            pats, _ = kh.configured_values()
        def hits(line: str) -> list[str]:
            return [what for rx, what in pats if rx.search(line) and "<repo>" in what]
        self.assertEqual(hits(f'CTX_REPO = "https://github.com/{org}/ctx-store"'), [])
        self.assertTrue(hits(f"see https://github.com/{org}/private-thing"))


FAKE_FM_CTX = f"""#!{sys.executable}
import os, re, sys
a = sys.argv[1:]
root, (verb, doc, field, value) = a[a.index("--store") + 1], a[a.index("--store") + 2:][:4]
assert verb == "fm", a
if doc == os.environ.get("FAKE_CTX_FAIL_DOC"):
    sys.stderr.write("boom: store locked\\n")
    sys.exit(3)
path = os.path.join(root, doc + ".md")
text = open(path, encoding="utf-8").read()
open(path, "w", encoding="utf-8").write(re.sub(r"(?m)^" + field + r": .*$", field + ": " + value, text, count=1))
with open(os.environ["FAKE_CTX_LOG"], "a", encoding="utf-8") as f:
    f.write(doc + "\\n")
"""


class ArchiveOldLogs(unittest.TestCase):
    """#503: step 5 archives the environment's older daily logs through `ctx fm`, on a throw-away store and a fake
    `ctx` (KIT_CTX) that rewrites the status line — never the live store, never the real tool."""

    ENV = "envx"
    DAYS = ("2026-10-13", "2026-10-14", "2026-10-15")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.ctx = t / ".context"
        self.dir = self.ctx / "kit-health"
        self.dir.mkdir(parents=True)
        for day in self.DAYS:
            self.doc(f"{day}-{self.ENV}")
        self.doc(f"HEALTH-{self.ENV}", status="reference")
        self.doc(f"{self.DAYS[0]}-other")               # another environment's log
        self.doc("2026-10-01-audit-docs")               # a differently named doc
        fake = t / "bin" / "ctx"
        fake.parent.mkdir()
        fake.write_text(FAKE_FM_CTX, encoding="utf-8")
        fake.chmod(0o755)
        self.log = t / "ctx.log"
        env = {k: v for k, v in os.environ.items() if k not in ("CTX_STORE", "CTX_ACTOR", "KIT_CTX", "FAKE_CTX_FAIL_DOC")}
        env.update(KIT_CTX=str(fake), FAKE_CTX_LOG=str(self.log), CONTEXT_ROOT=str(self.ctx))
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.kh = load_kit_health()

    def tearDown(self):
        self.tmp.cleanup()

    def doc(self, stem, status="active"):
        (self.dir / f"{stem}.md").write_text(f"---\ntitle: {stem}\ntype: log\ndomain: kit-health\nstatus: {status}\n---\n\n# {stem}\n",
                                             encoding="utf-8")

    def status(self, stem):
        return self.kh.frontmatter(self.dir / f"{stem}.md")["status"]

    def statuses(self):
        return {p.stem: self.status(p.stem) for p in sorted(self.dir.glob("*.md"))}

    def run_archive(self, keep=1):
        return self.kh.archive_old_logs(self.ENV, keep, today=self.DAYS[-1], ctx_root=self.ctx)

    def test_two_older_logs_archived_today_and_health_stay(self):
        archived, kept, failed = self.run_archive()
        self.assertEqual(archived, [f"kit-health/{d}-{self.ENV}" for d in self.DAYS[:2]])
        self.assertEqual((kept, failed), ([f"kit-health/{self.DAYS[2]}-{self.ENV}"], []))
        st = self.statuses()
        self.assertEqual([st[f"{d}-{self.ENV}"] for d in self.DAYS], ["archived", "archived", "active"])
        self.assertEqual(st[f"HEALTH-{self.ENV}"], "reference")
        self.assertEqual((st[f"{self.DAYS[0]}-other"], st["2026-10-01-audit-docs"]), ("active", "active"))

    def test_same_day_suffixed_log_is_archived_and_sorts_by_suffix(self):
        self.doc(f"{self.DAYS[0]}-{self.ENV}-2")
        self.doc(f"{self.DAYS[0]}-{self.ENV}-10")
        archived, kept, failed = self.run_archive(keep=3)   # live order: 13th, 13th-2, 13th-10, 14th, 15th -> the two oldest go
        self.assertEqual(archived, [f"kit-health/{self.DAYS[0]}-{self.ENV}", f"kit-health/{self.DAYS[0]}-{self.ENV}-2"])
        self.assertEqual(failed, [])
        self.assertEqual(len(kept), 3)
        self.assertEqual(self.status(f"{self.DAYS[0]}-{self.ENV}-2"), "archived")
        self.assertEqual(self.status(f"{self.DAYS[0]}-{self.ENV}-10"), "active")

    def test_reference_log_is_never_a_candidate_nor_written(self):
        self.doc(f"2026-10-12-{self.ENV}", status="reference")
        archived, kept, _ = self.run_archive()
        self.assertNotIn(f"kit-health/2026-10-12-{self.ENV}", archived + kept)
        self.assertEqual(self.status(f"2026-10-12-{self.ENV}"), "reference")
        self.assertNotIn("2026-10-12", self.log.read_text())

    def test_impossible_date_is_ignored_and_takes_no_keep_slot(self):
        self.doc(f"2026-13-45-{self.ENV}")
        archived, kept, _ = self.run_archive()
        self.assertEqual(archived, [f"kit-health/{d}-{self.ENV}" for d in self.DAYS[:2]])
        self.assertEqual(kept, [f"kit-health/{self.DAYS[2]}-{self.ENV}"])
        self.assertEqual(self.status(f"2026-13-45-{self.ENV}"), "active")

    def test_write_names_the_read_store_even_when_ctx_store_is_set(self):
        with mock.patch.dict(os.environ, {"CTX_STORE": "/elsewhere/store"}):
            archived, _, failed = self.run_archive()
        self.assertEqual((len(archived), failed), (2, []))   # the fake asserts `--store <ctx_root>` is in argv

    def test_keep_logs_two_keeps_one_more(self):
        archived, kept, _ = self.run_archive(keep=2)
        self.assertEqual(archived, [f"kit-health/{self.DAYS[0]}-{self.ENV}"])
        self.assertEqual(len(kept), 2)
        self.assertEqual([self.status(f"{d}-{self.ENV}") for d in self.DAYS], ["archived", "active", "active"])

    def test_second_run_changes_nothing(self):
        self.run_archive()
        before, calls = self.statuses(), self.log.read_text()
        archived, kept, failed = self.run_archive()
        self.assertEqual((archived, failed), ([], []))
        self.assertEqual(kept, [f"kit-health/{self.DAYS[2]}-{self.ENV}"])
        self.assertEqual((self.statuses(), self.log.read_text()), (before, calls))   # no further fm call at all

    def test_archived_logs_do_not_count_toward_keep(self):
        self.doc(f"{self.DAYS[1]}-{self.ENV}", status="archived")
        archived, kept, _ = self.run_archive(keep=2)   # live: the 13th and the 15th, both inside the 2 newest
        self.assertEqual((archived, len(kept)), ([], 2))
        archived, _, _ = self.run_archive(keep=1)       # the already archived 14th is skipped, only the 13th is written
        self.assertEqual(archived, [f"kit-health/{self.DAYS[0]}-{self.ENV}"])
        self.assertEqual(self.log.read_text().split(), [f"kit-health/{self.DAYS[0]}-{self.ENV}"])

    def test_todays_log_is_kept_even_when_a_later_one_exists(self):
        self.doc(f"2026-10-16-{self.ENV}")
        archived, kept, _ = self.run_archive()   # keep=1 -> the 16th; today (15th) stays too
        self.assertEqual(archived, [f"kit-health/{d}-{self.ENV}" for d in self.DAYS[:2]])
        self.assertEqual(kept, [f"kit-health/{self.DAYS[2]}-{self.ENV}", f"kit-health/2026-10-16-{self.ENV}"])

    def test_a_failed_write_is_reported_and_the_rest_go_on(self):
        with mock.patch.dict(os.environ, {"FAKE_CTX_FAIL_DOC": f"kit-health/{self.DAYS[0]}-{self.ENV}"}):
            archived, _, failed = self.run_archive()
        self.assertEqual(archived, [f"kit-health/{self.DAYS[1]}-{self.ENV}"])
        self.assertEqual([k for k, _ in failed], [f"kit-health/{self.DAYS[0]}-{self.ENV}"])
        self.assertIn("boom", failed[0][1])
        self.assertEqual(self.status(f"{self.DAYS[0]}-{self.ENV}"), "active")

    def test_cli_prints_what_changed_and_exits_zero_on_a_failed_write(self):
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(self.kh.kit_profile, "name", return_value=self.ENV), \
                mock.patch.object(self.kh, "ctx", return_value=self.ctx), \
                mock.patch.dict(os.environ, {"FAKE_CTX_FAIL_DOC": f"kit-health/{self.DAYS[0]}-{self.ENV}"}), \
                mock.patch.object(sys, "argv", ["kit-health.py", "--archive-logs"]), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            rc = self.kh.main()
        self.assertEqual(rc, 0)
        self.assertIn("archived 1 older log(s)", out.getvalue())
        self.assertIn(f"could not archive `kit-health/{self.DAYS[0]}-{self.ENV}`", err.getvalue())

    def test_cli_rejects_keep_logs_below_one(self):
        err = io.StringIO()
        with mock.patch.object(sys, "argv", ["kit-health.py", "--archive-logs", "--keep-logs", "0"]), mock.patch("sys.stderr", err):
            self.assertEqual(self.kh.main(), 2)
        self.assertIn("--keep-logs", err.getvalue())
        self.assertEqual(self.status(f"{self.DAYS[0]}-{self.ENV}"), "active")


class ZombieSessions(unittest.TestCase):
    """Section 4's zombie line (#655): an ended row whose claude process still runs — here a script named
    `node` (a script's comm is its own basename), with a live heartbeat-loop stand-in — is one WARN naming the
    `--kill` fix; nothing running is OK.
    Throw-away TMPDIR and CONTEXT_ROOT only, never this machine's logs or registry."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.tdir = t / "t"
        logs = self.tdir / f"ai-baton-{os.getuid()}"
        logs.mkdir(parents=True)
        self.ctx = t / "ws" / ".context"
        (self.ctx / "sessions" / "archive").mkdir(parents=True)
        node = t / "bin" / "node"
        node.parent.mkdir()
        node.write_text("#!/bin/sh\ntrap 'kill $! 2>/dev/null; exit 0' TERM\nsleep 300 &\nwait $!\n")
        node.chmod(0o755)
        self.owner = subprocess.Popen([str(node), "300"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.loop = subprocess.Popen(["sleep", "300"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        comm = subprocess.run(["ps", "-o", "comm=", "-p", str(self.owner.pid)], capture_output=True, text=True).stdout.strip()
        if comm != "node":
            self.skipTest("a script's comm is not its own name here")
        self.log = logs / "heartbeat-z-ended.log"
        self.log.write_text(f"2026-11-02 10:00 AM EST start name=z-ended owner={self.owner.pid} interval=21600 session=none\n")
        (logs / "heartbeat-z-ended.pid").write_text(f"{self.loop.pid}\n")
        (self.ctx / "sessions" / "z-ended.md").write_text("---\nsession: z-ended\nsession_id: none\nstatus: ended\n---\n")
        self.env = {"TMPDIR": str(self.tdir), "CONTEXT_ROOT": str(self.ctx)}
        self.kh = load_kit_health()

    def tearDown(self):
        for p in (self.owner, self.loop):
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=10)
        self.tmp.cleanup()

    def test_an_ended_row_still_running_warns_with_the_kill_fix(self):
        r = self.kh.Report()
        self.kh.zombie_wiring(r, env=self.env)
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[self.kh.WARN], 1, text)
        self.assertIn("1 ended session(s) still run a claude process", text)
        self.assertIn("zombie-sweep.sh --kill", text)
        self.assertIn(f"ZOMBIE z-ended owner={self.owner.pid} comm=node row=ended", text)
        self.assertIsNone(self.owner.poll(), "the audit lists, it never kills")

    def test_nothing_running_is_ok(self):
        self.log.unlink()
        r = self.kh.Report()
        self.kh.zombie_wiring(r, env=self.env)
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[self.kh.WARN], 0, text)
        self.assertEqual(r.counts[self.kh.OK], 1, text)
        self.assertIn("no ended session still runs a claude process", text)

    def test_no_registry_is_ok_not_a_warning(self):
        shutil.rmtree(self.ctx / "sessions")
        r = self.kh.Report()
        self.kh.zombie_wiring(r, env=self.env)
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[self.kh.WARN], 0, text)
        self.assertIn("no session registry on this machine yet", text)

    def test_a_sweep_that_did_not_run_is_a_warning_never_a_clean_line(self):
        saved = self.kh.ZOMBIE_SWEEP
        self.kh.ZOMBIE_SWEEP = Path(self.tmp.name) / "missing" / "zombie-sweep.sh"
        try:
            r = self.kh.Report()
            self.kh.zombie_wiring(r, env=self.env)
        finally:
            self.kh.ZOMBIE_SWEEP = saved
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[self.kh.WARN], 1, text)
        self.assertEqual(r.counts[self.kh.OK], 0, text)
        self.assertIn("zombie sweep did not run (exit 127)", text)


if __name__ == "__main__":
    unittest.main()
