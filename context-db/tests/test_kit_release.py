"""workspace.mk's kit_release / kit_release_dry against a temp workspace and a bare origin (#85): a clone workspace
cuts from its `.claude/` by default, a plugin-shaped workspace (no `.claude/`) from `KIT_CHECKOUT`, and without a
checkout the target stops with one line naming `KIT_CHECKOUT`. conventional-release is faked through `_CREL` (a
command-line variable beats the file's `:=`), so no network and no uv. Run: make -C .claude/context-db test."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
MAKE = shutil.which("make")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests import hermetic_env  # noqa: E402


def _env(home: Path) -> dict:
    """hermetic_env(home) with any inherited proxy or make-runtime variable stripped too — this file's own
    concern, not hermetic_env's."""
    return {k: v for k, v in hermetic_env(home).items()
            if "proxy" not in k.lower() and not k.startswith("MAKE") and k not in ("MFLAGS", "CONTEXT_ROOT")}


# kit_release runs release_units.py on the release branch (#906): a seed kit carries it and the modules it imports,
# and a release tag for it to diff from
RELEASE_UNITS = ("release_units.py", "review_gate.py", "frontmatter.py", "leak_shapes.py")


def seed_release_units(seed: Path) -> None:
    for name in RELEASE_UNITS:
        shutil.copy(KIT / "context-db" / "bin" / name, seed / "context-db" / "bin")


