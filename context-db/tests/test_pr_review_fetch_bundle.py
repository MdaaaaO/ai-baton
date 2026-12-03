"""#849: fetch-context.sh builds head/, base/ and diffs/ from nothing on every fetch (a second fetch on a new head keeps no
file of the first), a failed blob leaves no file and one skipped.tsv row per path. #852: bundle_max_kb sizes every touched
file (modified and added too), a rename keeps its previous_filename. #850: base blobs come from the merge base of base and
head (manifest.json merge_base), or from base.sha when the compare call fails. Stub `gh` on PATH, no network.
Run: make -C context-db test T=test_pr_review_fetch_bundle."""
from __future__ import annotations
import json
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pr_review_scripts as base_tests  # noqa: E402  (the module, so its own cases are not collected here)

MERGE_BASE = "d" * 40
NEW_HEAD = "c" * 40


def row(name, status="modified", changes=2, previous=None):
    r = {"filename": name, "status": status, "changes": changes, "additions": 1, "deletions": 1}
    if previous:
        r["previous_filename"] = previous
    return r


def moved_head(sha=NEW_HEAD):
    pr = json.loads(base_tests.PR_JSON)
    pr["head"]["sha"] = sha
    return json.dumps(pr)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class FreshBundle(unittest.TestCase):
    def setUp(self):
        self.h = base_tests.FetchContextStub("run_fetch")   # the fixture of test_pr_review_scripts, none of its cases
        self.h.setUp()
        self.addCleanup(shutil.rmtree, self.h.tmp, True)
        self.run_fetch = self.h.run_fetch
        gh = self.h.tmp / "bin" / "gh"
        text = gh.read_text()
        # content names its ref; STUB_FAIL fails any blob whose path holds it; compare answers STUB_COMPARE_JSON, else fails
        text = text.replace("printf 'content-of-%s' \"$f\"", "printf 'content-of-%s@%s' \"$f\" \"${path##*ref=}\"", 1)
        text = text.replace("    case \"$f\" in\n      *gone*)",
                            "    [ -n \"${STUB_FAIL:-}\" ] && case \"$f\" in *\"$STUB_FAIL\"*) echo 'error: simulated 429 rate limit' >&2; exit 1 ;; esac\n"
                            "    case \"$f\" in\n      *gone*)", 1)
        text = text.replace("  */pulls/*)\n",
                            "  */compare/*) [ -n \"${STUB_COMPARE_JSON:-}\" ] || { echo 'error: simulated compare failure' >&2; exit 1; }\n"
                            "    printf '%s\\n' \"$STUB_COMPARE_JSON\"; exit 0 ;;\n  */pulls/*)\n", 1)
        gh.write_text(text)

    def tree(self, d):
        return sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file())

    def test_a_second_fetch_on_a_new_head_keeps_no_file_of_the_first(self):
        r, out = self.run_fetch([row("a.py"), row("b.py")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.tree(out / "head"), ["a.py", "b.py"])
        r, out = self.run_fetch([row("a.py")], extra_env={"STUB_PR_JSON": moved_head()})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for d, want in (("head", ["a.py"]), ("base", ["a.py"]), ("diffs", [])):
            self.assertEqual(self.tree(out / d), want, d)
        bundle = json.loads((out / "bundle.json").read_text())["bundle"]
        self.assertEqual(bundle["head_files"], len(self.tree(out / "head")))
        self.assertEqual(bundle["base_files"], len(self.tree(out / "base")))

    def test_a_failed_blob_leaves_no_file_of_an_older_head_and_one_row(self):
        r, out = self.run_fetch([row("a.py"), row("b.py")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r, out = self.run_fetch([row("a.py")], extra_env={"STUB_PR_JSON": moved_head(), "STUB_FAIL": "a.py"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse((out / "head" / "a.py").exists())
        self.assertFalse((out / "base" / "a.py").exists())
        rows = [ln.split("\t") for ln in (out / "skipped.tsv").read_text().splitlines()]
        self.assertEqual([x[0] for x in rows], ["a.py"], rows)   # both sides failed, one row
        self.assertEqual(json.loads((out / "bundle.json").read_text())["bundle"]["skipped"], 1)
        self.assertIn("blob", (out / "errors.txt").read_text())

    def test_a_renamed_file_failing_on_both_sides_is_one_row(self):
        r, out = self.run_fetch([row("new.py", "renamed", previous="old.py")], extra_env={"STUB_FAIL": ".py"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = [ln.split("\t")[0] for ln in (out / "skipped.tsv").read_text().splitlines()]
        self.assertEqual(rows, ["new.py"])

    # --- #852: bundle_max_kb counts every touched file ---

    def test_a_big_modified_and_a_big_added_file_are_skipped_with_a_size_row(self):
        files = [row("mod.py", "modified", changes=9000), row("add.py", "added", changes=9000), row("small.py")]
        r, out = self.run_fetch(files)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = {ln.split("\t")[0]: ln.split("\t")[1] for ln in (out / "skipped.tsv").read_text().splitlines()}
        self.assertEqual(sorted(rows), ["add.py", "mod.py"])
        for reason in rows.values():
            self.assertTrue(reason.startswith("size: ~"), reason)
        self.assertEqual(self.tree(out / "head"), ["small.py"])
        self.assertFalse((out / "base" / "mod.py").exists())

    def test_a_renamed_file_reads_its_base_blob_from_the_previous_path_and_a_small_one_is_bundled(self):
        files = [row("new.py", "renamed", previous="old.py"), row("small.py")]
        r, out = self.run_fetch(files)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.tree(out / "head"), ["new.py", "small.py"])
        self.assertEqual(self.tree(out / "base"), ["old.py", "small.py"])
        bundle = json.loads((out / "bundle.json").read_text())
        entry = [f for f in bundle["files"] if f["filename"] == "new.py"][0]
        self.assertEqual((entry["previous_filename"], entry["base"]), ("old.py", "base/old.py"))

    # --- #850: base blobs come from the merge base ---

    def test_base_blobs_come_from_the_merge_base(self):
        cmp = json.dumps({"merge_base_commit": {"sha": MERGE_BASE}})
        r, out = self.run_fetch([row("a.py")], extra_env={"STUB_COMPARE_JSON": cmp})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((out / "base" / "a.py").read_text(), f"content-of-a.py@{MERGE_BASE}")
        self.assertEqual((out / "head" / "a.py").read_text(), f"content-of-a.py@{base_tests.HEAD}")
        manifest = json.loads((out / "manifest.json").read_text())
        self.assertEqual(manifest["merge_base"], MERGE_BASE)
        self.assertEqual(manifest["base"], base_tests.BASE)   # base.sha stays what the PR said

    def test_a_failing_compare_falls_back_to_base_sha_and_is_named(self):
        r, out = self.run_fetch([row("a.py")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((out / "base" / "a.py").read_text(), f"content-of-a.py@{base_tests.BASE}")
        self.assertIsNone(json.loads((out / "manifest.json").read_text())["merge_base"])
        self.assertIn("compare", (out / "errors.txt").read_text())

    def test_a_merge_base_that_is_not_a_sha_is_not_used(self):
        cmp = json.dumps({"merge_base_commit": {"sha": "not-a-sha"}})
        r, out = self.run_fetch([row("a.py")], extra_env={"STUB_COMPARE_JSON": cmp})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((out / "base" / "a.py").read_text(), f"content-of-a.py@{base_tests.BASE}")
        self.assertIsNone(json.loads((out / "manifest.json").read_text())["merge_base"])


if __name__ == "__main__":
    unittest.main()
