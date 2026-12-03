"""#781: fetch-context.sh caps a stored blob by bytes (`bundle_blob_max_kb`), skips `bundle_skip_globs`, and writes a
files.json without `patch` fields; `kit_profile.py scratch --sweep-orphan-pr-review` removes the pr-review/ bundles of
sessions whose owner process is gone. Stub `gh` on PATH, no network. Run: make -C context-db test T=test_pr_review_bundle_sweep."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pr_review_scripts as base_tests  # noqa: E402  (the module, so its own cases are not collected here)

KIT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(KIT / "context-db" / "bin"))
import kit_profile  # noqa: E402


def file_row(name, status="modified", patch="@@ -1 +1 @@\n-a\n+b", changes=2):
    return {"filename": name, "status": status, "changes": changes, "additions": 1, "deletions": 1, "patch": patch}


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class BundleBlobCap(unittest.TestCase):
    def setUp(self):
        self.h = base_tests.FetchContextStub("run_fetch")   # the fixture of test_pr_review_scripts, none of its cases
        self.h.setUp()
        self.addCleanup(shutil.rmtree, self.h.tmp, True)
        self.tmp, self.state_dir, self.run_fetch = self.h.tmp, self.h.state_dir, self.h.run_fetch

    def big_gh(self, big_path):
        """The stub gh, with `big_path` answering a 1 MB body."""
        gh = self.tmp / "bin" / "gh"
        gh.write_text(gh.read_text().replace(
            "      *gone*)", f"      *{big_path}*) head -c 1048576 /dev/zero | tr '\\0' 'x'; exit 0 ;;\n      *gone*)", 1))

    def test_a_one_line_change_to_a_1mb_file_is_skipped_with_size(self):
        self.big_gh("huge.yaml")
        files = [file_row("huge.yaml", changes=1), file_row("small.txt")]
        r, out = self.run_fetch(files)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        tsv = (out / "skipped.tsv").read_text()
        rows = [ln.split("\t") for ln in tsv.splitlines()]
        self.assertEqual([x[0] for x in rows], ["huge.yaml"], tsv)   # one line though head and base were both big
        self.assertTrue(rows[0][1].startswith("size: "), tsv)
        self.assertFalse((out / "head" / "huge.yaml").exists())
        self.assertFalse((out / "base" / "huge.yaml").exists())
        self.assertTrue((out / "head" / "small.txt").exists())
        self.assertTrue((out / "diffs" / "huge.yaml.patch").exists())   # the diff stays
        self.assertEqual(json.loads((out / "bundle.json").read_text())["bundle"]["skipped"], 1)

    def test_blob_cap_follows_the_config_key(self):
        self.big_gh("huge.yaml")
        self.state_dir.joinpath("config.json").write_text(json.dumps(
            {"bundle_max_files": 60, "bundle_max_kb": 200, "bundle_blob_max_kb": 2048}))
        r, out = self.run_fetch([file_row("huge.yaml", changes=1)])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((out / "skipped.tsv").read_text(), "")
        self.assertEqual((out / "head" / "huge.yaml").stat().st_size, 1048576)

    def test_a_skip_glob_file_is_listed_and_its_diff_kept(self):
        files = [file_row("package-lock.json"), file_row("web/app.min.js"), file_row("src/keep.py")]
        r, out = self.run_fetch(files)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = dict(ln.split("\t") for ln in (out / "skipped.tsv").read_text().splitlines())
        self.assertEqual(sorted(rows), ["package-lock.json", "web/app.min.js"])
        self.assertTrue(all(v.startswith("glob: ") for v in rows.values()))
        self.assertFalse((out / "head" / "package-lock.json").exists())
        self.assertTrue((out / "head" / "src" / "keep.py").exists())
        self.assertTrue((out / "diffs" / "package-lock.json.patch").exists())

    def test_files_json_holds_no_patch_fields(self):
        r, out = self.run_fetch([file_row("a.txt"), file_row("b/c.txt")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = json.loads((out / "files.json").read_text())
        self.assertEqual(len(rows), 2)
        self.assertTrue(all("patch" not in x for x in rows), rows)
        self.assertIn("+b", (out / "diffs" / "a.txt.patch").read_text())   # built from the patch before it was dropped


class OrphanSweep(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="kit-orphan-sweep."))
        self.addCleanup(shutil.rmtree, self.root, True)

    def session(self, name, age_hours=0):
        d = self.root / name
        (d / "pr-review" / "o_r" / "1").mkdir(parents=True)
        (d / "pr-review" / "o_r" / "1" / "diff.patch").write_text("x" * 10)
        (d / "next.md").write_text("keep")
        if age_hours:
            t = time.time() - age_hours * 3600
            for p in [d / "pr-review" / "o_r" / "1" / "diff.patch", d / "pr-review" / "o_r" / "1",
                      d / "pr-review" / "o_r", d / "pr-review"]:
                os.utime(p, (t, t))
        return d

    def dead_pid(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        return p.pid

    def test_a_bundle_whose_owner_process_is_gone_is_removed(self):
        gone = self.session(f"pid-{self.dead_pid()}")
        live = self.session(f"pid-{os.getpid()}")
        removed = kit_profile.sweep_orphan_pr_review(root=self.root)
        self.assertEqual([t for t, _n, _w in removed], [gone / "pr-review"])
        self.assertIn("is gone", removed[0][2])
        self.assertEqual(removed[0][1], 10)
        self.assertFalse((gone / "pr-review").exists())
        self.assertEqual((gone / "next.md").read_text(), "keep")   # only the bundle subtree goes
        self.assertTrue((live / "pr-review").exists())

    def test_an_old_bundle_goes_a_fresh_one_and_the_skip_dir_stay(self):
        old = self.session("sess-old", age_hours=30)
        fresh = self.session("sess-fresh", age_hours=1)
        own = self.session("sess-own", age_hours=30)
        removed = kit_profile.sweep_orphan_pr_review(root=self.root, skip=own)
        self.assertEqual([t for t, _n, _w in removed], [old / "pr-review"])
        self.assertTrue((fresh / "pr-review").exists())
        self.assertTrue((own / "pr-review").exists())

    def test_a_symlinked_subtree_is_never_followed(self):
        victim = Path(tempfile.mkdtemp(prefix="kit-orphan-victim."))
        self.addCleanup(shutil.rmtree, victim, True)
        (victim / "keep.txt").write_text("k")
        d = self.root / f"pid-{self.dead_pid()}"
        d.mkdir()
        (d / "pr-review").symlink_to(victim)
        self.assertEqual(kit_profile.sweep_orphan_pr_review(root=self.root), [])
        self.assertTrue((victim / "keep.txt").exists())

    def test_the_cli_sweeps_through_the_scratch_root(self):
        gone = self.session(f"pid-{self.dead_pid()}")
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_JOB_DIR", "KIT_SCRATCH", "XDG_RUNTIME_DIR")}
        parent = Path(tempfile.mkdtemp(prefix="kit-orphan-tmp."))
        self.addCleanup(shutil.rmtree, parent, True)
        env.update(TMPDIR=str(parent), CLAUDE_CODE_SESSION_ID="sweep-test-own")
        base = parent / f"ai-baton-kit-{os.getuid()}"   # session_scratch_root() under this TMPDIR
        base.mkdir(mode=0o700)
        shutil.move(str(gone), str(base / gone.name))
        r = subprocess.run([sys.executable, str(KIT / "context-db" / "bin" / "kit_profile.py"), "scratch",
                            "--sweep-orphan-pr-review"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("owner process", r.stdout)
        self.assertFalse((base / gone.name / "pr-review").exists())


if __name__ == "__main__":
    unittest.main()
