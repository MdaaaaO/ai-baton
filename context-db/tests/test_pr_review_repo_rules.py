"""#853: fetch-context.sh stores the repo's root CLAUDE.md and AGENTS.md at the BASELINE ref (never the PR head: the rules a PR
is judged by are not ones it wrote) in repo-rules/, for each the PR did not touch by filename or previous_filename (a touched one
is judged by base/<path>, fetched once). A 404 is one `absent` row in skipped.tsv; other failures keep their own rows and leave
no file; no repo-rules row is counted as a touched file's skip. Stub `gh` on PATH, no network.
Run: make -C context-db test T=test_pr_review_repo_rules."""
from __future__ import annotations
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pr_review_scripts as base_tests  # noqa: E402  (the module, so its own cases are not collected here)

FILE = {"filename": "a.txt", "status": "added", "changes": 1, "additions": 1, "deletions": 0}


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class RepoRules(unittest.TestCase):
    def setUp(self):
        self.h = base_tests.FetchContextStub("run_fetch")
        self.h.setUp()
        self.addCleanup(shutil.rmtree, self.h.tmp, True)
        gh = self.h.tmp / "bin" / "gh"
        text = gh.read_text()
        # STUB_404 names a path (substring of the contents path) that answers like GitHub does for a missing file
        needle = "    case \"$f\" in\n      *gone*)"
        self.assertIn(needle, text)
        text = text.replace(needle, "    [ -n \"${STUB_404:-}\" ] && case \"$f\" in *\"$STUB_404\"*) echo 'gh: Not Found (HTTP 404)' >&2; exit 1 ;; esac\n" + needle, 1)
        needle403 = "    [ -n \"${STUB_404:-}\" ]"
        text = text.replace(needle403, "    [ -n \"${STUB_403:-}\" ] && case \"$f\" in *\"$STUB_403\"*) echo 'gh: API rate limit exceeded (HTTP 403)' >&2; exit 1 ;; esac\n" + needle403, 1)
        self.assertIn("STUB_403", text)
        gh.write_text(text)

    def fetch(self, files, extra=None):
        r, out = self.h.run_fetch(files, extra_env=extra)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.last_stdout = r.stdout
        return out

    def rules_calls(self, name):
        return [ln for ln in self.h.log.read_text().splitlines() if f"contents/{name}?" in ln]

    def test_an_untouched_pair_is_in_repo_rules_and_a_missing_one_is_an_absent_row(self):
        out = self.fetch([FILE])
        # the baseline ref, never the head (also what a file beyond the listed ones of a capped PR reads as); a modified one is judged by base/
        calls = self.rules_calls("CLAUDE.md") + self.rules_calls("AGENTS.md")
        self.assertEqual(len(calls), 2)
        for ln in calls:
            self.assertIn("ref=" + base_tests.BASE, ln)
            self.assertNotIn(base_tests.HEAD, ln)
        self.assertTrue((out / "repo-rules" / "CLAUDE.md").read_text().startswith("content-of-CLAUDE.md"))
        self.assertTrue((out / "repo-rules" / "AGENTS.md").is_file())
        self.assertNotIn("repo-rules", (out / "skipped.tsv").read_text())
        shutil.rmtree(out); self.h.log.write_text("")
        out = self.fetch([FILE], {"STUB_404": "AGENTS.md"})
        self.assertTrue((out / "repo-rules" / "CLAUDE.md").is_file())
        self.assertFalse((out / "repo-rules" / "AGENTS.md").exists())
        rows = [ln.split("\t") for ln in (out / "skipped.tsv").read_text().splitlines() if ln.startswith("repo-rules/")]
        self.assertEqual([(r[0], r[1].split(":")[0]) for r in rows], [("repo-rules/AGENTS.md", "absent")])
        self.assertEqual(len(self.rules_calls("AGENTS.md")), 1, "a 404 must not be retried")

    def test_a_touched_rule_file_is_not_fetched_a_second_time(self):
        touched = {"filename": "CLAUDE.md", "status": "modified", "changes": 2, "additions": 1, "deletions": 1}
        out = self.fetch([touched])
        self.assertTrue((out / "head" / "CLAUDE.md").is_file(), "the PR's own edit: a change to review, not the rules")
        self.assertTrue((out / "base" / "CLAUDE.md").is_file(), "the rules the runner applies")
        self.assertFalse((out / "repo-rules" / "CLAUDE.md").exists())
        self.assertEqual(len(self.rules_calls("CLAUDE.md")), 2, "the head blob and the base blob only: no repo-rules fetch")
        self.assertTrue((out / "repo-rules" / "AGENTS.md").is_file())

    def test_a_rename_away_and_a_delete_keep_their_baseline_rules_and_no_absent_row(self):
        moved = {"filename": "docs/agents-old.md", "previous_filename": "AGENTS.md", "status": "renamed", "changes": 0, "additions": 0, "deletions": 0}
        gone = {"filename": "CLAUDE.md", "status": "removed", "changes": 3, "additions": 0, "deletions": 3}
        out = self.fetch([moved, gone])
        self.assertTrue((out / "base" / "AGENTS.md").read_text().startswith("content-of-AGENTS.md"), "the baseline copy is the rules")
        self.assertTrue((out / "base" / "CLAUDE.md").is_file())
        self.assertFalse((out / "head" / "CLAUDE.md").exists())
        for name in ("AGENTS.md", "CLAUDE.md"):
            self.assertFalse((out / "repo-rules" / name).exists(), "a touched rule file is judged by base/, never fetched twice")
            self.assertEqual(len(self.rules_calls(name)), 1, "only the base blob")
        self.assertNotIn("absent", (out / "skipped.tsv").read_text())

    def test_a_403_is_fetch_failed_never_absent_and_rule_rows_are_no_touched_files_skips(self):
        out = self.fetch([FILE], {"STUB_403": "CLAUDE.md", "STUB_404": "AGENTS.md"})
        self.assertFalse((out / "repo-rules" / "CLAUDE.md").exists())
        rules = [ln for ln in (out / "skipped.tsv").read_text().splitlines() if ln.startswith("repo-rules/")]
        self.assertEqual(sorted(r.split("\t")[0] + " " + r.split("\t")[1].split(":")[0] for r in rules),
                         ["repo-rules/AGENTS.md absent", "repo-rules/CLAUDE.md fetch-failed"])
        self.assertEqual(len(self.rules_calls("CLAUDE.md")), 3)
        rows = [ln for ln in (out / "skipped.tsv").read_text().splitlines() if not ln.startswith("repo-rules/")]
        self.assertEqual(base_tests.json.loads((out / "bundle.json").read_text())["bundle"]["skipped"], len(rows))
        self.assertIn(f" {len(rows)} skipped", self.last_stdout)
        self.assertNotIn("absent", self.last_stdout)
        self.assertNotIn("fetch-failed", self.last_stdout)

    def test_a_failed_or_oversized_rule_file_leaves_no_file_and_its_own_row(self):
        self.h.state_dir.joinpath("config.json").write_text('{"bundle_max_files": 60, "bundle_max_kb": 200, "bundle_blob_max_kb": 1}')
        gh = self.h.tmp / "bin" / "gh"
        text = gh.read_text().replace("      *gone*)", "      *CLAUDE.md*) head -c 3000 /dev/zero | tr '\\0' x ;;\n      *gone*)", 1)
        gh.write_text(text)
        out = self.fetch([FILE])
        self.assertFalse((out / "repo-rules" / "CLAUDE.md").exists())
        self.assertTrue((out / "repo-rules" / "AGENTS.md").is_file())
        rows = [ln for ln in (out / "skipped.tsv").read_text().splitlines() if ln.startswith("repo-rules/")]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].startswith("repo-rules/CLAUDE.md\tsize:"), rows)

    def test_a_new_head_keeps_no_rule_file_of_the_old_one(self):
        out = self.fetch([FILE])
        (out / "repo-rules" / "OLD.md").write_text("stale")
        moved = base_tests.json.loads(base_tests.PR_JSON)
        moved["head"]["sha"] = "c" * 40
        out = self.fetch([FILE], {"STUB_PR_JSON": base_tests.json.dumps(moved)})
        self.assertFalse((out / "repo-rules" / "OLD.md").exists())


if __name__ == "__main__":
    unittest.main()
