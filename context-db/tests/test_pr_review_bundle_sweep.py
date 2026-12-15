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


    def test_a_nested_lockfile_matches_by_basename_and_is_not_counted_against_the_file_cap(self):
        self.state_dir.joinpath("config.json").write_text(json.dumps({"bundle_max_files": 1, "bundle_max_kb": 200}))
        files = [file_row("web/package-lock.json"), file_row("svc/go.sum"), file_row("apps/x/pnpm-lock.yaml"),
                 file_row("src/keep.py")]
        r, out = self.run_fetch(files)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = dict(ln.split("\t") for ln in (out / "skipped.tsv").read_text().splitlines())
        self.assertEqual(sorted(rows), ["apps/x/pnpm-lock.yaml", "svc/go.sum", "web/package-lock.json"])
        self.assertTrue(all(v.startswith("glob: ") for v in rows.values()), rows)
        self.assertTrue((out / "head" / "src" / "keep.py").exists())   # the one file slot went to the real file

    def test_a_configured_glob_list_replaces_the_default(self):
        self.state_dir.joinpath("config.json").write_text(json.dumps({"bundle_skip_globs": ["*.txt"]}))
        r, out = self.run_fetch([file_row("a.txt"), file_row("yarn.lock")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = dict(ln.split("\t") for ln in (out / "skipped.tsv").read_text().splitlines())
        self.assertEqual(list(rows), ["a.txt"])
        self.assertTrue((out / "head" / "yarn.lock").exists())

    def test_a_malformed_glob_list_or_blob_cap_is_exit_2_not_a_silent_default(self):
        for cfg in ({"bundle_skip_globs": "*.lock"}, {"bundle_skip_globs": [1]}, {"bundle_blob_max_kb": "big"},
                    {"bundle_blob_max_kb": "256"}, {"bundle_blob_max_kb": 0}, {"bundle_blob_max_kb": "08"},
                    {"bundle_blob_max_kb": 1.5}, {"bundle_blob_max_kb": False}):
            with self.subTest(cfg=cfg):
                self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
                r, _out = self.run_fetch([file_row("a.txt")])
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(next(iter(cfg)), r.stderr)

    def test_a_renamed_file_over_the_cap_leaves_a_file_at_its_old_path_alone(self):
        self.big_gh("huge.yaml")
        # `old.txt` is another file of the PR: renamed-from path of huge.yaml must not delete head/old.txt
        ren = file_row("huge.yaml", status="renamed", changes=1)
        ren["previous_filename"] = "old.txt"
        r, out = self.run_fetch([ren, file_row("old.txt")])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((out / "head" / "old.txt").exists())
        self.assertFalse((out / "head" / "huge.yaml").exists())


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class BundleCoverage(unittest.TestCase):
    """#843: a touched file the bundle cannot show is recorded (skipped.tsv, null diff, coverage), never silent."""
    def setUp(self):
        self.h = base_tests.FetchContextStub("run_fetch")
        self.h.setUp()
        self.addCleanup(shutil.rmtree, self.h.tmp, True)
        self.run_fetch = self.h.run_fetch

    def pr_with_changed(self, n):
        moved = json.loads(base_tests.PR_JSON)
        moved["changed_files"] = n
        return {"STUB_PR_JSON": json.dumps(moved)}

    def test_a_file_without_patch_has_one_no_patch_row_and_a_null_diff(self):
        files = [file_row("a.py"), file_row("img.png", patch=None), file_row("lock/uv.lock", patch=None)]
        for f in files:
            if f["patch"] is None:
                del f["patch"]
        r, out = self.run_fetch(files, extra_env=self.pr_with_changed(3))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = [ln.split("\t") for ln in (out / "skipped.tsv").read_text().splitlines()]
        self.assertEqual(sorted(x[0] for x in rows), ["img.png", "lock/uv.lock"])   # one row each, the glob row is not doubled
        by = {x[0]: x[1] for x in rows}
        self.assertTrue(by["img.png"].startswith("no-patch: "), by)
        self.assertTrue(by["lock/uv.lock"].startswith("glob: "), by)
        b = json.loads((out / "bundle.json").read_text())
        diffs = {f["filename"]: f["diff"] for f in b["files"]}
        self.assertEqual(diffs, {"a.py": "diffs/a.py.patch", "img.png": None, "lock/uv.lock": None})
        self.assertFalse((out / "diffs" / "img.png.patch").exists())
        self.assertEqual(sorted(u["path"] for u in b["coverage"]["unreadable"]), ["img.png", "lock/uv.lock"])
        self.assertEqual(json.loads((out / "manifest.json").read_text())["coverage"], b["coverage"])
        self.assertEqual(b["bundle"]["skipped"], 2)
        self.assertIn("no-patch 1", r.stdout)
        self.assertIn("unreadable: 2 (img.png, lock/uv.lock)", r.stdout)

    def stub_blobs(self):
        """A stub gh whose blobs for `same*` paths are identical on both sides and for `empty*` paths are empty."""
        gh = self.h.tmp / "bin" / "gh"
        gh.write_text(gh.read_text().replace(
            "      *gone*)", "      */same*|same*) printf 'same-bytes'; exit 0 ;;\n      */empty*|empty*) exit 0 ;;\n      *differ*) printf 'bytes-at-%s' \"${path##*ref=}\"; exit 0 ;;\n      *gone*)", 1))

    @staticmethod
    def nopatch(name, status, changes=0, previous=None):
        r = {"filename": name, "status": status, "changes": changes, "additions": changes, "deletions": 0}
        if previous:
            r["previous_filename"] = previous
        return r

    def test_no_content_files_are_not_unreadable_and_a_changed_or_binary_one_is(self):
        self.stub_blobs()
        files = [self.nopatch("same_new.py", "renamed", previous="same_old.py"),   # pure rename: identical copies
                 self.nopatch("same_run.sh", "modified"),                           # mode-only change
                 self.nopatch("empty__init__.py", "added"),                         # empty added file
                 self.nopatch("empty_gone.py", "removed"),                          # empty removed file
                 self.nopatch("logo.png", "added"),                                 # binary: non-empty blob, no changed lines
                 self.nopatch("differ_data.bin", "modified"),                      # binary changed: copies differ
                 self.nopatch("renamed_bin", "renamed", previous="old_bin"),        # rename whose copies differ
                 self.nopatch("big.json", "modified", changes=500),                 # patch too large for the API
                 file_row("with_patch.py")]
        r, out = self.run_fetch(files, extra_env=self.pr_with_changed(len(files)))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cov = json.loads((out / "bundle.json").read_text())["coverage"]
        self.assertEqual(sorted(u["path"] for u in cov["unreadable"]), ["big.json", "differ_data.bin", "logo.png", "renamed_bin"])
        self.assertEqual(sorted(u["path"] for u in cov["no_content"]),
                         ["empty__init__.py", "empty_gone.py", "same_new.py", "same_run.sh"])
        tsv = {ln.split("\t")[0]: ln.split("\t")[1] for ln in (out / "skipped.tsv").read_text().splitlines()}
        self.assertEqual(sorted(tsv), ["big.json", "differ_data.bin", "logo.png", "renamed_bin"])   # no row for a no-content file
        self.assertTrue(all(v.startswith("no-patch: ") for v in tsv.values()), tsv)
        self.assertEqual(json.loads((out / "manifest.json").read_text())["coverage"], cov)

    def test_a_deleted_or_added_file_with_a_patch_and_a_skipped_one_with_a_patch_are_not_unreadable(self):
        files = [file_row("gone_for_good.py", status="removed", patch="@@ -1 +0,0 @@\n-a"),
                 file_row("fresh.py", status="added", patch="@@ -0,0 +1 @@\n+a"),
                 file_row("package-lock.json"),
                 file_row("pyproject.toml")]
        r, out = self.run_fetch(files, extra_env=self.pr_with_changed(4))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cov = json.loads((out / "bundle.json").read_text())["coverage"]
        self.assertEqual((cov["unreadable"], cov["no_content"], cov["files_complete"]), ([], [], True))
        tsv = (out / "skipped.tsv").read_text()
        self.assertIn("package-lock.json\tglob:", tsv)   # a glob row with a patch: skipped, still readable from diffs/
        self.assertEqual(json.loads((out / "bundle.json").read_text())["files"][2]["diff"], "diffs/package-lock.json.patch")

    def test_a_size_skipped_file_with_a_patch_stays_readable(self):
        r, out = self.run_fetch([file_row("huge.yaml", changes=9000)], extra_env=self.pr_with_changed(1))
        cov = json.loads((out / "bundle.json").read_text())["coverage"]
        self.assertEqual(cov["unreadable"], [])
        self.assertIn("size: ", (out / "skipped.tsv").read_text())

    def test_a_list_at_the_files_api_cap_is_never_complete(self):
        files = [self.nopatch(f"f{i}", "added") for i in range(3000)]   # no patch: the per-patch loop of the script is the slow part
        listed = self.h.tmp / "files-3000.json"   # too long for one env value: the stub reads the list from a file
        listed.write_text(json.dumps(files))
        gh = self.h.tmp / "bin" / "gh"
        gh.write_text(gh.read_text().replace("""printf '%s\\n' "$STUB_FILES_JSON";""", f"cat '{listed}';", 1))
        # 3000 files is the script's own cap (FILES_CAP), so the list cannot shrink; the one call gets 360 s: its slowest hosted
        # time is at most the whole module's 107.3 s (macOS leg of this PR's run; main's was 90.5 s, one run passed 60 s there), and
        # 360 s is over three times that
        r, out = self.run_fetch([], extra_env=self.pr_with_changed(3000), timeout=360)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cov = json.loads((out / "bundle.json").read_text())["coverage"]
        self.assertEqual((cov["files_listed"], cov["files_complete"]), (3000, False))
        self.assertIn("INCOMPLETE", r.stdout)

    def test_a_big_file_without_patch_keeps_its_size_row_only_and_stays_unreadable(self):
        big = file_row("huge.yaml", changes=9000)
        del big["patch"]
        r, out = self.run_fetch([big, file_row("a.py")], extra_env=self.pr_with_changed(2))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = [ln.split("\t") for ln in (out / "skipped.tsv").read_text().splitlines()]
        self.assertEqual([x[0] for x in rows], ["huge.yaml"])
        self.assertTrue(rows[0][1].startswith("size: "), rows)
        cov = json.loads((out / "bundle.json").read_text())["coverage"]
        self.assertEqual([u["path"] for u in cov["unreadable"]], ["huge.yaml"])

    def test_more_changed_files_than_listed_is_files_complete_false_and_said_in_the_summary(self):
        r, out = self.run_fetch([file_row("a.py"), file_row("b.py"), file_row("c.py")], extra_env=self.pr_with_changed(3500))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cov = json.loads((out / "bundle.json").read_text())["coverage"]
        self.assertEqual((cov["files_listed"], cov["changed_files"], cov["files_complete"], cov["unlisted"]), (3, 3500, False, 3497))
        self.assertIn("INCOMPLETE", r.stdout)
        self.assertIn("3 of 3500", r.stdout)

    def test_a_full_list_is_complete_and_has_nothing_unreadable(self):
        r, out = self.run_fetch([file_row("a.py")], extra_env=self.pr_with_changed(1))
        cov = json.loads((out / "bundle.json").read_text())["coverage"]
        self.assertTrue(cov["files_complete"])
        self.assertEqual(cov["unreadable"], [])
        self.assertNotIn("INCOMPLETE", r.stdout)

    def test_an_unknown_changed_files_count_is_never_complete(self):
        moved = json.loads(base_tests.PR_JSON)
        del moved["changed_files"]
        r, out = self.run_fetch([file_row("a.py")], extra_env={"STUB_PR_JSON": json.dumps(moved)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(json.loads((out / "bundle.json").read_text())["coverage"]["files_complete"])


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
        removed = kit_profile.sweep_orphan_pr_review(root=self.root, skip=own, owner_live=lambda d: False)
        self.assertEqual([t for t, _n, _w in removed], [old / "pr-review"])
        self.assertTrue((fresh / "pr-review").exists())
        self.assertTrue((own / "pr-review").exists())

    def test_a_live_owner_keeps_its_bundle_however_old(self):
        live_pid = self.session(f"pid-{os.getpid()}", age_hours=30)
        with_owner = self.session("sess-live", age_hours=30)
        no_owner = self.session("sess-dead", age_hours=30)
        removed = kit_profile.sweep_orphan_pr_review(
            root=self.root, owner_live=lambda d: d.name == "sess-live")
        self.assertEqual([t for t, _n, _w in removed], [no_owner / "pr-review"])
        self.assertTrue((live_pid / "pr-review").exists())
        self.assertTrue((with_owner / "pr-review").exists())

    def store(self, rows):
        ctx = Path(tempfile.mkdtemp(prefix="kit-orphan-ctx."))
        self.addCleanup(shutil.rmtree, ctx, True)
        (ctx / "sessions").mkdir()
        for name, sid, status in rows:
            (ctx / "sessions" / f"{name}.md").write_text(
                f"---\nsession: {name}\nsession_id: {sid}\nstatus: {status}\n---\n")
        return ctx

    def record(self, d, ctx, pid=None):
        rec = d / "pr-review" / "context-root"
        t = (d / "pr-review").stat().st_mtime   # as old as the bundle it was written with
        rec.write_text(f"{ctx}\n" + (f"{pid}\n" if pid else ""))
        os.utime(rec, (t, t))
        os.utime(d / "pr-review", (t, t))

    def test_the_recorded_stores_registry_row_decides_a_session_id_dir(self):
        ctx = self.store([("alpha", "sid-alpha", "active"), ("beta", "sid-beta", "ended")])
        alive, ended = self.session("sid-alpha", age_hours=30), self.session("sid-beta", age_hours=30)
        for d in (alive, ended):
            self.record(d, ctx)
        removed = kit_profile.sweep_orphan_pr_review(root=self.root)
        self.assertEqual([t for t, _n, _w in removed], [ended / "pr-review"])
        self.assertTrue((alive / "pr-review").exists())

    def test_a_session_of_another_workspace_is_looked_up_in_its_own_store(self):
        mine = self.store([])   # the workspace running the sweep: no row for the other session
        other = self.store([("gamma", "sid-gamma", "active")])
        d = self.session("sid-gamma", age_hours=30)
        self.record(d, other)
        old = os.environ.get("CONTEXT_ROOT")
        os.environ["CONTEXT_ROOT"] = str(mine)
        self.addCleanup(lambda: os.environ.pop("CONTEXT_ROOT", None) if old is None
                        else os.environ.__setitem__("CONTEXT_ROOT", old))
        self.assertEqual(kit_profile.sweep_orphan_pr_review(root=self.root), [])
        self.assertTrue((d / "pr-review").exists())

    def test_an_unreadable_row_or_store_keeps_the_bundle(self):
        ctx = self.store([("delta", "sid-delta", "active")])
        (ctx / "sessions" / "bad.md").write_bytes(b"---\nsession_id: \xff\xfe\n---\n")   # not UTF-8
        d = self.session("sid-delta2", age_hours=30)   # no matching row: the unreadable one may be its row
        self.record(d, ctx)
        gone_store = self.session("sid-elsewhere", age_hours=30)
        self.record(gone_store, ctx.parent / "no-such-store")
        self.assertEqual(kit_profile.sweep_orphan_pr_review(root=self.root), [])

    def test_a_dir_with_no_recorded_store_falls_to_the_age_rule(self):
        old = self.session("sid-legacy", age_hours=30)
        fresh = self.session("sid-fresh2", age_hours=1)
        removed = kit_profile.sweep_orphan_pr_review(root=self.root)
        self.assertEqual([t for t, _n, _w in removed], [old / "pr-review"])
        self.assertTrue((fresh / "pr-review").exists())

    def scratch_run(self, parent=None, **extra):
        env = {k: v for k, v in os.environ.items()
               if k not in ("CLAUDE_JOB_DIR", "KIT_SCRATCH", "XDG_RUNTIME_DIR", "CONTEXT_ROOT", "CLAUDE_PID")}
        if parent is None:
            parent = Path(tempfile.mkdtemp(prefix="kit-orphan-rec."))
            self.addCleanup(shutil.rmtree, parent, True)
        env.update(TMPDIR=str(parent), CLAUDE_CODE_SESSION_ID="rec-test", **extra)
        r = subprocess.run([sys.executable, str(KIT / "context-db" / "bin" / "kit_profile.py"), "scratch", "pr-review"],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        want = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import kit_profile as k; "
                               "print(k.context_root().resolve())", str(KIT / "context-db" / "bin")],
                              env=env, capture_output=True, text=True, timeout=30).stdout.strip()
        return Path(r.stdout.strip()), want

    def test_scratch_records_the_live_store_and_the_owning_pid(self):
        top, want = self.scratch_run(CLAUDE_PID=str(os.getpid()))
        self.assertEqual((top / "context-root").read_text(), f"{want}\n{os.getpid()}\n")

    def test_scratch_rewrites_the_record_when_it_differs(self):
        parent = Path(tempfile.mkdtemp(prefix="kit-orphan-rec."))
        self.addCleanup(shutil.rmtree, parent, True)
        top, want = self.scratch_run(parent, CLAUDE_PID="111")
        (top / "context-root").write_text("/old/store\n99\n")
        top, _w = self.scratch_run(parent, CLAUDE_PID="222")
        self.assertEqual((top / "context-root").read_text(), f"{want}\n222\n")

    def test_a_fixture_store_is_never_recorded(self):
        top, _want = self.scratch_run(CONTEXT_ROOT=str(Path(tempfile.mkdtemp(prefix="kit-fixture-store."))), CLAUDE_PID="111")
        self.assertFalse((top / "context-root").exists())

    def test_a_live_recorded_pid_keeps_an_old_unregistered_bundle(self):
        ctx = self.store([])
        d = self.session("sid-never-registered", age_hours=30)
        self.record(d, ctx, pid=os.getpid())
        removed = kit_profile.sweep_orphan_pr_review(root=self.root)
        self.assertEqual(removed, [])
        self.assertTrue((d / "pr-review").exists())

    def test_a_dead_recorded_pid_with_no_row_falls_to_the_age_rule(self):
        ctx = self.store([])
        d = self.session("sid-gone", age_hours=30)
        self.record(d, ctx, pid=self.dead_pid())
        removed = kit_profile.sweep_orphan_pr_review(root=self.root)
        self.assertEqual([t for t, _n, _w in removed], [d / "pr-review"])

    def test_a_file_rewritten_in_place_keeps_an_old_tree(self):
        d = self.session("sess-busy", age_hours=30)
        (d / "pr-review" / "o_r" / "1" / "triage.json").write_text("{}")   # mtime now; no directory mtime moves
        d2 = self.session("sess-idle", age_hours=30)
        removed = kit_profile.sweep_orphan_pr_review(root=self.root, owner_live=lambda d: False)
        self.assertEqual([t for t, _n, _w in removed], [d2 / "pr-review"])
        self.assertTrue((d / "pr-review").exists())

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


class SweepCallers(unittest.TestCase):
    """`kit-health.py --sweep-scratch` and `zombie-sweep.sh --kill` both run the orphan sweep."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-orphan-callers."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "ctx" / "sessions").mkdir(parents=True)
        root = self.tmp / "tmp" / f"ai-baton-kit-{os.getuid()}"
        root.mkdir(parents=True, mode=0o700)
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.bundle = root / f"pid-{p.pid}" / "pr-review"
        self.bundle.mkdir(parents=True)
        (self.bundle / "x").write_text("x")
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("CLAUDE_JOB_DIR", "KIT_SCRATCH", "XDG_RUNTIME_DIR", "CLAUDE_PID", "CLAUDE_CODE_SESSION_ID")}
        self.env.update(TMPDIR=str(self.tmp / "tmp"), CONTEXT_ROOT=str(self.tmp / "ctx"), CLAUDE_CODE_SESSION_ID="callers-own")

    def test_kit_health_sweep_scratch_removes_the_orphan_bundle(self):
        r = subprocess.run([sys.executable, str(KIT / "skills" / "kit-health" / "kit-health.py"), "--sweep-scratch"],
                           env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("orphan pr-review bundle", r.stdout)
        self.assertFalse(self.bundle.exists())

    @unittest.skipUnless(shutil.which("bash"), "bash needed")
    def test_zombie_sweep_kill_removes_the_orphan_bundle(self):
        r = subprocess.run(["bash", str(KIT / "skills" / "session-register" / "zombie-sweep.sh"), "--kill"],
                           env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("owner process", r.stdout)
        self.assertFalse(self.bundle.exists())
        # list mode never deletes
        self.bundle.mkdir(parents=True)
        subprocess.run(["bash", str(KIT / "skills" / "session-register" / "zombie-sweep.sh")],
                       env=self.env, capture_output=True, text=True, timeout=60)
        self.assertTrue(self.bundle.exists())


if __name__ == "__main__":
    unittest.main()
