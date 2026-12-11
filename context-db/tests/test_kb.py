"""Engine tests — stdlib unittest, no env store needed. Run: make -C .claude/context-db test."""
from __future__ import annotations
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent / "bin"))

import kb  # noqa: E402

GH_REASONS = {"completed", "not planned"}   # everything `gh issue close --reason` accepts, minus `duplicate`


class NeedsHandback(unittest.TestCase):
    """The fork hand-back line (`docs/env-facts.md` § Environment facts) is `NEEDS <system>.<kind>[ <name>]` —
    at least one dot, so it never matches a runner's other, named `NEEDS <reason>` report lines."""

    def test_a_fact_spec_matches(self):
        self.assertTrue(kb.NEEDS_HANDBACK.match("NEEDS slack.channel ops-alerts"))
        self.assertTrue(kb.NEEDS_HANDBACK.match("NEEDS tracker.transitions"))

    def test_a_named_reason_does_not_match(self):
        self.assertIsNone(kb.NEEDS_HANDBACK.match("NEEDS nothing"))
        self.assertIsNone(kb.NEEDS_HANDBACK.match("NEEDS datalake reauth"))


class BudgetKeys(unittest.TestCase):

    def test_null_stays_settable_for_every_budget_key(self):
        for key in ("tokens", "cache_read", "hard_stop", "epic_usd"):
            self.assertEqual(kb.config_value_problem(f"swarm.budget.{key}", None), "", key)
        self.assertNotEqual(kb.config_value_problem("swarm.budget.tokens", "many"), "")

    def test_migrate_adds_the_missing_budget_keys_and_keeps_set_values(self):
        cfg = {"systems": {}, "swarm": {"max_workers": 2, "budget": {"epic_usd": 9, "tokens": None, "hard_stop": True}}}
        done = kb.migrate_config(cfg)
        want = kb.blank_config()["swarm"]["budget"]
        budget = cfg["swarm"]["budget"]
        self.assertEqual((budget["epic_usd"], budget["tokens"], budget["hard_stop"]), (9, None, True))  # set values kept, null too
        self.assertEqual(budget["cache_read"], want["cache_read"])
        self.assertEqual(budget["split_turns"], want["split_turns"])
        self.assertIn("swarm.budget.cache_read added (50000000)", done)
        self.assertEqual([d for d in kb.migrate_config(cfg) if d.startswith("swarm.budget")], [])  # idempotent
        bare = {"systems": {}, "swarm": {"max_workers": 2}}
        kb.migrate_config(bare)
        self.assertEqual(bare["swarm"]["budget"], want)
        self.assertEqual(bare["swarm"]["max_workers"], 2)