@unittest.skipUnless(MAKE, "make not installed")
class KitRelease(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-release-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = _env(self.tmp)
        self.origin = self.tmp / "origin.git"
        seed = self.tmp / "seed"
        self.git("init", "-q", "--bare", str(self.origin), cwd=self.tmp)
        self.git("-c", "init.defaultBranch=main", "init", "-q", str(seed), cwd=self.tmp)
        (seed / "context-db" / "bin").mkdir(parents=True)
        shutil.copy(KIT / "context-db" / "bin" / "kit_profile.py", seed / "context-db" / "bin")
        seed_release_units(seed)
        (seed / "VERSION").write_text("0.1.0\n")
        self.git("add", "-A", cwd=seed)
        self.git("commit", "-qm", "init", cwd=seed)
        self.git("tag", "v" + (seed / "VERSION").read_text().strip(), cwd=seed)
        self.git("push", "-q", "--tags", str(self.origin), "HEAD:main", cwd=seed)
        self.git("--git-dir", str(self.origin), "symbolic-ref", "HEAD", "refs/heads/main", cwd=self.tmp)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        # the fake release tool: prints its arguments and the directory it ran in (the throwaway worktree)
        self.crel = self.tmp / "crel.sh"
        self.crel.write_text('#!/bin/sh\n[ "$1" = next ] && { echo 0.2.0; exit 0; }\necho "CREL $* in $(basename "$PWD")"\n')
        self.crel.chmod(0o755)

    def git(self, *args, cwd):
        subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True, capture_output=True)

    def clone(self, dest: Path) -> Path:
        self.git("clone", "-q", str(self.origin), str(dest), cwd=self.tmp)
        return dest

    def make(self, *args) -> subprocess.CompletedProcess:
        return subprocess.run([MAKE, "-s", "-f", str(KIT / "workspace.mk"), f"_CREL={self.crel}", *args],
                              cwd=self.ws, env=self.env, capture_output=True, text=True)

    def assert_dry_ran(self, r, checkout: Path):
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("CREL release --dry-run in kit_release-run", r.stdout)
        self.assertFalse((self.ws / ".worktrees" / "kit_release-run").exists())  # the throwaway worktree is gone
        wts = subprocess.run(["git", "-C", str(checkout), "worktree", "list"], env=self.env,
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(len(wts.strip().splitlines()), 1, wts)  # and pruned from the checkout

    def test_clone_defaults_to_dot_claude(self):
        checkout = self.clone(self.ws / ".claude")
        self.assert_dry_ran(self.make("kit_release_dry"), checkout)

    def test_plugin_workspace_uses_kit_checkout(self):
        for name in ("kit-clone", "kit clone"):  # a path with a space stays one argument
            with self.subTest(name=name):
                checkout = self.clone(self.tmp / name)
                self.assert_dry_ran(self.make("kit_release_dry", f"KIT_CHECKOUT={checkout}"), checkout)

    def test_workspace_path_with_a_space(self):
        # the throwaway worktree lives under the workspace: its path must stay one argument in every git call
        self.ws = self.tmp / "my ws"
        self.ws.mkdir()
        checkout = self.clone(self.ws / ".claude")
        self.assert_dry_ran(self.make("kit_release_dry"), checkout)

    def test_no_checkout_names_kit_checkout(self):
        for extra in ((), (f"KIT_CHECKOUT={self.tmp / 'missing'}",)):
            with self.subTest(extra=extra):
                r = self.make("kit_release_dry", *extra)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("KIT_CHECKOUT=", r.stdout)
                self.assertNotIn("CREL", r.stdout)
                self.assertFalse((self.ws / ".worktrees").exists())


@unittest.skipUnless(MAKE, "make not installed")
class KitReleaseMarketplaceRef(unittest.TestCase):
    """kit_release's post-CREL step: after a real (non-dry) release commit, bump_marketplace_ref.py runs
    in the release worktree and its change reaches origin as a second commit on the release branch — still
    inside the one open PR, since a squash-merge later collapses both into one `chore(release):` commit.
    conventional-release is faked (branch + VERSION/plugin.json bump + commit + push + a PR-URL line), and so
    is `gh` (only `pr edit --add-label` needs to exit 0 — no real GitHub call)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-release-mkt-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = _env(self.tmp)
        self.origin = self.tmp / "origin.git"
        seed = self.tmp / "seed"
        self.git("init", "-q", "--bare", str(self.origin), cwd=self.tmp)
        self.git("-c", "init.defaultBranch=main", "init", "-q", str(seed), cwd=self.tmp)
        (seed / "context-db" / "bin").mkdir(parents=True)
        shutil.copy(KIT / "context-db" / "bin" / "kit_profile.py", seed / "context-db" / "bin")
        seed_release_units(seed)
        shutil.copy(KIT / "context-db" / "bin" / "bump_marketplace_ref.py", seed / "context-db" / "bin")
        (seed / "VERSION").write_text("0.1.0\n")
        (seed / "skills" / "demo").mkdir(parents=True)
        (seed / "skills" / "demo" / "SKILL.md").write_text(
            '---\nname: demo\nmetadata:\n  version: "3"\n  updated: "2026-09-01"\n  reviewed: "2026-09-01"\n---\n# demo\n')
        (seed / ".claude-plugin").mkdir()
        (seed / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "x", "version": "0.1.0"}))
        (seed / ".claude-plugin" / "marketplace.json").write_text(json.dumps(
            {"name": "m", "owner": {"name": "o"},
             "plugins": [{"name": "x", "source": {"source": "github", "repo": "o/x", "ref": "v0.1.0"}}]}))
        self.git("add", "-A", cwd=seed)
        self.git("commit", "-qm", "init", cwd=seed)
        self.git("tag", "v" + (seed / "VERSION").read_text().strip(), cwd=seed)
        # a skill changed since the tag: the release bumps it (#906)
        (seed / "skills" / "demo" / "run.sh").write_text("#!/bin/sh\necho hi\n")
        self.git("add", "-A", cwd=seed)
        self.git("commit", "-qm", "feat: demo script", cwd=seed)
        self.git("push", "-q", "--tags", str(self.origin), "HEAD:main", cwd=seed)
        self.git("--git-dir", str(self.origin), "symbolic-ref", "HEAD", "refs/heads/main", cwd=self.tmp)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        fakebin = self.tmp / "fakebin"
        fakebin.mkdir()
        # the fake release tool: on a real (non-dry) `release`, cuts the branch itself, bumps VERSION and
        # plugin.json the way conventional-release's version-files does, commits, pushes, and prints a PR line —
        # everything workspace.mk's own recipe expects back from the real tool
        self.crel = fakebin / "crel.sh"
        self.crel.write_text(
            "#!/bin/sh\nset -e\n"
            'if [ "$1" = "next" ]; then echo 0.2.0; exit 0; fi\n'
            'if [ "$1" = "release" ] && [ "$2" != "--dry-run" ]; then\n'
            "  git checkout -q -b release/v0.2.0\n"
            '  printf "0.2.0\\n" > VERSION\n'
            '  printf "# Changelog\\n\\n## 0.2.0 (%s)\\n" "$(date -u +%F)" > CHANGELOG.md\n'
            "  python3 -c \"import json,pathlib; p=pathlib.Path('.claude-plugin/plugin.json'); "
            "d=json.loads(p.read_text()); d['version']='0.2.0'; p.write_text(json.dumps(d))\"\n"
            "  git add VERSION CHANGELOG.md .claude-plugin/plugin.json\n"
            '  git commit -q -m "chore(release): 0.2.0"\n'
            "  git push -q origin release/v0.2.0  # no upstream, like a tool that pushes a refspec\n"
            '  echo "https://github.com/o/x/pull/1"\n'
            "fi\n"
        )
        self.crel.chmod(0o755)
        gh = fakebin / "gh"
        gh.write_text('#!/bin/sh\necho "gh $*" >&2\nexit 0\n')
        gh.chmod(0o755)
        self.env["PATH"] = f"{fakebin}:{self.env['PATH']}"

    def git(self, *args, cwd):
        subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True, capture_output=True)

    def clone(self, dest: Path) -> Path:
        self.git("clone", "-q", str(self.origin), str(dest), cwd=self.tmp)
        return dest

    def test_pins_the_marketplace_ref_as_a_second_commit_on_the_release_branch(self):
        self.clone(self.ws / ".claude")
        r = subprocess.run([MAKE, "-s", "-f", str(KIT / "workspace.mk"), f"_CREL={self.crel}", "kit_release"],
                            cwd=self.ws, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        show = subprocess.run(
            ["git", "--git-dir", str(self.origin), "log", "--format=%s", "release/v0.2.0"],
            env=self.env, capture_output=True, text=True, check=True).stdout
        self.assertIn("chore(release): pin marketplace ref", show)
        blob = subprocess.run(
            ["git", "--git-dir", str(self.origin), "show", "release/v0.2.0:.claude-plugin/marketplace.json"],
            env=self.env, capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(blob)["plugins"][0]["source"]["ref"], "v0.2.0")


    def test_bumps_the_changed_units_as_a_commit_on_the_release_branch(self):
        # #906: release_units.py runs on the release branch; the dry run prints the plan and writes nothing
        self.clone(self.ws / ".claude")
        dry = subprocess.run([MAKE, "-s", "-f", str(KIT / "workspace.mk"), f"_CREL={self.crel}", "kit_release_dry"],
                             cwd=self.ws, env=self.env, capture_output=True, text=True)
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("bump  skills/demo/SKILL.md  3 → 4", dry.stdout)
        self.assertIn("would bump 1 unit(s) changed since v0.1.0", dry.stdout)
        r = subprocess.run([MAKE, "-s", "-f", str(KIT / "workspace.mk"), f"_CREL={self.crel}", "kit_release"],
                           cwd=self.ws, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        log = subprocess.run(["git", "--git-dir", str(self.origin), "log", "--format=%s", "release/v0.2.0"],
                             env=self.env, capture_output=True, text=True, check=True).stdout
        self.assertIn("chore(release): bump changed units", log)
        unit = subprocess.run(["git", "--git-dir", str(self.origin), "show", "release/v0.2.0:skills/demo/SKILL.md"],
                              env=self.env, capture_output=True, text=True, check=True).stdout
        self.assertIn('version: "4"', unit)

    def test_the_dry_run_with_no_reachable_tag_exits_2_and_removes_its_worktree(self):
        # #906: no `v*` tag to diff from — release_units.py exits 2 and the dry run passes that code on
        self.git("--git-dir", str(self.origin), "tag", "-d", "v0.1.0", cwd=self.tmp)
        self.clone(self.ws / ".claude")
        r = subprocess.run([MAKE, "-s", "-f", str(KIT / "workspace.mk"), f"_CREL={self.crel}", "kit_release_dry"],
                           cwd=self.ws, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("no `v[0-9]*` tag reachable from HEAD", r.stderr)
        self.assertIn("kit_release_dry: release_units.py could not plan the unit bumps (exit 2, above)", r.stdout)
        self.assertFalse((self.ws / ".worktrees" / "kit_release-run").exists())

    def test_a_failed_bump_keeps_the_branch_and_worktree_and_exits_1(self):
        bad = self.tmp / "bad"
        self.clone(bad)
        (bad / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\nmetadata:\n  version: \"x\"\n---\n")
        self.git("commit", "-qam", "fix: break the version", cwd=bad)
        self.git("push", "-q", "origin", "HEAD:main", cwd=bad)
        self.clone(self.ws / ".claude")
        r = subprocess.run([MAKE, "-s", "-f", str(KIT / "workspace.mk"), f"_CREL={self.crel}", "kit_release"],
                           cwd=self.ws, env=self.env, capture_output=True, text=True)
        # the recipe's documented `exit 1`; make itself then exits 2 and names the recipe's code
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertRegex(r.stderr, r"\[[^]]*kit_release\] Error 1\b")
        self.assertIn("bumping the changed units failed on release/v0.2.0", r.stdout)
        self.assertTrue((self.ws / ".worktrees" / "kit_release-run").is_dir())


class ConventionalReleaseVersionPin(unittest.TestCase):
    """The default `_CREL` (no test overriding it via the command line, as KitRelease above does) reads an exact
    version from `.github/versions.env` next to workspace.mk — one pin, not the floating range release.yml,
    pr-title.yml and this file each held before it existed. `KIT=` on the command line points the `-include` at a
    fixture directory, the same seam the file's own header documents for naming the kit."""

    @staticmethod
    def crel_for(version: str) -> str:
        # `make test` (docs/contributing.md) itself runs as a make recipe, so this process may already carry
        # MAKELEVEL/MAKEFLAGS from that outer make — strip them (as _env() above does for KitRelease) so the
        # inner make below prints nothing but the target's own output, not an inherited "Entering directory".
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MAKE", "MFLAGS"))}
        # `--eval` is GNU make 4+ only (Apple ships 3.81); an included wrapper makefile works on both.
        with tempfile.TemporaryDirectory() as tmp:
            kit = Path(tmp)
            (kit / ".github").mkdir()
            (kit / ".github" / "versions.env").write_text(f"CONVENTIONAL_RELEASE_VERSION={version}\n")
            wrapper = kit / "print-crel.mk"
            wrapper.write_text(f"include {KIT / 'workspace.mk'}\nprint-crel: ; @printf '%s' \"$(_CREL)\"\n", encoding="utf-8")
            r = subprocess.run([MAKE, "-f", str(wrapper), "-s", "print-crel", f"KIT={kit}"],
                               capture_output=True, text=True, cwd=tmp, env=env, check=True)
            return r.stdout

    def test_reads_the_exact_version_no_floating_range(self):
        pinned = "0." + "9.9"  # fact-shaped, assembled at run time
        self.assertEqual(self.crel_for(pinned),
                         f"uvx -q --from conventional-release=={pinned} conventional-release")

    def test_no_trailing_blanks_in_the_value(self):
        # a comment on the `_CREL` line itself would leave blanks before it in the value (the same class of bug
        # test_ci_hygiene.py's EngineMakefile check guards for CONTEXT) — assert the printed value has none.
        value = self.crel_for("1.2.3")
        self.assertEqual(value, value.strip())


@unittest.skipUnless(MAKE, "make not installed")
class KitReleaseLevelInference(unittest.TestCase):
    """Below 1.0.0, kit_release/_dry ask the release tool for the next version (`next`, never their own reading
    of the commits) to catch an inferred major and run with `minor` instead — every machine takes a
    Machines-footer step the same way pre-1.0, it is not a 1.0.0. A tool that cannot name the next version cuts
    nothing. On 1.x, or with an explicit LEVEL, the tool is not asked and nothing is overridden."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-release-level-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = _env(self.tmp)
        self.call_log = self.tmp / "calls.log"
        self.env["CALL_LOG"] = str(self.call_log)
        self.origin = self.tmp / "origin.git"
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        # records every invocation's arguments; `next` answers the way the real tool does — the bare version on
        # stdout, or an `error:` line on stderr and exit 1 (NEXT_FAIL) — and `release` prints its status line
        # on stderr, as the real one does, so a recipe that parsed that line would not pass here by accident
        self.crel = self.tmp / "crel.sh"
        self.crel.write_text(
            "#!/bin/sh\n"
            'echo "$*" >> "$CALL_LOG"\n'
            'if [ "$1" = "next" ]; then\n'
            '  if [ -n "$NEXT_FAIL" ]; then echo "error: $NEXT_FAIL" >&2; exit 1; fi\n'
            '  printf "%s\\n" "$NEXT_VER"\n'
            "else\n"
            '  echo "release status line" >&2\n'
            '  echo "CREL $* in $(basename "$PWD")"\n'
            "fi\n"
        )
        self.crel.chmod(0o755)

    def git(self, *args, cwd):
        subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True, capture_output=True)

    def clone(self, dest: Path) -> Path:
        self.git("clone", "-q", str(self.origin), str(dest), cwd=self.tmp)
        return dest

    def seed(self, version: str) -> None:
        seed = self.tmp / "seed"
        self.git("init", "-q", "--bare", str(self.origin), cwd=self.tmp)
        self.git("-c", "init.defaultBranch=main", "init", "-q", str(seed), cwd=self.tmp)
        (seed / "context-db" / "bin").mkdir(parents=True)
        shutil.copy(KIT / "context-db" / "bin" / "kit_profile.py", seed / "context-db" / "bin")
        seed_release_units(seed)
        (seed / "VERSION").write_text(f"{version}\n")
        self.git("add", "-A", cwd=seed)
        self.git("commit", "-qm", "init", cwd=seed)
        self.git("tag", "v" + (seed / "VERSION").read_text().strip(), cwd=seed)
        self.git("push", "-q", "--tags", str(self.origin), "HEAD:main", cwd=seed)
        self.git("--git-dir", str(self.origin), "symbolic-ref", "HEAD", "refs/heads/main", cwd=self.tmp)
        self.clone(self.ws / ".claude")

    def make(self, *args) -> subprocess.CompletedProcess:
        return subprocess.run([MAKE, "-s", "-f", str(KIT / "workspace.mk"), f"_CREL={self.crel}", *args],
                              cwd=self.ws, env=self.env, capture_output=True, text=True)

    def calls(self) -> list[str]:
        return self.call_log.read_text().splitlines() if self.call_log.exists() else []

    def test_0x_inferred_major_runs_with_minor_and_notes_it(self):
        self.seed("0.1.0")
        self.env["NEXT_VER"] = "1.0.0"
        r = self.make("kit_release_dry")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls(), ["next", "release --dry-run minor"])
        self.assertIn("cutting a minor instead", r.stdout)
        self.assertIn("1.0.0", r.stdout)
        self.assertIn("LEVEL=major", r.stdout)

    def test_0x_inferred_minor_is_not_overridden(self):
        self.seed("0.1.0")
        self.env["NEXT_VER"] = "0.2.0"
        r = self.make("kit_release_dry")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls(), ["next", "release --dry-run"])
        self.assertNotIn("minor instead", r.stdout)

    def test_0x_inferred_patch_is_not_overridden(self):
        self.seed("0.1.0")
        self.env["NEXT_VER"] = "0.1.1"
        r = self.make("kit_release_dry")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls(), ["next", "release --dry-run"])
        self.assertNotIn("minor instead", r.stdout)

    def test_1x_inferred_major_is_not_overridden(self):
        self.seed("1.0.0")
        self.env["NEXT_VER"] = "2.0.0"
        r = self.make("kit_release_dry")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls(), ["release --dry-run"])  # already 1.x — the tool is not asked
        self.assertNotIn("minor instead", r.stdout)

    def test_explicit_level_passes_through_untouched_on_0x(self):
        self.seed("0.1.0")
        r = self.make("kit_release_dry", "LEVEL=major")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls(), ["release --dry-run major"])  # LEVEL given — not asked, no override
        self.assertNotIn("minor instead", r.stdout)

    def test_the_real_target_cuts_a_minor_too(self):
        self.seed("0.1.0")
        self.env["NEXT_VER"] = "1.0.0"
        r = self.make("kit_release")
        self.assertEqual(self.calls(), ["next", "release minor"], r.stdout + r.stderr)
        self.assertIn("cutting a minor instead", r.stdout)

    def test_a_tool_that_cannot_name_the_next_version_cuts_nothing(self):
        for target in ("kit_release", "kit_release_dry"):
            for fail, ver in (("nothing to release since v0.1.0", ""), ("", "not a version")):
                with self.subTest(target=target, fail=fail, ver=ver):
                    if self.origin.exists():
                        shutil.rmtree(self.tmp / "seed"), shutil.rmtree(self.origin), shutil.rmtree(self.ws / ".claude")
                    self.call_log.unlink(missing_ok=True)
                    self.seed("0.1.0")
                    self.env["NEXT_FAIL"], self.env["NEXT_VER"] = fail, ver
                    r = self.make(target)
                    self.assertEqual(r.returncode, 2, r.stdout + r.stderr)  # make's own exit for a failed recipe
                    self.assertEqual(self.calls(), ["next"])  # `release` never ran
                    self.assertIn("nothing cut", r.stdout)
                    self.assertIn(fail or ver, r.stdout)  # the tool's own words reach the reader
                    self.assertIn("LEVEL=", r.stdout)
                    self.assertFalse((self.ws / ".worktrees" / "kit_release-run").exists(), "worktree left behind")


if __name__ == "__main__":
    unittest.main()
