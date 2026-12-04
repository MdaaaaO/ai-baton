"""agents/review-runner.md must state the runner's bundle-vs-live-read contract once, in a named section, so a
reader cannot land on the flat "the runner works from the bundle only" claim in one spot and a live `gh api`
instruction a few lines later with no reasoned exception tying the two together. Since #48 the runner steps
live only there: skills/pr-review/SKILL.md and reference/runner.md point at that section and repeat none of
it. Text-shape checks only (no model judgement). Run: make -C .claude/context-db test."""
from __future__ import annotations
import json
import re
import sys
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SKILL = KIT / "skills" / "pr-review" / "SKILL.md"
RUNNER = KIT / "agents" / "review-runner.md"
RUNNER_REF = KIT / "skills" / "pr-review" / "reference" / "runner.md"
AUTO_RUNNER = KIT / "agents" / "auto-runner.md"
KGH = "$BATON/bin/kgh"
GH_ENV_FILES = ("agents/review-runner.md", "agents/auto-runner.md", "skills/pr-review/reference/runner.md",
                "skills/pr-event-brief/SKILL.md", "skills/swarm-inbox/SKILL.md")


def norm(text: str) -> str:
    """Collapse whitespace (including line wraps) so a search string does not depend on exactly where the
    prose happens to wrap."""
    return re.sub(r"\s+", " ", text)


