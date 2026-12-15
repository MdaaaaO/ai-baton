"""#849: fetch-context.sh builds head/, base/ and diffs/ from nothing on every fetch (a second fetch on a new head keeps no
file of the first), a failed blob leaves no file and one skipped.tsv row per path. #852: bundle_max_kb sizes every touched
file (modified and added too), a rename keeps its previous_filename. #850: base blobs come from the merge base of base and
head (manifest.json merge_base), or from base.sha when the compare call fails. Stub `gh` on PATH, no network.
Run: make -C context-db test T=test_pr_review_fetch_bundle."""
from __future__ import annotations
import json
import os
import shutil
import signal
import subprocess
import sys
import time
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
        orig = text
        text = text.replace("printf 'content-of-%s' \"$f\"", "printf 'content-of-%s@%s' \"$f\" \"${path##*ref=}\"", 1)
        text = text.replace("    case \"$f\" in\n      *gone*)",
                            "    [ -n \"${STUB_FAIL:-}\" ] && case \"$f\" in *\"$STUB_FAIL\"*) echo 'error: simulated 429 rate limit' >&2; exit 1 ;; esac\n"
                            "    case \"$f\" in\n      *gone*)", 1)
        text = text.replace("  */pulls/*)\n",
                            "  */compare/*) [ -n \"${STUB_COMPARE_JSON:-}\" ] || { echo 'error: simulated compare failure' >&2; exit 1; }\n"
                            "    printf '%s\\n' \"$STUB_COMPARE_JSON\"; exit 0 ;;\n  */pulls/*)\n", 1)
        text = text.replace("    case \"$f\" in\n      *gone*)", "    [ -n \"${STUB_SLEEP:-}\" ] && sleep \"$STUB_SLEEP\"\n    case \"$f\" in\n      *gone*)", 1)
        self.assertIn("STUB_SLEEP", text)
        self.assertIn("STUB_FAIL", text)
        self.assertIn("STUB_COMPARE_JSON", text)
        self.assertIn("${path##*ref=}", text)   # each patch applied: the fixture's text did not drift
        self.assertNotEqual(text, orig)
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
        self.assertEqual((out / "head" / "a.py").read_text(), f"content-of-a.py@{NEW_HEAD}")
        bundle = json.loads((out / "bundle.json").read_text())["bundle"]
        self.assertEqual(bundle["head_files"], len(self.tree(out / "head")))
        self.assertEqual(bundle["base_files"], len(self.tree(out / "base")))

    def test_a_head_move_removes_trivial_auto_and_replies_files(self):
        # #909: trivial.json and auto.json belong to a head; a re-fetch on a new head leaves neither, a re-fetch on the same head keeps both
        r, out = self.run_fetch([row("a.py")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for name in ("trivial.json", "auto.json", "replies.json"):
            (out / name).write_text("{}")
        r, out = self.run_fetch([row("a.py")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(all((out / n).exists() for n in ("trivial.json", "auto.json", "replies.json")))
        r, out = self.run_fetch([row("a.py")], extra_env={"STUB_PR_JSON": moved_head()})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse((out / "trivial.json").exists())
        self.assertFalse((out / "auto.json").exists())
        self.assertFalse((out / "replies.json").exists())   # a reply decision of the old head is never posted on the new one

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
        files = [row("mod.py", "modified", changes=9000), row("add.py", "added", changes=9000), dict(row("small.py"), patch="@@ -1 +1 @@\n-a\n+b")]
        r, out = self.run_fetch(files)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = {ln.split("\t")[0]: ln.split("\t")[1] for ln in (out / "skipped.tsv").read_text().splitlines()}
        self.assertEqual(sorted(rows), ["add.py", "mod.py"])   # mod.py and add.py also have no patch: the size row stays the one row (#843)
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

    # --- the bundle is complete only when bundle.json exists ---

    def test_a_same_head_refetch_keeps_the_session_files(self):
        r, out = self.run_fetch([row("a.py")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for name in ("triage.json", "sheet.json", "request.json", "scope.md"):
            (out / name).write_text("kept")
        r, out = self.run_fetch([row("a.py")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([(out / n).read_text() for n in ("triage.json", "sheet.json", "request.json", "scope.md")], ["kept"] * 4)
        self.assertTrue((out / "bundle.json").exists())

    def test_a_rebuild_stopped_before_the_end_leaves_no_bundle_json(self):
        r, out = self.run_fetch([row("a.py")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((out / "bundle.json").exists())
        for c in self.h.counters.glob("*"):
            c.unlink()   # the blob fetch of the first run must not count as the second run's
        (self.h.tmp / "bin" / "sleep").unlink()   # this test needs the stub gh's real 30 s sleep, to stop it mid-build
        env = self.fetch_env([row("a.py")], {"STUB_PR_JSON": moved_head(), "STUB_SLEEP": "30"})
        proc = subprocess.Popen(["bash", str(base_tests.FETCH), base_tests.REPO, base_tests.PR, "--out", str(out)], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            deadline = time.time() + 30
            while time.time() < deadline and not list(self.h.counters.glob("a_py*")):
                time.sleep(0.1)
            time.sleep(0.5)
            os.killpg(proc.pid, signal.SIGTERM)
            proc.communicate(timeout=30)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((out / "bundle.json").exists())
        self.assertIn("bundle incomplete", (out / "errors.txt").read_text())

    def fetch_env(self, files, extra):
        env = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")}
        env.update(PATH=f"{self.h.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.h.tmp / "ws" / ".context"),
                   STUB_LOG=str(self.h.log), STUB_PR_JSON=base_tests.PR_JSON, STUB_FILES_JSON=json.dumps(files),
                   STUB_GRAPHQL_JSON=base_tests.EMPTY_THREADS_GRAPHQL, STUB_COUNTERS_DIR=str(self.h.counters),
                   PR_REVIEW_FETCH_RETRY_DELAY="0", WORKSPACE_GITHUB_LOGIN="tester")
        env.update(extra)
        return env

    def test_a_bad_bundle_max_kb_or_files_is_refused_and_deletes_nothing(self):
        r, out = self.run_fetch([row("a.py")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for key, bad in (("bundle_max_kb", 1.5), ("bundle_max_kb", "200KB"), ("bundle_max_kb", 0), ("bundle_max_files", -1),
                         ("bundle_max_files", "60")):
            with self.subTest(key=key, value=bad):
                cfg = {"bundle_max_files": 60, "bundle_max_kb": 200, key: bad}
                self.h.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
                r, out = self.run_fetch([row("a.py")], extra_env={"STUB_PR_JSON": moved_head()})
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(key, r.stderr)
                self.assertTrue((out / "bundle.json").exists())   # refused before anything was deleted

    def test_an_unsafe_out_dir_is_refused_before_any_delete(self):
        for bad in ("/", "..", "x/../y"):
            with self.subTest(out=bad):
                r = subprocess.run(["bash", str(base_tests.FETCH), base_tests.REPO, base_tests.PR, "--out", bad],
                                   env=self.fetch_env([row("a.py")], {}), capture_output=True, text=True, timeout=60, cwd=str(self.h.tmp))
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("not a usable snapshot directory", r.stderr)

    def fetch_at(self, out, extra=None):
        return subprocess.run(["bash", str(base_tests.FETCH), base_tests.REPO, base_tests.PR, "--out", str(out)],
                              env=self.fetch_env([row("a.py")], extra or {}), capture_output=True, text=True, timeout=60,
                              cwd=str(self.h.tmp))

    def test_a_non_empty_dir_without_a_manifest_is_refused_and_keeps_its_files(self):
        d = self.h.tmp / "notabundle"
        (d / "base").mkdir(parents=True)
        (d / "base" / "mine.txt").write_text("keep")
        r = self.fetch_at(d)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("not a bundle", r.stderr)
        self.assertEqual((d / "base" / "mine.txt").read_text(), "keep")
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["base"])   # nothing written either

    def test_a_bundle_of_another_pr_is_refused_and_untouched(self):
        d = self.h.tmp / "other"
        (d / "head").mkdir(parents=True)
        (d / "head" / "x.py").write_text("keep")
        (d / "manifest.json").write_text(json.dumps({"repo": base_tests.REPO, "pr": int(base_tests.PR) + 1, "head": "0" * 40}))
        r = self.fetch_at(d)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual((d / "head" / "x.py").read_text(), "keep")
        self.assertEqual(json.loads((d / "manifest.json").read_text())["pr"], int(base_tests.PR) + 1)

    def test_a_symlinked_head_is_refused_and_its_target_untouched(self):
        r, out = self.run_fetch([row("a.py")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        target = self.h.tmp / "elsewhere"
        target.mkdir()
        (target / "precious.txt").write_text("keep")
        shutil.rmtree(out / "head")
        (out / "head").symlink_to(target)
        r = self.fetch_at(out, {"STUB_PR_JSON": moved_head()})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("symlink", r.stderr)
        self.assertEqual((target / "precious.txt").read_text(), "keep")
        self.assertEqual(self.tree(target), ["precious.txt"])

    def test_a_first_fetch_that_dies_is_retried_into_the_same_dir(self):
        d = self.h.tmp / "retry"
        dead = self.h.tmp / "deadbin"
        dead.mkdir()
        (dead / "gh").write_text("#!/bin/sh\necho 'simulated network blip' >&2\nexit 1\n")
        (dead / "gh").chmod(0o755)
        env = self.fetch_env([row("a.py")], {})
        env["PATH"] = f"{dead}{os.pathsep}{env['PATH']}"
        r = subprocess.run(["bash", str(base_tests.FETCH), base_tests.REPO, base_tests.PR, "--out", str(d)],
                           env=env, capture_output=True, text=True, timeout=60, cwd=str(self.h.tmp))
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(any(d.iterdir()))
        self.assertFalse((d / "manifest.json").exists())
        r = self.fetch_at(d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((d / "bundle.json").exists())

    def test_a_marker_for_another_pr_is_refused(self):
        d = self.h.tmp / "othermark"
        (d / "base").mkdir(parents=True)
        (d / "base" / "mine.txt").write_text("keep")
        (d / ".bundle-owner").write_text(json.dumps({"repo": base_tests.REPO, "pr": int(base_tests.PR) + 1}) + "\n")
        r = self.fetch_at(d)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual((d / "base" / "mine.txt").read_text(), "keep")

    def old_leftover(self, d, number=None):
        """A dir as the pre-marker script leaves it after a failed fetch: errors.txt, and pr.json (empty, or the PR's own)."""
        d.mkdir(parents=True, exist_ok=True)
        (d / "errors.txt").write_text("FAIL gh api repos/x/pulls/9 (rc=1)\nFATAL: cannot fetch repos/x/pulls/9 (see errors.txt)\n")
        if number is None:
            (d / "pr.json").write_text("")
        else:
            (d / "pr.json").write_text(json.dumps({"number": number, "base": {"repo": {"full_name": base_tests.REPO}}}))

    def test_a_dir_a_failed_old_fetch_left_is_taken_over_through_out(self):
        for name, number in (("empty", None), ("named", int(base_tests.PR))):
            with self.subTest(pr_json=name):
                d = self.h.tmp / f"old-{name}"
                self.old_leftover(d, number)
                r = self.fetch_at(d)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertTrue((d / "bundle.json").exists())
                self.assertTrue((d / ".bundle-owner").exists())

    def test_a_dir_a_failed_old_fetch_left_is_taken_over_on_the_default_path(self):
        scratch = self.h.tmp / "scr"
        env = self.fetch_env([row("a.py")], {"KIT_SCRATCH": str(scratch)})
        base = subprocess.run(["python3", str(base_tests.KIT / "context-db" / "bin" / "kit_profile.py"), "scratch", "pr-review"],
                              env=env, capture_output=True, text=True, timeout=60).stdout.strip()
        d = Path(base) / base_tests.REPO.replace("/", "_") / base_tests.PR
        self.old_leftover(d)
        (d / "stray.txt").write_text("left by the old run")
        r = subprocess.run(["bash", str(base_tests.FETCH), base_tests.REPO, base_tests.PR], env=env, capture_output=True,
                           text=True, timeout=60, cwd=str(self.h.tmp))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((d / "bundle.json").exists())
        self.assertTrue((d / ".bundle-owner").exists())

    def default_dir(self, scratch):
        env = self.fetch_env([row("a.py")], {"KIT_SCRATCH": str(scratch)})
        base = subprocess.run(["python3", str(base_tests.KIT / "context-db" / "bin" / "kit_profile.py"), "scratch", "pr-review"],
                              env=env, capture_output=True, text=True, timeout=60).stdout.strip()
        return env, Path(base)

    def run_default(self, env):
        return subprocess.run(["bash", str(base_tests.FETCH), base_tests.REPO, base_tests.PR], env=env, capture_output=True,
                              text=True, timeout=60, cwd=str(self.h.tmp))

    def foreign(self):
        f = self.h.tmp / "foreign"
        (f / base_tests.PR / "head").mkdir(parents=True)
        (f / base_tests.PR / "head" / "p").write_text("keep")
        return f

    def test_a_symlinked_repo_slug_dir_on_the_default_path_is_refused(self):
        env, base = self.default_dir(self.h.tmp / "scr1")
        f = self.foreign()
        (base / base_tests.REPO.replace("/", "_")).symlink_to(f)
        self.h.log.write_text("")
        r = self.run_default(env)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((f / base_tests.PR / "head" / "p").read_text(), "keep")
        self.assertEqual(self.h.log.read_text(), "")   # no gh call

    def test_a_symlinked_pr_review_component_on_the_default_path_is_refused(self):
        scratch = self.h.tmp / "scr2"
        env, base = self.default_dir(scratch)
        base.rmdir()
        slug = self.foreign()
        (slug.parent / "fs").mkdir()
        (slug.parent / "fs" / base_tests.REPO.replace("/", "_")).symlink_to(slug)
        base.symlink_to(slug.parent / "fs")
        self.h.log.write_text("")
        r = self.run_default(env)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((slug / base_tests.PR / "head" / "p").read_text(), "keep")
        self.assertEqual(self.h.log.read_text(), "")

    def test_a_scratch_root_reached_through_a_symlink_still_works(self):
        real = self.h.tmp / "realroot"
        real.mkdir()
        link = self.h.tmp / "linkroot"
        link.symlink_to(real)
        env, base = self.default_dir(link)
        d = base / base_tests.REPO.replace("/", "_") / base_tests.PR
        self.old_leftover(d)
        r = self.run_default(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((d / "bundle.json").exists())

    def test_a_pr_json_of_another_pr_is_refused_and_untouched(self):
        d = self.h.tmp / "old-other"
        self.old_leftover(d, int(base_tests.PR) + 1)
        (d / "base").mkdir()
        (d / "base" / "mine.txt").write_text("keep")
        r = self.fetch_at(d)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual((d / "base" / "mine.txt").read_text(), "keep")
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["base", "errors.txt", "pr.json"])

    # --- a blob failing on one side drops the other too; the summary names the baseline ---

    def test_one_failing_side_of_a_rename_drops_both_sides(self):
        r, out = self.run_fetch([row("new.py", "renamed", previous="old.py")], extra_env={"STUB_FAIL": "old.py"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.tree(out / "head"), [])
        self.assertEqual(self.tree(out / "base"), [])
        self.assertEqual([ln.split("\t")[0] for ln in (out / "skipped.tsv").read_text().splitlines()], ["new.py"])

    def test_the_summary_and_manifest_name_the_merge_base_and_its_source(self):
        cmp = json.dumps({"merge_base_commit": {"sha": MERGE_BASE}})
        r, out = self.run_fetch([row("a.py")], extra_env={"STUB_COMPARE_JSON": cmp})
        self.assertIn(f"merge base {MERGE_BASE[:9]}", r.stdout)
        self.assertEqual(json.loads((out / "manifest.json").read_text())["merge_base_source"], "compare")
        r, out = self.run_fetch([row("a.py")])
        self.assertIn("merge base unknown, base.sha used", r.stdout)
        self.assertEqual(json.loads((out / "manifest.json").read_text())["merge_base_source"], "fallback")


if __name__ == "__main__":
    unittest.main()
