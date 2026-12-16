"""A plugin install (#3): the kit sits in Claude Code's plugin cache with no git checkout and no `.claude/` in the
workspace. `kit_profile.plugin_install()` names the installed kit from plugin.json + installed_plugins.json,
`context_root()` finds the workspace from the Bash tool's cwd, the SessionStart hook re-exports CLAUDE_PROJECT_DIR,
and kit-health neither calls the kit's own repo a leak nor passes a dangling `@.claude/…` import or Makefile include.
Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import importlib.util
import json
import re
import os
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

OWNER = "octo-" + "org"
SHA = "0123456789abcdef" * 2 + "01234567"
UPDATED = "2026-09-26T21:02:14.934Z"

# session-env --update also prints the "resolved profile" block to stdout — never the env file — but only inside
# a kit workspace (CLAUDE_PROJECT_DIR under a `.context/reference/env` dir, #370 review); with CONTEXT_ROOT
# pointed at a store whose config.json does not exist (and a fresh KIT_SCRATCH: no session registered) every
# value is a placeholder.
NO_STORE_PROFILE_BLOCK = (
    "resolved profile (kit_profile.py get):\n"
    "  tracker: kind=<unset> key_regex=<unset> url_template=<unset>\n"
    "  github.review_bot=<unset>\n"
    "  systems on: <none>\n"
    "  footer: none yet — `session-register` records the name; then `kit_profile.py footer` (this block shows it from the next session start)\n"
)


def fake_install(tmp: Path) -> Path:
    """`<tmp>/config/plugins/cache/<marketplace>/<plugin>/<version>` with its manifest and the registry entry."""
    plugins = tmp / "config" / "plugins"
    kit = plugins / "cache" / "mkt" / "kit" / "1.2.3"
    (kit / ".claude-plugin").mkdir(parents=True)
    (kit / ".claude-plugin" / "plugin.json").write_text(json.dumps(
        {"name": "kit", "version": "1.2.3", "repository": f"https://github.com/{OWNER}/kit"}), encoding="utf-8")
    (plugins / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
        "other@mkt": [{"installPath": str(plugins / "cache" / "mkt" / "other" / "0.1.0"), "gitCommitSha": "f" * 40}],
        "kit@mkt": [{"installPath": str(kit), "gitCommitSha": SHA, "lastUpdated": UPDATED}]}}), encoding="utf-8")
    return kit


class PluginInstall(unittest.TestCase):
    def test_names_repo_commit_and_version_from_the_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = fake_install(Path(tmp))
            self.assertEqual(kit_profile.plugin_install(kit, {}), {"repo": f"{OWNER}/kit", "commit": SHA, "version": "1.2.3", "updated": UPDATED})

    def test_a_checkout_is_not_a_plugin_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = fake_install(Path(tmp))
            (kit / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")  # a worktree's .git is a file
            self.assertIsNone(kit_profile.plugin_install(kit, {}))
        self.assertIsNone(kit_profile.plugin_install(Path("/nonexistent/kit"), {}))  # no manifest: not a plugin either

    def test_unregistered_install_keeps_repo_and_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = Path(tmp) / "loose"
            (kit / ".claude-plugin").mkdir(parents=True)
            (kit / ".claude-plugin" / "plugin.json").write_text(json.dumps(
                {"version": "0.1.0", "repository": f"https://github.com/{OWNER}/kit.git"}), encoding="utf-8")
            info = kit_profile.plugin_install(kit, {"CLAUDE_CONFIG_DIR": str(Path(tmp) / "none")})
            self.assertEqual(info, {"repo": f"{OWNER}/kit", "commit": "", "version": "0.1.0", "updated": ""})


class CacheEdits(unittest.TestCase):
    """#11: a kit file changed in the plugin cache after the install is a hand edit an update would wipe."""

    def test_files_newer_than_the_install_are_listed_runtime_files_are_not(self):
        spec = importlib.util.spec_from_file_location("kit_health_cache", KIT / "skills" / "kit-health" / "kit-health.py")
        kh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(kh)  # type: ignore[union-attr]
        with tempfile.TemporaryDirectory() as tmp:
            kit = fake_install(Path(tmp))
            install = kit_profile.plugin_install(kit, {})["updated"]
            t0 = kh.dt.datetime.fromisoformat(install.replace("Z", "+00:00")).timestamp()
            for rel in ("skills/x/allow.txt", "skills/x/SKILL.md", ".in_use/42", "skills/x/__pycache__/a.pyc", "sign-queue/job",
                        "skills/sign-queue/SKILL.md", "evals/a/results/r.json"):
                f = kit / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("x\n", encoding="utf-8")
                os.utime(f, (t0 + 3600, t0 + 3600))
            os.utime(kit / "skills" / "x" / "SKILL.md", (t0 + 5, t0 + 5))  # written by the unpack itself
            os.utime(kit / ".claude-plugin" / "plugin.json", (t0, t0))
            # the top-level queue is runtime; the sign-queue SKILL under skills/ is kit code (review of #16)
            self.assertEqual(kh.cache_edits(kit, install), ["skills/sign-queue/SKILL.md", "skills/x/allow.txt"])
            self.assertIsNone(kh.cache_edits(kit, ""))  # install time unknown: not "no edits"
            r = kh.Report()
            with mock.patch.object(kh, "KIT", kit):
                kh.cache_wiring(r, {"updated": ""})
            self.assertTrue(any("edit check skipped" in ln for ln in r.lines), r.lines)  # said, never silent


