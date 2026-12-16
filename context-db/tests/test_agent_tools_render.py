"""#809: on a plugin install setup renders the review agents' workspace-level files (`<root>/.claude/agents/
review-runner.md`, `triage.md`) with a `tools:` allow-list from the env store, so a spawn by the bare name stops paying
for every connector schema. A rendered list is shorter than what the agent inherits only where the kit shows the
agent does not need the missing tool; where it cannot (a needed key unset, a connector no key names), it inherits
(#779 DW-3). Each session start (`session-env --update`) re-renders a file whose kit text or env inputs changed.
`kit-health` § 4 fails when a rendered list lacks an MCP id the store names (#779 DW-4). A clone install gets nothing
rendered. Every spawn site names the bare agent first and `ai-baton:<name>` as the fall-back. Every probe runs on a
`mktemp` workspace, never the live one. Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parents[2]
BIN = KIT / "context-db" / "bin"
sys.path.insert(0, str(BIN))
import fsutil  # noqa: E402
import kit_profile  # noqa: E402

SYSTEMS_OFF = {n: False for n in ("jira", "slack", "notion", "datalake", "airflow", "dbt",
                                  "aws_sso", "incident_io", "lattice", "signed_commits")}
SEARCH = "mcp__" + "tracker__search_issues"  # an MCP id shape, assembled so no scanner reads it as an install's id
JIRA = {"systems": {"jira": True}, "config": {"tracker": {"mcp_tools": {"search": SEARCH}}}}
RUNNER_BASE = ["Bash", "Read", "Write", "Grep", "Glob", "Agent"]

# The audit behind each base list (the pull request's audit table): (file, the text that asks for the tool, agent, tool).
AUDIT = (
    ("agents/review-runner.md", "bin/kgh", "review-runner", "Bash"),
    ("agents/review-runner.md", "Write `$CTX/triage.json`", "review-runner", "Write"),
    ("agents/review-runner.md", "subagent_type: review-lens", "review-runner", "Agent"),
    ("agents/review-runner.md", "grep -n <pattern>", "review-runner", "Grep"),
    ("skills/pr-scan/SKILL.md", "bash $BATON/skills/pr-scan/pr-scan.sh --brief", "triage", "Bash"),
    ("skills/kit-health/SKILL.md", "For each of these SKILL.md/agent files", "triage", "Read"),
    ("skills/ticket-carousel/SKILL.md", "Given a URL or repo", "triage", "WebFetch"),
    ("skills/pr-event-brief/SKILL.md", "skill `gh-cli`, read as a file: no Skill tool here", "triage", "Read"),
    ("skills/swarm-inbox/SKILL.md", "skill `gh-cli`, read as a file: no Skill tool here", "triage", "Read"),
    ("skills/swarm-inbox/SKILL.md", "skill `slack-draft`", "triage", "inherit when slack is on"),
    ("skills/alerts-sweep/SKILL.md", "slack_read_channel", "triage", "inherit when slack is on"),
    ("skills/pr-review/reference/stakeholder-impact.md", "the BI tool's MCP search", "review-runner",
     "inherit when datalake is on"),
)


def store(systems: dict | None = None, config: dict | None = None):
    """Patch the env store: `systems.*` flags on top of all-off, plus dotted config keys."""
    cfg = {"systems": {**SYSTEMS_OFF, **(systems or {})}, **(config or {})}

    def get(path, default=None):
        cur = cfg
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    return mock.patch.object(kit_profile, "get", side_effect=get)


class Patched(unittest.TestCase):
    def use(self, **kw):
        p = store(**kw)
        p.start()
        self.addCleanup(p.stop)

    def workspace(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ws = Path(tmp.name).resolve()
        (ws / ".context" / "reference" / "env").mkdir(parents=True)
        return ws


class Render(Patched):
    """DW-2: the `tools:` line comes from the env store; an unset key or an unnamed connector falls back to inherit."""

    def test_jira_on_with_a_full_id_lists_it_after_the_base_tools(self):
        self.use(**JIRA)
        text, tools, why = kit_profile.render_agent("review-runner")
        self.assertEqual(tools, RUNNER_BASE + [SEARCH])
        self.assertIn(f"\ntools: {', '.join(RUNNER_BASE)}, {SEARCH}\n", text)
        self.assertNotIn("\ndisallowedTools:", text)  # replaced by the allow-list
        self.assertEqual(why, "")

    def test_an_unset_key_falls_back_to_inherit(self):
        self.use(systems={"jira": True})
        text, tools, why = kit_profile.render_agent("review-runner")
        self.assertIsNone(tools)
        self.assertIn("tracker.mcp_tools.search is unset", why)
        self.assertNotIn("\ntools:", text)
        self.assertIn("\ndisallowedTools:", text)  # inherit, exactly as the kit's file

    def test_a_name_without_its_connector_prefix_inherits(self):
        self.use(systems={"jira": True}, config={"tracker": {"mcp_tools": {"search": "search_issues"}}})
        self.assertIsNone(kit_profile.agent_tools("triage")[0])

    def test_datalake_on_makes_the_runner_inherit(self):
        # the runner's step 5 uses the BI tool's MCP search, which no key names: a list would file every
        # modelling review's BI consumers as "MCP unavailable"
        self.use(systems={"datalake": True})
        tools, _ids, why, _inputs = kit_profile.agent_tools("review-runner")
        self.assertIsNone(tools)
        self.assertIn("systems.datalake", why)

    def test_any_connector_no_key_names_makes_both_inherit(self):
        for flag in ("slack", "notion", "incident_io", "datalake"):
            self.use(systems={flag: True})
            for agent in kit_profile.AGENT_TOOLS:
                self.assertIsNone(kit_profile.agent_tools(agent)[0], (flag, agent))

    def test_every_other_key_and_the_whole_body_are_kept(self):
        self.use()
        for agent in kit_profile.AGENT_TOOLS:
            src = (KIT / "agents" / f"{agent}.md").read_text(encoding="utf-8")
            text, _tools, _why = kit_profile.render_agent(agent)
            body = src.split("\n---\n", 1)[1]
            self.assertTrue(text.endswith("\n---\n" + body), agent)
            for ln in src.split("\n---\n", 1)[0].splitlines()[1:]:
                if not ln.startswith("disallowedTools:"):
                    self.assertIn(ln, text.splitlines(), agent)
            self.assertRegex(text, rf'\n  rendered: "{agent} \S+ sha256:[0-9a-f]{{12}} env:[0-9a-f]{{12}} out:[0-9a-f]{{12}}"\n')


class BaseLists(unittest.TestCase):
    """Item 1 of the re-brief: each base list grants nothing the kit file denies, and holds what the audit found."""

    def test_nothing_denied_is_granted(self):
        for agent, spec in kit_profile.AGENT_TOOLS.items():
            text = (KIT / "agents" / f"{agent}.md").read_text(encoding="utf-8")
            denied = re.search(r"^disallowedTools:\s*(.*)$", text, re.M)
            self.assertIsNotNone(denied, agent)
            denied_set = {t.strip() for t in denied.group(1).split(",")}
            self.assertEqual(set(spec["base"]) & denied_set, set(), agent)

    def test_the_audited_needs_are_in_the_lists(self):
        for path, needle, agent, tool in AUDIT:
            flat = " ".join((KIT / path).read_text(encoding="utf-8").split())
            self.assertIn(needle, flat, f"{path} no longer asks for it: re-audit {agent}'s base list")
            if tool.startswith("inherit when "):
                flag = tool.split()[-3]
                self.assertNotIn(flag, kit_profile.AGENT_TOOLS[agent]["systems"], (path, agent, flag))
            else:
                self.assertIn(tool, kit_profile.AGENT_TOOLS[agent]["base"], (path, agent))


class Write(Patched):
    def setUp(self):
        self.ws = self.workspace()
        self.use(**JIRA)

    def test_writes_both_files_and_a_rerun_is_unchanged(self):
        first = kit_profile.render_agents(self.ws)
        self.assertEqual(len(first), 2, first)
        self.assertTrue(all(" rendered — tools: " in m for m in first), first)
        self.assertTrue(all(" unchanged — " in m for m in kit_profile.render_agents(self.ws)))

    def test_a_file_the_kit_did_not_write_is_left_alone(self):
        own = self.ws / ".claude" / "agents" / "triage.md"
        own.parent.mkdir(parents=True)
        own.write_text("---\nname: triage\n---\nmine\n", encoding="utf-8")
        msgs = kit_profile.render_agents(self.ws)
        self.assertEqual(own.read_text(encoding="utf-8"), "---\nname: triage\n---\nmine\n")
        self.assertTrue(any("triage.md is the workspace's own" in m for m in msgs), msgs)

    def test_a_hand_edited_rendered_file_is_kept_as_bak(self):
        kit_profile.render_agents(self.ws)
        f = self.ws / ".claude" / "agents" / "triage.md"
        edited = f.read_text(encoding="utf-8") + "\nmy note\n"
        f.write_text(edited, encoding="utf-8")
        self.use(systems={"jira": True})  # the store changed: a re-render is due
        msgs = kit_profile.render_agents(self.ws)
        bak = f.with_name("triage.md.bak")
        self.assertEqual(bak.read_text(encoding="utf-8"), edited)
        self.assertIn(f"agents: replaced a changed file, the old text is {bak}", msgs)
        self.assertFalse((f.with_name("review-runner.md.bak")).exists())  # not edited: no copy

    def test_a_clone_gets_one_line_and_nothing_written(self):
        msgs = kit_profile.render_agents(self.ws, mode="clone")
        self.assertEqual(len(msgs), 1)
        self.assertIn("clone install", msgs[0])
        self.assertFalse((self.ws / ".claude" / "agents").exists())
        (self.ws / ".claude").mkdir()
        (self.ws / ".claude" / "WORKSPACE.md").write_text("kit\n", encoding="utf-8")  # the session-start probe
        self.assertEqual(len(kit_profile.render_agents(self.ws)), 1)
        self.assertEqual(kit_profile.refresh_agents({"CLAUDE_PROJECT_DIR": str(self.ws)}), [])


class SessionStart(Patched):
    """Item 3: `session-env --update` re-renders a rendered file when its kit text or env inputs changed."""

    def setUp(self):
        self.ws = self.workspace()
        self.env = {"CLAUDE_PROJECT_DIR": str(self.ws)}
        self.use()
        kit_profile.render_agents(self.ws)  # setup ran before env-init filled the store: the bare list
        self.f = self.ws / ".claude" / "agents" / "review-runner.md"

    def test_a_store_changed_after_the_render_re_renders(self):
        self.use(**JIRA)
        msgs = kit_profile.refresh_agents(self.env)
        self.assertEqual(len(msgs), 2, msgs)
        self.assertIn(SEARCH, self.f.read_text(encoding="utf-8"))

    def test_nothing_changed_writes_nothing(self):
        before = self.f.stat().st_mtime_ns
        self.assertEqual(kit_profile.refresh_agents(self.env), [])
        self.assertEqual(self.f.stat().st_mtime_ns, before)

    def test_a_changed_kit_file_re_renders(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        kit = Path(tmp.name)
        shutil.copytree(KIT / "agents", kit / "agents")
        p = kit / "agents" / "triage.md"
        p.write_text(p.read_text(encoding="utf-8") + "\nA new line from a plugin update.\n", encoding="utf-8")
        msgs = kit_profile.render_agents(self.ws, kit=kit, only_stale=True)
        self.assertEqual(len(msgs), 1, msgs)
        self.assertIn("A new line from a plugin update.", (self.ws / ".claude" / "agents" / "triage.md").read_text(encoding="utf-8"))

    def test_a_failing_write_is_one_line_never_an_exception(self):
        self.use(**JIRA)
        with mock.patch.object(fsutil, "atomic_write", side_effect=OSError("disk full")):
            msgs = kit_profile.refresh_agents(self.env)
        self.assertEqual(msgs, ["agents: the session-start re-render failed: disk full"])

    def test_a_changed_base_list_alone_re_renders(self):
        spec = dict(kit_profile.AGENT_TOOLS["triage"], base=("Bash", "Read"))
        with mock.patch.dict(kit_profile.AGENT_TOOLS, {"triage": spec}):
            msgs = kit_profile.refresh_agents(self.env)
        self.assertEqual(len(msgs), 1, msgs)
        self.assertIn("\ntools: Bash, Read\n", (self.ws / ".claude" / "agents" / "triage.md").read_text(encoding="utf-8"))

    def test_a_hand_edit_with_unchanged_inputs_is_kept_and_replaced(self):
        edited = self.f.read_text(encoding="utf-8") + "\nmine\n"
        self.f.write_text(edited, encoding="utf-8")
        msgs = kit_profile.refresh_agents(self.env)
        bak = self.f.with_name("review-runner.md.bak")
        self.assertIn(f"agents: replaced a changed file, the old text is {bak}", msgs)
        self.assertEqual(bak.read_text(encoding="utf-8"), edited)
        self.assertNotIn("\nmine\n", self.f.read_text(encoding="utf-8"))
        self.assertEqual(kit_profile.refresh_agents(self.env), [])  # a second session start: nothing to do

    def test_a_second_hand_edit_never_replaces_the_first_bak(self):
        first = self.f.read_text(encoding="utf-8") + "\nfirst\n"
        self.f.write_text(first, encoding="utf-8")
        kit_profile.refresh_agents(self.env)
        second = self.f.read_text(encoding="utf-8") + "\nsecond\n"
        self.f.write_text(second, encoding="utf-8")
        msgs = kit_profile.refresh_agents(self.env)
        bak = self.f.with_name("review-runner.md.bak")
        self.assertEqual(bak.read_text(encoding="utf-8"), first)
        stamped = [p for p in self.f.parent.glob("review-runner.md.*.bak")]
        self.assertEqual(len(stamped), 1, msgs)
        self.assertEqual(stamped[0].read_text(encoding="utf-8"), second)
        self.assertTrue(any(str(stamped[0]) in m for m in msgs), msgs)

    def test_two_session_starts_at_once_keep_the_users_text(self):
        # both judged the same edited text; the second finds the .bak holding it and adds no copy; a .bak with
        # other text is never replaced
        edited = self.f.read_text(encoding="utf-8") + "\nmine\n"
        self.assertEqual(kit_profile._keep_bak(self.f, edited), self.f.with_name("review-runner.md.bak"))
        self.assertIsNone(kit_profile._keep_bak(self.f, edited))
        self.assertNotEqual(kit_profile._keep_bak(self.f, "a fresh render"), self.f.with_name("review-runner.md.bak"))
        self.assertEqual(self.f.with_name("review-runner.md.bak").read_text(encoding="utf-8"), edited)

    def test_a_failed_write_leaves_the_old_file_whole(self):
        before = self.f.read_text(encoding="utf-8")
        self.use(**JIRA)
        with mock.patch.object(os, "replace", side_effect=OSError("rename failed")):
            with self.assertRaises(OSError):
                kit_profile.render_agents(self.ws)
        self.assertEqual(self.f.read_text(encoding="utf-8"), before)
        self.assertEqual(sorted(p.name for p in self.f.parent.iterdir()), ["review-runner.md", "triage.md"])

    def test_a_recorded_plugin_mode_wins_over_an_old_workspace_md(self):
        (self.ws / ".claude" / "WORKSPACE.md").write_text("an old copy\n", encoding="utf-8")
        self.use(systems={"jira": True}, config={"kit": {"install_mode": "plugin"},
                                                 "tracker": {"mcp_tools": {"search": SEARCH}}})
        self.assertEqual(len(kit_profile.refresh_agents(self.env)), 2)
        self.assertIn(SEARCH, self.f.read_text(encoding="utf-8"))
        self.use(config={"kit": {"install_mode": "clone"}})
        self.assertEqual(kit_profile.refresh_agents(self.env), [])

    def test_the_hook_command_calls_it(self):
        src = (BIN / "kit_profile.py").read_text(encoding="utf-8")
        branch = src.split('elif cmd == "session-env":', 1)[1].split("elif cmd ==", 1)[0]
        self.assertIn("refresh_agents()", branch)


class SessionEnvCli(unittest.TestCase):
    """The hook's own command on a real store: a replaced hand-edit is one line on stdout (the session sees it) and
    one in the hook log (stderr); the exit stays 0."""

    def test_the_old_text_line_reaches_the_session(self):
        with tempfile.TemporaryDirectory() as t:
            ws = Path(t).resolve()
            env_dir = ws / ".context" / "reference" / "env"
            env_dir.mkdir(parents=True)
            (env_dir / "config.json").write_text(json.dumps({"systems": SYSTEMS_OFF, "kit": {"install_mode": "plugin"}}),
                                                 encoding="utf-8")
            e = {k: v for k, v in os.environ.items() if k not in ("WORKSPACE_TZ", "CLAUDE_CODE_SESSION_ID")}
            e.update({"CONTEXT_ROOT": str(ws / ".context"), "CLAUDE_PROJECT_DIR": str(ws)})
            subprocess.run([sys.executable, str(BIN / "kit_profile.py"), "render-agents", "--root", str(ws)],
                           env=e, capture_output=True, text=True, check=True)
            f = ws / ".claude" / "agents" / "triage.md"
            f.write_text(f.read_text(encoding="utf-8") + "\nmine\n", encoding="utf-8")
            envfile = ws / "env.sh"
            p = subprocess.run([sys.executable, str(BIN / "kit_profile.py"), "session-env", "--update", str(envfile)],
                               env=e, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            line = f"agents: replaced a changed file, the old text is {f.with_name('triage.md.bak')}"
            self.assertIn(f"ai-baton: {line}", p.stdout)
            self.assertIn(f"kit_profile: {line}", p.stderr)


class Cli(unittest.TestCase):
    """setup.sh's call, end to end on a real store: one subprocess for the render, one for bad usage."""

    def test_render_agents_from_a_store_and_bad_usage(self):
        with tempfile.TemporaryDirectory() as t:
            ws = Path(t).resolve()
            env_dir = ws / ".context" / "reference" / "env"
            env_dir.mkdir(parents=True)
            (env_dir / "config.json").write_text(json.dumps(
                {"systems": {**SYSTEMS_OFF, "jira": True}, "tracker": {"kind": "jira", "mcp_tools": {"search": SEARCH}}}),
                encoding="utf-8")
            e = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
            e["CONTEXT_ROOT"] = str(ws / ".context")
            p = subprocess.run([sys.executable, str(BIN / "kit_profile.py"), "render-agents", "--root", str(ws),
                                "--mode", "plugin"], env=e, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            runner = (ws / ".claude" / "agents" / "review-runner.md").read_text(encoding="utf-8")
            self.assertIn(f"\ntools: {', '.join(RUNNER_BASE)}, {SEARCH}\n", runner)
            bad = subprocess.run([sys.executable, str(BIN / "kit_profile.py"), "render-agents", "--root", str(ws),
                                  "--mode", "nonsense"], env=e, capture_output=True, text=True)
            self.assertEqual(bad.returncode, 2)


class SetupStep(unittest.TestCase):
    """setup.sh step 6 (`== agents ==`) run on its own (tests.test_setup_sh's scenarios do not reach it): a clone is
    one line and nothing written; a failed render is a WARNING and setup goes on."""

    def step(self) -> str:
        text = (KIT / "setup.sh").read_text(encoding="utf-8")
        block = text.split('echo "== agents =="\n', 1)[1].split('\necho\necho "== skills =="', 1)[0]
        self.assertIn('--mode "$WANT"', block)
        return block

    def run_step(self, projects: str, want: str) -> subprocess.CompletedProcess:
        script = f'set -eu\nHERE="{KIT}"\nCONTEXT="{projects}/.context"\nPROJECTS="{projects}"\nWANT="{want}"\n' \
                 + self.step() + '\necho "after the step"\n'
        e = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        return subprocess.run(["sh", "-c", script], env=e, capture_output=True, text=True)

    def test_clone_is_one_line_and_a_failure_is_not_fatal(self):
        with tempfile.TemporaryDirectory() as t:
            r = self.run_step(t, "clone")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("a clone install", r.stdout)
            self.assertFalse((Path(t) / ".claude").exists())
            r = self.run_step(str(Path(t) / "no-such-dir"), "plugin")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("WARNING: kit_profile.py render-agents failed (rc=2)", r.stderr)
            self.assertIn("after the step", r.stdout)


def load_kit_health():
    spec = importlib.util.spec_from_file_location("kit_health_809", KIT / "skills" / "kit-health" / "kit-health.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


class Health(Patched):
    """DW-3: kit-health § 4 fails on a rendered list that lacks an env-store id."""

    @classmethod
    def setUpClass(cls):
        cls.kh = load_kit_health()

    def setUp(self):
        self.ws = self.workspace()

    def check(self):
        r = self.kh.Report()
        self.kh.agent_tools_wiring(r, self.ws)
        return r, "\n".join(r.lines)

    def counts(self, r):
        return r.counts[self.kh.ERR], r.counts[self.kh.WARN], r.counts[self.kh.OK]

    def test_a_fresh_render_is_ok(self):
        self.use(**JIRA)
        kit_profile.render_agents(self.ws)
        r, text = self.check()
        self.assertEqual(self.counts(r), (0, 0, 2), text)

    def test_a_rendered_list_lacking_a_store_id_fails(self):
        self.use()
        kit_profile.render_agents(self.ws)  # rendered while jira was off
        self.use(**JIRA)
        r, text = self.check()
        self.assertEqual(r.counts[self.kh.ERR], 2, text)  # both agents read the tracker
        self.assertIn(f"lacks `{SEARCH}`", text)

    def test_a_list_where_the_store_now_says_inherit_fails(self):
        self.use()
        kit_profile.render_agents(self.ws)
        self.use(systems={"jira": True})  # the key is unset: the agent must inherit
        r, text = self.check()
        self.assertEqual(r.counts[self.kh.ERR], 2, text)

    def test_an_older_kit_version_is_reported(self):
        self.use()
        kit_profile.render_agents(self.ws)
        f = self.ws / ".claude" / "agents" / "triage.md"
        f.write_text(f.read_text(encoding="utf-8").replace('rendered: "triage ', 'rendered: "triage 0', 1), encoding="utf-8")
        r, text = self.check()
        self.assertEqual(self.counts(r)[:2], (0, 1), text)
        self.assertIn("rendered from kit version 0", text)

    def test_same_version_other_text_is_reported(self):
        self.use()
        kit_profile.render_agents(self.ws)
        f = self.ws / ".claude" / "agents" / "triage.md"
        f.write_text(re.sub(r"sha256:[0-9a-f]{12}", "sha256:000000000000", f.read_text(encoding="utf-8"), count=1),
                     encoding="utf-8")
        r, text = self.check()
        self.assertEqual(self.counts(r)[:2], (0, 1), text)
        self.assertIn("another text of the kit's `triage` (same version)", text)

    def test_the_workspaces_own_file_is_reported(self):
        self.use()
        kit_profile.render_agents(self.ws)
        (self.ws / ".claude" / "agents" / "triage.md").write_text("---\nname: triage\n---\nmine\n", encoding="utf-8")
        r, text = self.check()
        self.assertEqual(self.counts(r)[:2], (0, 1), text)
        self.assertIn("is the workspace's own", text)

    def test_a_malformed_store_is_a_warn_row_not_an_abort(self):
        self.use()
        kit_profile.render_agents(self.ws)
        with mock.patch.object(kit_profile, "agent_tools", side_effect=SystemExit("kb: config.json is not JSON")):
            r, text = self.check()
        self.assertEqual(self.counts(r), (0, 1, 0), text)
        self.assertIn("could not be checked: kb: config.json is not JSON", text)

    def test_missing_files_warn_and_a_clone_is_information(self):
        self.use()
        r, text = self.check()
        self.assertEqual(self.counts(r)[:2], (0, 2), text)
        (self.ws / ".claude").mkdir()
        (self.ws / ".claude" / "WORKSPACE.md").write_text("kit\n", encoding="utf-8")
        r, text = self.check()
        self.assertEqual(self.counts(r), (0, 0, 1), text)
        self.assertIn("nothing is rendered", text)


SPAWN = re.compile(r'subagent_type: "(review-runner|triage)"|fork `(triage)`|spawns? the `(review-runner|triage)` agent')


class BareNameFirst(unittest.TestCase):
    """Every spawn site by name (an `Agent` call or a `fork `triage``) gives the bare name first and the plugin-prefixed
    one as the fall-back within its next lines; a new spawn site without the rule fails here. (A forked skill's
    `agent: triage` frontmatter is resolved by the harness, which picks the workspace-level file: no text branch.)"""

    def test_every_spawn_site(self):
        sites = 0
        for path in sorted([*KIT.glob("skills/**/*.md"), *KIT.glob("agents/*.md"), *KIT.glob("docs/*.md")]):
            lines = path.read_text(encoding="utf-8").splitlines()
            for n, ln in enumerate(lines):
                m = SPAWN.search(ln)
                if not m:
                    continue
                agent = m.group(1) or m.group(2) or m.group(3)
                near = " ".join(" ".join(lines[max(0, n - 4):n + 4]).split())
                sites += 1
                self.assertIn(f'`"ai-baton:{agent}"` only when the Agent tool lists no bare `{agent}`', near,
                              f"{path.relative_to(KIT)}:{n + 1} spawns `{agent}` without the fall-back rule")
        self.assertGreaterEqual(sites, 5)


if __name__ == "__main__":
    unittest.main()