class CloseReasons(unittest.TestCase):
    def test_template_ships_gh_strings_under_the_skill_keys(self):
        tmpl = json.loads((KIT / "environment-template" / "config.json").read_text(encoding="utf-8"))
        reasons = tmpl["tracker"]["close_reasons"]
        self.assertEqual(set(reasons), set(kb.CLOSE_REASON_KEYS))
        self.assertTrue(set(reasons.values()) <= GH_REASONS, reasons)

    def test_manifest_derives_the_same_key_set(self):
        manifest = json.loads((KIT / "context-db" / "discovery" / "tracker-github.json").read_text(encoding="utf-8"))
        entry = next(e for e in manifest["facts"] if e["key"] == "tracker.close_reasons")
        derived = json.loads(entry["args"]["template"])
        self.assertEqual(set(derived), set(kb.CLOSE_REASON_KEYS))
        self.assertTrue(set(derived.values()) <= GH_REASONS, derived)

    def test_migrate_rewrites_legacy_keys_and_values(self):
        cfg = {"tracker": {"kind": "github", "close_reasons": {"done": "completed", "wont-do": "not_planned"}}}
        changes = kb.migrate_close_reasons(cfg)
        self.assertEqual(cfg["tracker"]["close_reasons"],
                         {"done": "completed", "wont_do": "not planned", "cancelled": "not planned"})
        self.assertEqual(len(changes), 3)          # key rename, value fix, cancelled added
        self.assertEqual(kb.migrate_close_reasons(cfg), [])  # idempotent
        self.assertEqual(kb.close_reason_problems(cfg), [])

    def test_problems_name_bad_values_and_missing_keys(self):
        cfg = {"tracker": {"kind": "github", "close_reasons": {"done": "completed", "wont_do": "not_planned"}}}
        problems = kb.close_reason_problems(cfg)
        self.assertTrue(any("cancelled missing" in p for p in problems), problems)
        self.assertTrue(any("'not_planned'" in p for p in problems), problems)

    def test_non_github_trackers_are_left_alone(self):
        cfg = {"tracker": {"kind": "jira", "close_reasons": {}}}
        self.assertEqual(kb.migrate_close_reasons(cfg), [])
        self.assertEqual(kb.close_reason_problems(cfg), [])
        self.assertEqual(cfg["tracker"]["close_reasons"], {})

    def test_null_store_and_extra_keys_survive(self):
        cfg = {"tracker": {"kind": "github", "close_reasons": None}}
        kb.migrate_close_reasons(cfg)                   # must not raise on `null`
        self.assertEqual(kb.close_reason_problems(cfg), [])
        cfg["tracker"]["close_reasons"]["duplicate"] = "duplicate"
        self.assertEqual(kb.close_reason_problems(cfg), [])   # extra keys are not the kit's business

    def test_blank_config_migrates_clean(self):
        cfg = kb.blank_config()
        cfg["tracker"]["kind"] = "github"
        kb.migrate_config(cfg)
        self.assertEqual(kb.close_reason_problems(cfg), [])


if __name__ == "__main__":
    unittest.main()


