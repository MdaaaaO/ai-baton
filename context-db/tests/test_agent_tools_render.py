"""#809: on a plugin install setup renders the review agents' workspace-level files (`<root>/.claude/agents/
review-runner.md`, `triage.md`) with a `tools:` allow-list from the env store, so a spawn by the bare name stops paying
for every connector schema; it falls back to inherit when a needed key is unset (#779 DW-3). `kit-health` § 4 fails
when a rendered list lacks an MCP id the store names (#779 DW-4) and warns on a file rendered from another kit
version. A clone install gets nothing rendered. The skills spawn by the bare name first, the plugin-prefixed one as the
fall-back. Every probe runs on a `mktemp` workspace and store, never the live one. Stdlib unittest.
Run: make -C .claude/context-db test."""
from __future__ import annotations
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parents[2]
BIN = KIT / "context-db" / "bin"
sys.path.insert(0, str(BIN))
import kb  # noqa: E402
import kit_profile  # noqa: E402

SYSTEMS_OFF = {n: False for n in ("jira", "slack", "notion", "datalake", "airflow", "dbt",
                                  "aws_sso", "incident_io", "lattice", "signed_commits")}
SEARCH = "mcp__" + "tracker__search_issues"  # an MCP id shape, assembled so no scanner reads it as an install's id
SQL = "mcp__" + "warehouse__run_sql"


def store(systems: dict | None = None, config: dict | None = None, rows: dict | None = None):
    """Patch the env store: `systems.*` flags on top of all-off, dotted config keys, and `<system>.<kind> <name>` rows."""
    cfg = {"systems": {**SYSTEMS_OFF, **(systems or {})}, **(config or {})}

    def get(path, default=None):
        cur = cfg
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    rows = rows or {}
    stack = [mock.patch.object(kit_profile, "get", side_effect=get),
             mock.patch.object(kb, "get", side_effect=lambda s, k, n: rows.get(f"{s}.{k} {n}"))]
    return stack


class Patched(unittest.TestCase):
    def use(self, **kw):
        for p in store(**kw):
            p.start()
            self.addCleanup(p.stop)


class Render(Patched):
    """DW-2: the `tools:` line comes from the env store; an unset key falls back to inherit."""

    def test_jira_on_with_a_full_id_lists_it_after_the_base_tools(self):
        self.use(systems={"jira": True}, config={"tracker": {"mcp_tools": {"search": SEARCH}}})
        text, tools, why = kit_profile.render_agent("review-runner")
        self.assertEqual(tools, ["Bash", "Read", "Write", "Grep", "Glob", "Agent", SEARCH])
        self.assertIn(f"\ntools: Bash, Read, Write, Grep, Glob, Agent, {SEARCH}\n", text)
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
        _text, tools, why = kit_profile.render_agent("triage")
        self.assertIsNone(tools)
        self.assertIn("not a full `mcp__<server>__<tool>` id", why)

    def test_datalake_needs_the_sql_row_and_takes_an_optional_probe(self):
        self.use(systems={"datalake": True}, rows={"datalake.tool sql": SQL})
        tools, ids, _why = kit_profile.agent_tools("review-runner")
        self.assertEqual(ids, [SQL])  # the empty probe is optional: no tool, no inherit
        self.assertEqual(tools[-1], SQL)
        self.use(systems={"datalake": True})
        self.assertIsNone(kit_profile.agent_tools("review-runner")[0])

    def test_a_connector_no_key_names_makes_triage_inherit_but_not_the_runner(self):
        self.use(systems={"slack": True})
        self.assertIsNone(kit_profile.agent_tools("triage")[0])
        self.assertEqual(kit_profile.agent_tools("review-runner")[0], ["Bash", "Read", "Write", "Grep", "Glob", "Agent"])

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
            self.assertRegex(text, rf'\n  rendered: "{agent} \S+ sha256:[0-9a-f]{{12}}"\n')