class BundleContract(unittest.TestCase):
    def setUp(self):
        self.skill = SKILL.read_text(encoding="utf-8")
        self.runner = RUNNER.read_text(encoding="utf-8")
        self.ref = RUNNER_REF.read_text(encoding="utf-8")

    def test_runner_names_one_contract_section_with_its_exceptions(self):
        self.assertIn("### Contract", self.runner,
                      "agents/review-runner.md: no named § Contract section stating the "
                      "bundle-vs-live-read rule once")
        contract = self.runner.split("### Contract", 1)[1].split("**Do exactly this**", 1)[0]
        for step in ("step 2", "step 4", "step 5"):
            self.assertIn(step, contract, f"§ Contract does not name its {step} exception")

    def test_the_skill_points_at_the_runner_contract_and_repeats_no_step(self):
        self.assertNotIn("### Contract", self.skill,
                         "skills/pr-review/SKILL.md carries a second copy of the bundle-vs-live contract")
        flat = norm(self.skill)
        self.assertIn("agents/review-runner.md` § Contract", flat,
                      "skills/pr-review/SKILL.md does not point at the runner's § Contract")
        for step_text in ("fetch-context.sh", "## 1. Snapshot", "## 2. Load", "## 3. Review pass",
                          "## 4. Verify", "## 4b."):
            self.assertNotIn(step_text, self.skill, f"SKILL.md still writes out a runner step: {step_text}")

    def test_cost_model_table_points_to_the_contract_instead_of_repeating_the_blanket_claim(self):
        row = next(line for line in self.ref.splitlines() if line.startswith("| 1–4 snapshot"))
        self.assertIn("§ Contract", row,
                      "runner.md's cost-model table does not point readers at § Contract")
        self.assertNotIn("no `gh api contents`, `git show` or CI-log polling", row,
                          "the table repeats the old unconditional claim the exceptions elsewhere contradict")

    def test_step_2_review_rules_come_from_repo_rules_with_no_live_read(self):
        flat = norm(self.runner)
        step2 = flat.split("2. Run each of the four live", 1)[1].split("3. Review pass", 1)[0]
        self.assertIn("`repo-rules/<path>` for a file the PR did not touch (no live read)", step2, "step 2 does not read the rule files from repo-rules/")
        # the rules are the baseline's, never the PR's own head: a touched, renamed-away or deleted rule file is judged by base/<path>
        self.assertIn("from the baseline, never from the PR's own head", step2)
        self.assertIn("`base/<path>` for a file it touched, renamed away or deleted", step2)
        self.assertIn("one `NOTE:` line says the rules applied are the baseline's", step2)
        self.assertIn("A rule file the PR adds", step2)
        self.assertIn("a touched one with no `base/<path>` copy", step2)
        self.assertNotIn("from the bundle's `head/<path>`", step2)
        self.assertNotIn("one live `$BATON/bin/kgh api contents` read (the named exception", flat)
        self.assertNotIn("(live via `gh api contents", flat, "step 2 still states the old unconditional live-read claim")
        contract = flat.split("### Contract", 1)[1].split("**Do exactly this**", 1)[0]
        self.assertIn("Four reads are live", contract)
        self.assertNotIn("CLAUDE.md`/`AGENTS.md`", contract, "§ Contract still names a live read for the rule files")
        self.assertIn("`repo-rules/CLAUDE.md` and `repo-rules/AGENTS.md`", flat)
        # a rule file that could not be read is not read: the recommend cap names it, `absent` is a fact
        self.assertIn("`NOTE: not read: repo-rules/<file> (<reason>)`", step2)
        self.assertIn("`absent`", step2)
        self.assertIn("`recommend` is `COMMENT` at most, never `APPROVE-if-user-agrees`", step2, "the rule-file recommend cap is the only guard: no script checks it")
        # runner.md points at the cap's one home instead of copying it
        self.assertIn("`review-runner.md` step 2 is the one home of that cap", norm(self.ref))

    def test_modelling_flag_is_set_by_a_dbt_path(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import test_pr_review_scripts as base_tests
        h = base_tests.FetchContextStub("run_fetch")
        h.setUp()
        self.addCleanup(__import__("shutil").rmtree, h.tmp, True)

        def flag(name, previous=None):
            f = {"filename": name, "status": "modified", "changes": 2, "additions": 1, "deletions": 1}
            if previous:
                f["previous_filename"] = previous
            r, out = h.run_fetch([f])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return json.loads((out / "manifest.json").read_text())["modelling"]
        self.assertIs(flag("dbt/models/a.sql"), True)
        self.assertIs(flag("docs/guide.md"), False)
        self.assertIs(flag("docs/moved.md", previous="dbt/models/old.sql"), True)

    def test_modelling_path_filter_covers_macros_snapshots_seeds_and_the_project_file_only(self):
        """the filter text of fetch-context.sh itself, run by jq over name lists (no fetch): a repo with `models/` at its root is not covered"""
        import shutil
        import subprocess
        if not shutil.which("jq"):
            self.skipTest("jq needed")
        script = (KIT / "skills" / "pr-review" / "scripts" / "fetch-context.sh").read_text(encoding="utf-8")
        flt = re.search(r"--argjson modelling \"\$\(jq -c '([^']+)' ", script).group(1)

        def flag(f):
            r = subprocess.run(["jq", "-c", flt], input=json.dumps([f]), capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)
        for p in ("dbt/models/a.sql", "dbt/macros/m.sql", "dbt/snapshots/s.sql", "dbt/seeds/x.csv", "dbt/dbt_project.yml"):
            self.assertIs(flag({"filename": p}), True, p)
            self.assertIs(flag({"filename": "docs/moved.md", "previous_filename": p}), True, p)
        for p in ("models/root.sql", "dbt/docs/a.md", "dbt/dbt_project.yml.bak", "docs/guide.md"):
            self.assertIs(flag({"filename": p}), False, p)

    def test_the_runner_probes_the_datalake_early_and_the_main_session_does_not(self):
        flat = norm(self.runner)
        self.assertIn("**Datalake probe**", flat)
        self.assertIn("return `NEEDS datalake reauth` at once", flat)
        self.assertIn("`datalake.mcp_tools.probe`", flat)
        # the probe sits right after manifest.json is read, before diagram-plan.py; unattended, a bare NEEDS is a held row with its reason
        self.assertLess(flat.index("**Datalake probe**"), flat.index("diagram-plan.py"))
        self.assertIn("datalake reauth (alone: the step 1 probe failed; nothing else is returned)", flat)
        ref = norm(self.ref)
        self.assertIn("`--unattended`: nobody can reauth, so append a `held` row with `\"reason\":\"datalake_reauth\"`", ref)
        self.assertIn("the hold ends when the head moves or a person reviews it", ref)
        self.assertNotIn("Before spawning for a modelling PR", self.ref)
        self.assertNotRegex(self.runner + self.ref + (KIT / "skills/pr-review/reference/stakeholder-impact.md").read_text(encoding="utf-8"), r"\b4b\b")

    def test_runner_asks_for_the_not_reviewed_note_and_names_the_not_read_in_full_line(self):
        flat = norm(self.runner)
        self.assertIn("not reviewed: <path> (<reason>)", flat, "review-runner.md does not ask for the `not reviewed:` note")
        self.assertIn("coverage.unreadable", flat)
        self.assertIn("coverage.files_complete", flat)
        self.assertIn("not read in full: <path> (<reason>)", flat)
        self.assertRegex(flat, r"not read in full[^.]*at most 3 paths")
        self.assertIn("not reviewed:", norm(self.ref), "runner.md's NOTE row does not carry the not-reviewed lines to the walk")

    def test_unsettled_coverage_caps_recommend_at_comment(self):
        """The runner's text caps recommend; the approve_on_clean gate re-checks the coverage itself (#783)."""
        flat = norm(self.runner)
        for needle in ("`coverage.files_complete` is not `true`", "`coverage.unreadable` names a path that was not settled as above",
                       "`recommend` is `COMMENT` at most, never `APPROVE-if-user-agrees`",
                       "the live read or the compare of the copies"):
            self.assertIn(needle, flat, f"review-runner.md lost the recommend cap: {needle}")
        self.assertIn("`APPROVE-if-user-agrees` stays open", flat)
        self.assertNotIn("read in full through the one allowed live read", flat)
        self.assertIn("the script checks the same coverage itself", norm(self.ref))

    def test_auto_runner_falls_back_on_the_coverage_record_only(self):
        """The rule is keyed on bundle.json's coverage: missing record, files_complete not true, unreadable non-empty.
        A skipped.tsv row alone is no reason (a glob-skipped lockfile keeps its patch: the patch-bump class stays on)."""
        flat = norm(AUTO_RUNNER.read_text(encoding="utf-8"))
        for needle in ("no `coverage` record in `bundle.json`", "`coverage.files_complete` not `true`",
                       "a non-empty `coverage.unreadable`", "AUTO: fallback — bundle cannot show every touched file",
                       "A `skipped.tsv` row alone is no reason"):
            self.assertIn(needle, flat, f"auto-runner.md lost its coverage fallback: {needle}")
        self.assertNotIn("other `skipped.tsv` row", flat)

    def test_the_walk_note_row_carries_not_reviewed_and_the_runner_names_the_null_diff(self):
        row = norm(next(line for line in RUNNER_REF.read_text(encoding="utf-8").splitlines() if line.startswith("| `NOTE:`")))
        self.assertIn("`not reviewed: <path> (<reason>)`", row)
        self.assertIn("never read the sheet as covering it", row)
        runner = norm(self.runner)
        self.assertIn("whose `bundle.json` `diff` is null", runner)
        self.assertIn("`coverage.no_content`", runner)

    def test_the_generated_bundle_note_does_not_forbid_the_allowed_live_read(self):
        fetch = (KIT / "skills" / "pr-review" / "scripts" / "fetch-context.sh").read_text(encoding="utf-8")
        note = re.search(r'note: "([^"]*)"', fetch).group(1)
        self.assertNotIn("do not gh api contents", note)
        self.assertNotIn("git show", note)
        self.assertIn("one bounded live read is allowed", note)
        self.assertIn("agents/review-runner.md § Contract", note)


class GhEnvBeforeLiveReads(unittest.TestCase):
    """A sandbox that needs `github.sandbox_token_prefix` must not have its live `gh` reads fail silently: every
    runner and triage-fork file names `$BATON/bin/kgh` (which applies the placeholder inside the call; the agent
    paragraphs carry no eval line), and an auth failure on one of those reads is a `NEEDS` hand-back — never folded
    into an `unverified` trap."""

    def test_live_reads_go_through_kgh_not_a_bare_gh_or_eval_line(self):
        # #787: the token placeholder is applied inside bin/kgh, once per call, so the prompt carries no eval line
        # (an export in one Bash call does not reach the next) and no live read that skips the wrapper.
        for rel in GH_ENV_FILES:
            text = (KIT / rel).read_text(encoding="utf-8")
            self.assertIn(KGH, text, f"{rel} does not name {KGH} for its live gh reads")
            self.assertNotIn("kit_profile.py gh-env", text, f"{rel} still carries a bare gh-env eval line")
            self.assertNotRegex(text, r"(?m)^\s*(\$ )?(gh (api|pr|issue)\b)", f"{rel} has a bare gh command line")
            first_kgh = text.index(KGH)
            for m in re.finditer(r"`gh api repos/", text):
                self.assertGreater(m.start(), first_kgh, f"{rel}: a live gh read named before {KGH}: {m.group(0)}")

    def test_the_auth_line_is_a_named_reason_not_a_fact_handback(self):
        # a line matching kb.NEEDS_HANDBACK is routed to env-init as a missing fact; an auth failure is not one
        sys.path.insert(0, str(KIT / "context-db" / "bin"))
        import kb
        self.assertIsNone(kb.NEEDS_HANDBACK.fullmatch("NEEDS gh reauth"))
        self.assertIsNotNone(kb.NEEDS_HANDBACK.fullmatch("NEEDS github.person octo"))


    def test_review_runner_agent_runs_gh_env_before_its_live_reads(self):
        runner = RUNNER.read_text(encoding="utf-8")
        self.assertIn(KGH, runner, "agents/review-runner.md does not run its live `gh` reads through bin/kgh")
        self.assertIn("NEEDS gh reauth", runner,
                      "agents/review-runner.md does not turn a live-read auth failure into a NEEDS hand-back")

    def test_prompt_template_carries_the_same_gh_env_line(self):
        ref = RUNNER_REF.read_text(encoding="utf-8")
        template = ref[ref.index("## Prompt template"):]
        self.assertIn(KGH, template, "skills/pr-review/reference/runner.md § Prompt template does not name bin/kgh")
        self.assertIn("NEEDS gh reauth", ref,
                      "skills/pr-review/reference/runner.md does not document the github.auth NEEDS hand-back")

    def test_auto_runner_agent_runs_gh_env_before_its_live_reads(self):
        auto = AUTO_RUNNER.read_text(encoding="utf-8")
        self.assertIn(KGH, auto, "agents/auto-runner.md does not run its live `gh api` reads through bin/kgh")
        self.assertIn("NEEDS gh reauth", auto,
                      "agents/auto-runner.md does not turn a live-read auth failure into a NEEDS hand-back")


if __name__ == "__main__":
    unittest.main()