class ReviewBotsPlan(unittest.TestCase):
    """`kb.py discover github.review_bots <owner/repo>` prints a plan that settles one repo's review bot from the repo
    itself (its recent reviewers and its review workflow's state), and a write line that keeps the other entries."""

    def test_the_plan_reads_the_repo_and_writes_one_entry(self):
        plan = kb.discover_plan("github.review_bots", "o/r", {"github": {"review_bots": {"o/other": "x[bot]"}}})
        self.assertIn("run:     gh workflow list -R o/r --all", plan)
        self.assertIn("gh api 'repos/o/r/pulls?state=closed", plan)
        self.assertIn("disabled_manually", plan)
        self.assertIn("write:   kb.py config-set github.review_bots.o/r <value>", plan)

    def test_a_dot_in_the_repo_name_writes_the_whole_map_with_the_other_entries_kept(self):
        plan = kb.discover_plan("github.review_bots", "o/r.js", {"github": {"review_bots": {"o/other": "x[bot]"}}})
        write = [ln for ln in plan.splitlines() if ln.startswith("write:")][0]
        self.assertIn("config-set github.review_bots", write)
        self.assertIn('"o/other": "x[bot]"', write)
        self.assertIn('"o/r.js": "<value>"', write)

    def test_the_repo_is_lowercased_in_the_plan_and_its_write_line(self):
        cfg = {"github": {"review_bots": {"owner/x": "a[bot]"}}}
        plan = kb.discover_plan("github.review_bots", "Owner/X", cfg)
        self.assertIn("gh workflow list -R owner/x", plan)
        self.assertIn("gh api 'repos/owner/x/pulls?state=closed", plan)
        self.assertIn("current: a[bot]", plan)
        self.assertIn("write:   kb.py config-set github.review_bots.owner/x <value>", plan)
        self.assertNotIn("Owner", plan)
        mixed = kb.discover_plan("github.review_bots", "owner/x", {"github": {"review_bots": {"Owner/X": "a[bot]"}}})
        write = [ln for ln in mixed.splitlines() if ln.startswith("write:")][0]  # a differently-cased key: one map, one key
        self.assertIn('{"owner/x": "<value>"}', write)

    def _run_plan(self, gh_script):
        """Run the plan's own command against a stub `gh`; return its stdout lines."""
        import os, shutil, subprocess, tempfile
        plan = kb.discover_plan("github.review_bots", "o/r", {})
        run = [ln for ln in plan.splitlines() if ln.startswith("run:")][0][len("run:"):].strip()
        tmp = Path(tempfile.mkdtemp(prefix="kit-plan-test."))
        self.addCleanup(shutil.rmtree, tmp, True)
        gh = tmp / "gh"
        gh.write_text("#!/bin/sh\n" + gh_script)
        gh.chmod(0o755)
        r = subprocess.run(["bash", "-c", run], env={**os.environ, "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"},
                           capture_output=True, text=True, timeout=30)
        return r.stdout.splitlines(), r.stderr

    def _verify(self):
        plan = kb.discover_plan("github.review_bots", "o/r", {})
        return [ln for ln in plan.splitlines() if ln.startswith("verify:")][0]

    def test_the_plan_text_names_the_three_outcomes(self):
        v = self._verify()
        for word in ("LOGIN", "OFF", "UNDECIDED", "name[bot]", "write nothing"):
            self.assertIn(word, v)
        self.assertIn("positive evidence", v)

    def test_outcome_login_a_bot_reviews_the_prs_and_the_workflow_is_active(self):
        out, err = self._run_plan(
            'case "$*" in\n *"workflow list"*) echo "workflow .github/workflows/review.yml active" ;;\n'
            ' *"pulls?state=closed"*) printf "1\\n2\\n" ;;\n'
            ' *"pulls/1/reviews"*) echo "review rev-bot[bot] Bot" ;;\n'
            ' *"pulls/2/reviews"*) echo "review rev-bot[bot] Bot" ;;\nesac\n')
        self.assertEqual(out, ["workflow .github/workflows/review.yml active", "#1", "review rev-bot[bot] Bot",
                               "#2", "review rev-bot[bot] Bot"], err)

    def test_outcome_off_the_review_workflow_is_disabled(self):
        out, err = self._run_plan(
            'case "$*" in\n *"workflow list"*) echo "workflow .github/workflows/review.yml disabled_manually" ;;\n'
            ' *"pulls?state=closed"*) echo 1 ;;\n *"pulls/1/reviews"*) echo "review alice User" ;;\nesac\n')
        self.assertIn("workflow .github/workflows/review.yml disabled_manually", out, err)
        self.assertNotIn("review alice Bot", out)

    def test_outcome_off_no_review_workflow_and_reviews_by_people_only(self):
        out, err = self._run_plan(
            'case "$*" in\n *"workflow list"*) echo "workflow .github/workflows/ci.yml active" ;;\n'
            ' *"pulls?state=closed"*) echo 1 ;;\n *"pulls/1/reviews"*) echo "review alice User" ;;\nesac\n')
        self.assertEqual(out, ["workflow .github/workflows/ci.yml active", "#1", "review alice User"], err)
        self.assertFalse([ln for ln in out if ln.endswith(" Bot")])

    def test_outcome_undecided_when_nothing_is_readable(self):
        out, err = self._run_plan('echo denied >&2; exit 1\n')
        self.assertIn("workflows unreadable", out, err)
        self.assertFalse([ln for ln in out if ln.startswith("review ")])

    def test_outcome_undecided_when_the_reviews_are_unreadable_or_absent(self):
        out, _ = self._run_plan(
            'case "$*" in\n *"workflow list"*) echo "workflow x.yml active" ;;\n'
            ' *"pulls?state=closed"*) echo 7 ;;\n *"pulls/7/reviews"*) exit 1 ;;\nesac\n')
        self.assertIn("reviews unreadable #7", out)
        out, _ = self._run_plan(
            'case "$*" in\n *"workflow list"*) echo "workflow x.yml active" ;;\n'
            ' *"pulls?state=closed"*) echo 7 ;;\n *"pulls/7/reviews"*) ;;\nesac\n')
        self.assertEqual(out, ["workflow x.yml active", "#7"])

    def test_the_current_entry_is_shown(self):
        plan = kb.discover_plan("github.review_bots", "o/r", {"github": {"review_bots": {"o/r": "x[bot]"}}})
        self.assertIn("current: x[bot]", plan)

    def test_the_manifests_still_validate(self):
        self.assertEqual(kb.validate_manifests(), [])