class ContextRoot(unittest.TestCase):
    def resolve(self, kit: Path, cwd: Path, env: dict) -> Path:
        base = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "CLAUDE_PROJECT_DIR")}
        saved_kit, saved_cwd = kit_profile.KIT, Path.cwd()
        try:
            kit_profile.KIT = kit
            os.chdir(cwd)
            with mock.patch.dict(os.environ, {**base, **env}, clear=True):
                return kit_profile.context_root()
        finally:
            kit_profile.KIT = saved_kit
            os.chdir(saved_cwd)

    def test_bash_cwd_finds_the_workspace_without_claude_project_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = fake_install(Path(tmp))
            ws = Path(tmp) / "ws"
            (ws / ".context" / "reference" / "env").mkdir(parents=True)
            (ws / ".context" / "reference" / "env" / "config.json").write_text("{}", encoding="utf-8")
            (ws / "repo" / "src").mkdir(parents=True)
            # the walk-up resolves cwd (symlinks, and macOS's /var -> /private/var) before comparing ancestors
            self.assertEqual(self.resolve(kit, ws / "repo" / "src", {}), (ws / ".context").resolve())  # walks up from a repo dir
            self.assertEqual(self.resolve(kit, Path(tmp), {"CLAUDE_PROJECT_DIR": str(ws)}), ws / ".context")  # the hook's export
            self.assertEqual(self.resolve(kit, Path(tmp), {}), kit.parent / ".context")  # nothing found: the old fallback

    def test_the_folder_a_session_has_moved_to_is_not_the_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, ws = fake_install(Path(tmp)), Path(tmp) / "ws"
            nested = ws / "repo" / "vendor" / "lib"  # a folder that brings a store of its own
            for d in (ws, nested):
                (d / ".context" / "reference" / "env").mkdir(parents=True)
                (d / ".context" / "reference" / "env" / "config.json").write_text("{}", encoding="utf-8")
            started = {"CLAUDE_PROJECT_DIR": str(ws / "repo")}  # a session started in a repo of the workspace
            for cwd in (ws / "repo", nested, Path(tmp)):
                self.assertEqual(self.resolve(kit, cwd, started), (ws / ".context").resolve(), cwd)
            (Path(tmp) / "elsewhere").mkdir()  # a project outside any workspace stays outside, wherever it goes
            self.assertEqual(self.resolve(kit, nested, {"CLAUDE_PROJECT_DIR": str(Path(tmp) / "elsewhere")}), kit.parent / ".context")
            # a person in a terminal, with no session around them: the nearest store above where they stand
            self.assertEqual(self.resolve(kit, nested, {}), (nested / ".context").resolve())

    def test_a_context_dir_without_an_env_store_is_not_a_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = fake_install(Path(tmp))
            (Path(tmp) / "repo" / ".context").mkdir(parents=True)  # some repo's own .context/ (no env store)
            self.assertEqual(self.resolve(kit, Path(tmp) / "repo", {}), kit.parent / ".context")
            (Path(tmp) / "repo" / ".context" / "reference" / "env").mkdir(parents=True)  # an empty env dir is not a store
            self.assertEqual(self.resolve(kit, Path(tmp) / "repo", {}), kit.parent / ".context")

    def test_an_unreadable_ancestor_is_skipped_not_raised(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = fake_install(Path(tmp))
            real_is_file = Path.is_file

            def is_file(path):
                if path.parts[-4:] == (".context", "reference", "env", "config.json"):
                    raise PermissionError(13, "denied", str(path))
                return real_is_file(path)
            with mock.patch.object(Path, "is_file", is_file):
                self.assertEqual(self.resolve(kit, Path(tmp), {}), kit.parent / ".context")

    def test_a_checkout_never_walks_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = fake_install(Path(tmp))
            (kit / ".git").mkdir()  # the same tree as a checkout
            ws = Path(tmp) / "ws"
            (ws / ".context" / "reference" / "env").mkdir(parents=True)
            (ws / ".context" / "reference" / "env" / "config.json").write_text("{}", encoding="utf-8")
            self.assertEqual(self.resolve(kit, ws, {}), kit.parent / ".context")


class SessionEnvHook(unittest.TestCase):
    def test_hook_exports_the_project_dir_for_bash(self):
        cmd = json.loads((KIT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_PLUGIN_OPTION_", "WORKSPACE_", "CLAUDE_PROJECT_DIR"))}
        with tempfile.TemporaryDirectory() as tmp:
            envfile = Path(tmp) / "env"
            ws = Path(tmp) / "my ws"  # no `.context/reference/env` anywhere under it — not a kit workspace at all
            r = subprocess.run(["sh", "-c", cmd], env={**base, "CLAUDE_PLUGIN_ROOT": str(KIT), "CLAUDE_ENV_FILE": str(envfile),
                                                      "CLAUDE_PROJECT_DIR": str(ws), "CONTEXT_ROOT": "/nonexistent/.context",
                                                      "KIT_SCRATCH": str(Path(tmp) / "scratch")},
                               capture_output=True, text=True)
            # outside a kit workspace both SessionStart blocks are gated off (#370 review): the resolved-profile
            # block (session-env --update) the same way workspace-rules already was — total silence, not a
            # placeholder-filled block
            self.assertEqual((r.returncode, r.stdout), (0, ""))
            shown = subprocess.run(["sh", "-c", envfile.read_text(encoding="utf-8") + 'printf %s "$CLAUDE_PROJECT_DIR"'],
                                   capture_output=True, text=True)
            self.assertEqual(shown.stdout, str(ws))  # quoted: a path with a space survives the eval


class WorkspaceRules(unittest.TestCase):
    def test_injected_only_into_a_plugin_path_kit_workspace(self):
        body = (KIT / "WORKSPACE.md").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            self.assertEqual(kit_profile.workspace_rules({}, KIT), "")  # no project dir (a non-hook caller)
            self.assertEqual(kit_profile.workspace_rules({"CLAUDE_PROJECT_DIR": str(ws)}, KIT), "")  # not a kit workspace
            (ws / ".context" / "reference" / "env").mkdir(parents=True)
            self.assertEqual(kit_profile.workspace_rules({"CLAUDE_PROJECT_DIR": str(ws)}, KIT), body)
            (ws / "repo").mkdir()
            self.assertEqual(kit_profile.workspace_rules({"CLAUDE_PROJECT_DIR": str(ws / "repo")}, KIT), body)  # a repo inside it
            (ws / ".claude").mkdir()
            (ws / ".claude" / "WORKSPACE.md").write_text("clone copy\n", encoding="utf-8")
            self.assertEqual(kit_profile.workspace_rules({"CLAUDE_PROJECT_DIR": str(ws)}, KIT), "")  # a clone imports its own
            self.assertEqual(kit_profile.workspace_rules({"CLAUDE_PROJECT_DIR": str(ws / "repo")}, KIT), "")

    def test_the_hook_prints_it_to_stdout(self):
        cmd = json.loads((KIT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_PLUGIN_OPTION_", "WORKSPACE_", "CLAUDE_PROJECT_DIR"))}
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            (ws / ".context" / "reference" / "env").mkdir(parents=True)
            # CONTEXT_ROOT and KIT_SCRATCH pinned to this test's own tmp dir: the "resolved profile" block (session-env
            # --update, which runs first) must not pick up another test's env store or registered session name
            r = subprocess.run(["sh", "-c", cmd], env={**base, "CLAUDE_PLUGIN_ROOT": str(KIT), "CLAUDE_PROJECT_DIR": str(ws),
                                                      "CLAUDE_ENV_FILE": str(Path(tmp) / "env"), "CONTEXT_ROOT": "/nonexistent/.context",
                                                      "KIT_SCRATCH": str(Path(tmp) / "scratch")}, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0)
            # stdout = session context: the resolved-profile block first, then WORKSPACE.md — neither in the env file
            self.assertEqual(r.stdout, NO_STORE_PROFILE_BLOCK + (KIT / "WORKSPACE.md").read_text(encoding="utf-8"))
            self.assertIn("export CLAUDE_PROJECT_DIR=", (Path(tmp) / "env").read_text(encoding="utf-8"))  # never mixed into stdout
            broken = Path(tmp) / "broken-kit"  # no WORKSPACE.md in the kit: a visible line in the session, never silence
            (broken / "context-db" / "bin").mkdir(parents=True)
            for f in (KIT / "context-db" / "bin").glob("*.py"):
                (broken / "context-db" / "bin" / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
            r = subprocess.run(["sh", "-c", cmd], env={**base, "CLAUDE_PLUGIN_ROOT": str(broken), "CLAUDE_PROJECT_DIR": str(ws),
                                                      "CLAUDE_ENV_FILE": str(Path(tmp) / "env2"), "CONTEXT_ROOT": "/nonexistent/.context",
                                                      "KIT_SCRATCH": str(Path(tmp) / "scratch")},
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0)
            self.assertIn("could not load WORKSPACE.md", r.stdout)


class KitPathResolver(unittest.TestCase):
    """Finding 1 of #3: unit bodies reach the kit as `$BATON/…` — the SessionStart hook exports it on both install paths:
    the clone's own `.claude/`, or the plugin root. The hook itself, run from another folder: test_hooks_session_start."""

    def test_both_paths_set_baton_to_an_absolute_path(self):
        with mock.patch.object(kit_profile, "install_mode", return_value="clone"), \
                mock.patch.object(kit_profile, "KIT_AS_CALLED", Path("/ws/.claude")):
            self.assertEqual(kit_profile.session_env({"CLAUDE_PROJECT_DIR": "/ws"}),
                             {"CLAUDE_PROJECT_DIR": "/ws", "BATON": "/ws/.claude"})
            env = kit_profile.session_env({"CLAUDE_PLUGIN_ROOT": "/cache/kit/1.0.0", "CLAUDE_PROJECT_DIR": "/ws"})
            self.assertEqual((env["BATON"], env["CLAUDE_PROJECT_DIR"]), ("/cache/kit/1.0.0", "/ws"))
        with mock.patch.object(kit_profile, "install_mode", return_value="dev-checkout"):
            self.assertNotIn("BATON", kit_profile.session_env({}))

    def test_the_clone_settings_name_no_kit_root_of_their_own(self):
        settings = json.loads((KIT / "settings.json").read_text(encoding="utf-8"))
        self.assertNotIn("BATON", settings["env"])  # a relative one would follow the session into any folder
        for groups in settings["hooks"].values():
            for cmd in (h["command"] for g in groups for h in g["hooks"]):
                self.assertIn("$CLAUDE_PROJECT_DIR/.claude", cmd)
                self.assertNotIn("CLAUDE_PROJECT_DIR:", cmd)  # no fallback to the folder the hook runs in

    def test_hardcoded_kit_paths_are_findings_workspace_paths_are_not(self):
        import kit_verify
        hits = lambda line: [m.group(0) for m in kit_verify.HARDCODED_KIT_PATH.finditer(line)]
        self.assertEqual(hits("run `python3 .claude/context-db/bin/kb.py get x`"), [".claude/context-db/bin/kb.py"])
        self.assertEqual(hits("`bash .claude/skills/pr-review/scripts/fetch-context.sh`"), [".claude/skills/pr-review/scripts/fetch-context.sh"])
        for fine in ("`$BATON/context-db/bin/kb.py`", "`~/.claude/projects/*/*.jsonl`", "`<repo>/.claude/commit-style`",
                     "`.claude/settings.local.json`", "`.claude/sign-queue/logs`", "`**/.claude/**`"):
            self.assertEqual(hits(fine), [], fine)
        self.assertEqual([t for _n, t in kit_verify.cited_make_targets("`make -C $BATON/context-db index`")], ["index"])

    def test_no_unit_or_workspace_body_hardcodes_the_kit_path(self):
        import kit_verify
        errors: list[str] = []
        kit_verify.check_workspace_kit_paths(errors)
        for p in [*sorted((KIT / "skills").rglob("*.md")), *sorted((KIT / "agents").glob("*.md"))]:
            for n, line in enumerate(p.read_text(encoding="utf-8").split("\n"), 1):
                errors += [f"{p.relative_to(KIT)}:{n}: {m.group(0)}" for m in kit_verify.HARDCODED_KIT_PATH.finditer(line)]
        self.assertEqual(errors, [])


class ScriptHints(unittest.TestCase):
    def test_no_script_prints_a_clone_path_command(self):
        # #23: a hint a session follows says `$BATON/…` — a plugin install has no kit at `.claude/`. Comments and the
        # Makefile's own help (a human's terminal, where BATON is unset) are not hints; kit_verify's own path logic isn't either.
        import kit_verify
        pat = re.compile(kit_verify.HARDCODED_KIT_PATH.pattern.replace("(?<![~\\w>*/.$-])", "(?<![~\\w>*/.$\\\\-])"))
        files = [*(KIT / "context-db" / "bin").glob("*.py"), *(KIT / "skills").glob("*/*.py"), *(KIT / "skills").glob("*/*.sh"),
                 KIT / "sync-check.sh"]
        # #809: the harness's project agents directory (where a workspace-level agent file lives) is not the kit's
        # path; kit_profile.py names it once, in this constant, and every use goes through it.
        harness = (KIT / "context-db" / "bin" / "kit_profile.py", 'HARNESS_AGENTS_DIR = ".claude/agents/"')
        hits = []
        for f in sorted(files):
            for n, line in enumerate(f.read_text(encoding="utf-8").split("\n"), 1):
                if line.lstrip().startswith("#") or 'cited.startswith(".claude/skills/")' in line:
                    continue
                if (f, line) == harness:
                    continue
                hits += [f"{f.relative_to(KIT)}:{n}: {m.group(0)}" for m in pat.finditer(line)]
        self.assertEqual(hits, [])
        self.assertIn(harness[1], harness[0].read_text(encoding="utf-8").split("\n"))  # the exemption names a live line

    def test_harness_agents_dir_exemption_covers_that_constant_only(self):
        # #809: the exemption above is the constant's exact definition line in kit_profile.py — the same literal in any
        # other line, or another `.claude/<kit dir>` path on that constant, is still a hit.
        import kit_verify
        pat = re.compile(kit_verify.HARDCODED_KIT_PATH.pattern.replace("(?<![~\\w>*/.$-])", "(?<![~\\w>*/.$\\\\-])"))
        self.assertEqual(kit_profile.HARNESS_AGENTS_DIR, ".claude/agents/")
        for line in ('rel = f"`.claude/agents/{agent}.md`"', 'HARNESS_AGENTS_DIR = ".claude/skills/"'):
            self.assertTrue(pat.search(line), line)
        src = (KIT / "context-db" / "bin" / "kit_profile.py").read_text(encoding="utf-8").split("\n")
        self.assertEqual([l for l in src if not l.lstrip().startswith("#") and pat.search(l)],
                         ['HARNESS_AGENTS_DIR = ".claude/agents/"'])

    def test_setup_sh_prints_no_literal_clone_path(self):
        # #69: setup.sh runs on every install mode, so a line it prints names the kit through $KITREF (`.claude` on a
        # clone, the kit's own path otherwise) or labels it by $MODE — never a literal `.claude/<kit file>`, which on a
        # plugin install points at nothing. sync-check.sh is covered above. sync.sh is not scanned: it drives only the
        # workspace's `.claude/` clone (`make claude_sync`), so `.claude/` is where its kit really is. Workspace wiring
        # (`.claude/WORKSPACE.md`, `.claude/workspace.mk`, `.claude/settings.local.json`) is not a kit path.
        import kit_verify
        pat = re.compile(kit_verify.HARDCODED_KIT_PATH.pattern
                         .replace("(?<![~\\w>*/.$-])", "(?<![~\\w>*/.$\\\\-])")
                         .replace("skills/|", "skills\\b|CLAUDE\\.example\\.md|sync\\.sh|"))
        hits = []
        for n, line in enumerate((KIT / "setup.sh").read_text(encoding="utf-8").split("\n"), 1):
            if line.lstrip().startswith("#") or not re.search(r"\b(echo|printf)\b", line):
                continue
            hits += [f"setup.sh:{n}: {m.group(0)}" for m in pat.finditer(line)]
        self.assertEqual(hits, [])
        # the pattern still catches what #69 fixed
        for bad in ('echo "  workspace (.claude/skills): x"', 'echo "then make -C .claude/context-db index"',
                    'echo "created CLAUDE.md from .claude/CLAUDE.example.md"'):
            self.assertTrue(pat.search(bad), bad)


class KitHealthOnAPluginInstall(unittest.TestCase):
    def load(self, kit: Path, ws: Path):
        spec = importlib.util.spec_from_file_location("kit_health_plugin_test", KIT / "skills" / "kit-health" / "kit-health.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        mod.KIT, mod.CTX, mod.ROOT = kit, ws / ".context", ws
        return mod

    def test_kit_repo_head_and_version_come_from_the_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = fake_install(Path(tmp))
            with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(Path(tmp) / "none")}):
                kh = self.load(kit, Path(tmp) / "ws")
                self.assertEqual(kh.kit_repo(), f"{OWNER}/kit")  # its own install lines are not a leak
                self.assertIn("kit", kh.kit_dependencies())
                self.assertEqual(kh.kit_head(), SHA)
                self.assertEqual(kh.kit_version(), "v1.2.3")

    def test_zone_warning_on_a_plugin_install_names_the_option(self):
        # #30: Bash sees only the hook's WORKSPACE_TZ export, never CLAUDE_PLUGIN_OPTION_TZ
        with tempfile.TemporaryDirectory() as tmp:
            kit = fake_install(Path(tmp))
            env = {k: v for k, v in os.environ.items() if not k.startswith(("WORKSPACE_", "CLAUDE_PLUGIN_OPTION_"))}
            with mock.patch.dict(os.environ, {**env, "WORKSPACE_TZ": "nowhere-zone"}, clear=True):
                kh = self.load(kit, Path(tmp) / "ws")
                r = kh.Report(); kh.zone_warning(r, kh.identity_sources())
            hits = [l for l in r.lines if "not an IANA zone" in l]
            self.assertTrue(hits and "/plugin configure ai-baton" in hits[0], r.lines)

    def test_dangling_workspace_wiring_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = fake_install(Path(tmp))
            ws = Path(tmp) / "ws"
            (ws / ".context").mkdir(parents=True)
            (ws / "CLAUDE.md").write_text("# me\n\n@.claude/WORKSPACE.md\n@.context/reference/environment.md\n", encoding="utf-8")
            (ws / "Makefile").write_text("include .claude/workspace.mk\n", encoding="utf-8")
            kh = self.load(kit, ws)
            r = kh.Report(); kh.sec_machine(r)
            errs = [l for l in r.lines if "❌" in l]
            self.assertTrue(any("WORKSPACE.md" in l and "remove the line" in l and "SessionStart hook" in l for l in errs), r.lines)
            self.assertTrue(any("workspace.mk" in l and "missing" in l and "remove the line" in l for l in errs), r.lines)
            self.assertFalse(any("✅" in l and ("WORKSPACE.md" in l or "workspace.mk" in l) for l in r.lines), r.lines)
            # the plugin-path wiring (#3): no import, no include, the hook injects WORKSPACE.md into a kit workspace
            (ws / ".context" / "reference" / "env").mkdir(parents=True)
            (ws / "CLAUDE.md").write_text("# me\n\n@.context/reference/environment.md\n", encoding="utf-8")
            (ws / "Makefile").write_text("fleet:\n\ttrue\n", encoding="utf-8")
            r = kh.Report(); kh.sec_machine(r)
            self.assertFalse([l for l in r.lines if "❌" in l and ("WORKSPACE.md" in l or "workspace.mk" in l)], r.lines)
            self.assertTrue(any("✅" in l and "SessionStart hook" in l for l in r.lines), r.lines)
            (ws / "CLAUDE.md").write_text("# me\n\n@.claude/WORKSPACE.md\n@.context/reference/environment.md\n", encoding="utf-8")
            (ws / "Makefile").write_text("include .claude/workspace.mk\n", encoding="utf-8")
            (ws / ".claude").mkdir()
            (ws / ".claude" / "WORKSPACE.md").write_text("rules\n", encoding="utf-8")
            (ws / ".claude" / "workspace.mk").write_text("\n", encoding="utf-8")
            r = kh.Report(); kh.sec_machine(r)
            self.assertTrue(any("✅" in l and "imports `@.claude/WORKSPACE.md`" in l for l in r.lines), r.lines)
            self.assertTrue(any("✅" in l and "includes `.claude/workspace.mk`" in l for l in r.lines), r.lines)


if __name__ == "__main__":
    unittest.main()