class Write(Patched):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name).resolve()
        self.use(systems={"jira": True}, config={"tracker": {"mcp_tools": {"search": SEARCH}}})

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

    def test_a_clone_install_gets_one_line_and_nothing_written(self):
        (self.ws / ".claude").mkdir()
        (self.ws / ".claude" / "WORKSPACE.md").write_text("kit\n", encoding="utf-8")
        msgs = kit_profile.render_agents(self.ws)
        self.assertEqual(len(msgs), 1)
        self.assertIn("clone install", msgs[0])
        self.assertFalse((self.ws / ".claude" / "agents").exists())


class Cli(unittest.TestCase):
    """setup.sh's call, end to end on a real store: one subprocess."""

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
            p = subprocess.run([sys.executable, str(BIN / "kit_profile.py"), "render-agents", "--root", str(ws)],
                               env=e, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            runner = (ws / ".claude" / "agents" / "review-runner.md").read_text(encoding="utf-8")
            self.assertIn(f"\ntools: Bash, Read, Write, Grep, Glob, Agent, {SEARCH}\n", runner)
            bad = subprocess.run([sys.executable, str(BIN / "kit_profile.py"), "render-agents"],
                                 env=e, capture_output=True, text=True)
            self.assertEqual(bad.returncode, 2)

    def test_setup_runs_the_render(self):
        text = (KIT / "setup.sh").read_text(encoding="utf-8")
        self.assertIn('kit_profile.py" render-agents --root "$PROJECTS"', text)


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
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name).resolve()

    def check(self):
        r = self.kh.Report()
        self.kh.agent_tools_wiring(r, self.ws)
        return r, "\n".join(r.lines)

    def test_a_fresh_render_is_ok(self):
        self.use(systems={"jira": True}, config={"tracker": {"mcp_tools": {"search": SEARCH}}})
        kit_profile.render_agents(self.ws)
        r, text = self.check()
        self.assertEqual((r.counts[self.kh.ERR], r.counts[self.kh.WARN], r.counts[self.kh.OK]), (0, 0, 2), text)

    def test_a_rendered_list_lacking_a_store_id_fails(self):
        self.use()
        kit_profile.render_agents(self.ws)  # rendered while jira was off
        self.use(systems={"jira": True}, config={"tracker": {"mcp_tools": {"search": SEARCH}}})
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
        self.assertEqual((r.counts[self.kh.ERR], r.counts[self.kh.WARN]), (0, 1), text)
        self.assertIn("rendered from kit version 0", text)

    def test_missing_files_warn_and_a_clone_is_information(self):
        self.use()
        r, text = self.check()
        self.assertEqual((r.counts[self.kh.ERR], r.counts[self.kh.WARN]), (0, 2), text)
        (self.ws / ".claude").mkdir()
        (self.ws / ".claude" / "WORKSPACE.md").write_text("kit\n", encoding="utf-8")
        r, text = self.check()
        self.assertEqual((r.counts[self.kh.ERR], r.counts[self.kh.WARN], r.counts[self.kh.OK]), (0, 0, 1), text)
        self.assertIn("nothing is rendered", text)


class BareNameFirst(unittest.TestCase):
    """The skills spawn by the bare name (the workspace-level file) and name the plugin-prefixed one as the fall-back."""

    def test_pr_review_and_pr_scan(self):
        for skill, agent in (("pr-review", "review-runner"), ("pr-scan", "triage")):
            flat = " ".join((KIT / "skills" / skill / "SKILL.md").read_text(encoding="utf-8").split())
            self.assertIn(f'subagent_type: "{agent}"', flat, skill)
            self.assertIn("the bare name first (setup's workspace-level copy", flat, skill)
            self.assertIn(f'`"ai-baton:{agent}"` only when the Agent tool lists no bare `{agent}`', flat, skill)


if __name__ == "__main__":
    unittest.main()