class EmptyManifest(unittest.TestCase):
    def test_empty_facts_need_a_note(self):
        # a capability flag may ship a manifest with no store facts yet — only with a note saying so
        import json, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "x.json").write_text(json.dumps({"system": "dbt", "requires": "dbt", "facts": []}), encoding="utf-8")
            (d / "y.json").write_text(json.dumps({"system": "dbt", "requires": "dbt", "facts": [], "note": "no store facts yet"}), encoding="utf-8")
            saved = kb.MANIFEST_DIR
            kb.MANIFEST_DIR = d
            try:
                errs = kb.validate_manifests()
            finally:
                kb.MANIFEST_DIR = saved
            self.assertTrue(any("x.json" in e and "empty only with a 'note'" in e for e in errs), errs)
            self.assertFalse(any("y.json" in e for e in errs), errs)



class ManifestsReadOnce(unittest.TestCase):
    """`discover --all` calls `load_manifests()` once per row (and `validate_manifests`/`discover_plan` call it too);
    every call re-opened and re-parsed every discovery JSON. Each file must be read once until it changes."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.kit, self.env = base / "kit", base / "env"
        (self.env / "_discovery").mkdir(parents=True)
        self.kit.mkdir()
        for stem in ("a", "b"):
            (self.kit / f"{stem}.json").write_text(json.dumps({"system": "dbt", "requires": "dbt", "facts": [], "note": stem}), encoding="utf-8")
        (self.env / "_discovery" / "b.json").write_text(json.dumps({"system": "dbt", "requires": "dbt", "facts": [], "note": "overlay"}), encoding="utf-8")
        self._saved = (kb.MANIFEST_DIR, kb.ENV)
        kb.MANIFEST_DIR, kb.ENV = self.kit, self.env

    def tearDown(self):
        kb.MANIFEST_DIR, kb.ENV = self._saved
        self.tmp.cleanup()

    def opens(self, fn):
        import unittest.mock
        real = Path.read_text
        seen = []

        def counting(path, *a, **kw):
            if str(path).endswith(".json"):
                seen.append(str(path))
            return real(path, *a, **kw)
        with unittest.mock.patch.object(Path, "read_text", counting):
            fn()
        return seen

    def test_repeated_loads_read_each_manifest_once(self):
        def many():
            for _ in range(7):  # the 7 call sites of one `discover --all`
                kb.load_manifests()
        seen = self.opens(many)
        self.assertEqual(len(seen), 3, seen)  # kit a + kit b + the store's b overlay, once each
        self.assertEqual(len(set(seen)), 3, seen)

    def test_overlay_still_wins_and_callers_get_their_own_copy(self):
        got = kb.load_manifests()
        self.assertEqual(got["b"]["note"], "overlay")
        self.assertEqual(got["a"]["note"], "a")
        got["a"]["note"] = "mutated"
        self.assertEqual(kb.load_manifests()["a"]["note"], "a")

    def test_an_edited_manifest_is_read_again(self):
        import os
        kb.load_manifests()
        p = self.kit / "a.json"
        p.write_text(json.dumps({"system": "dbt", "requires": "dbt", "facts": [], "note": "changed!"}), encoding="utf-8")
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self.assertEqual(kb.load_manifests()["a"]["note"], "changed!")
        (self.env / "_discovery" / "c.json").write_text("{not json", encoding="utf-8")
        self.assertIn("_error", kb.load_manifests()["c"])
