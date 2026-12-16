"""review_gate.py / review_evidence.py: the tier-0 gate and the tier-1 evidence, on a throw-away git repo — leak
shapes on added lines only (a pre-existing leak is not a finding, the allow-list holds), the version rule (#906)
for changed, new, renamed and removed units and release PRs, two branches on one skill merging cleanly, README
edits not counting, the pre-flags (swallowed errors, vocabulary in a unit without the capability), rules read from
the base. Fact-shaped literals are assembled at run time. Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = HERE.parent / "bin"
KIT = HERE.parents[1]
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(HERE.parent))
import review_evidence as evidence  # noqa: E402
import review_gate as gate  # noqa: E402
from tests import hermetic_env  # noqa: E402

LEAK = "C0" + "AB12CD3EF"  # Slack-shaped, assembled
TOKEN = "ghp_" + "A" * 24
TODAY = datetime.now(timezone.utc).date().isoformat()  # release_units' default: UTC, the gate's clock
MAIL = "someone@" + "corp-example" + ".io"
UNIT = """---
name: demo
description: A demo skill. Use when asked to demo. Not for anything else.
metadata:
  version: "{v}"
  updated: "{u}"
  reviewed: "2026-09-01"
{req}---

# Demo

1. Do the thing.
{body}
"""


def sh(cwd: Path, *args: str) -> str:
    # env=hermetic_env(cwd): every fixture repo commits against its own throw-away HOME, never the host's real
    # one, so a host's own commit.gpgsign / gpg.format can never fail this suite.
    r = subprocess.run(args, cwd=cwd, env=hermetic_env(cwd), capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"{args}: {r.stderr}")
    return r.stdout


class Repo:
    """A tiny kit-shaped repo: main with one unit, a branch with the change under test."""

    def __init__(self, tmp: str):
        self.root = Path(tmp) / "kit"
        self.root.mkdir()
        sh(self.root, "git", "init", "-q", "-b", "main")
        sh(self.root, "git", "config", "user.email", "t@example.com")
        sh(self.root, "git", "config", "user.name", "t")
        self.write("skills/demo/SKILL.md", UNIT.format(v="1", u="2026-09-01", req="", body=""))
        self.write("skills/demo/README.md", "# demo\n")
        self.write("skills/kit-health/allow.txt", "docs/allowed.md:" + LEAK + "$\n")  # assembled: no scanner reads this file as a leak
        self.write("docs/REVIEW.md", "# Rules v1\n")
        self.write("agents/tri.md", "---\nname: tri\ndescription: x\nmetadata:\n  version: \"2\"\n  updated: \"2026-09-01\"\n  reviewed: \"2026-09-01\"\n---\nbody\n")
        self.commit("base")
        sh(self.root, "git", "checkout", "-q", "-b", "pr")

    def write(self, rel: str, text: str) -> None:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def rm(self, rel: str) -> None:
        (self.root / rel).unlink()

    def commit(self, msg: str) -> None:
        sh(self.root, "git", "add", "-A")
        sh(self.root, "git", "commit", "-q", "-m", msg, "--allow-empty")

    def gate(self, skip_bump: bool = False) -> list[str]:
        return gate.run("main", "HEAD", skip_bump=skip_bump, cwd=self.root)[0]

    def ev(self) -> dict:
        return evidence.build("main", "HEAD", cwd=self.root)


class GateFromBase(unittest.TestCase):
    """#129: the PR under review cannot widen the allow-list that judges it; the diff is read NUL-separated."""

    def test_an_allow_line_added_by_the_pr_does_not_excuse_its_own_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("skills/kit-health/allow.txt", "docs/allowed.md:" + LEAK + "$\ndocs/sneak.md:.*\n")
            r.write("docs/sneak.md", f"token {TOKEN}\n")
            r.commit("widen the list and leak")
            f = r.gate(skip_bump=True)
            self.assertTrue(any(x.startswith("[STOP] docs/sneak.md:1 — GitHub token") for x in f), f)

    def test_the_base_allow_list_still_applies(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("docs/allowed.md", f"ok {LEAK}\n")
            r.commit("allowed by the base list")
            self.assertEqual(r.gate(skip_bump=True), [])

    def test_quoted_renamed_and_binary_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("docs/n\u00e4me \"q\".md", f"token {TOKEN}\n")           # core.quotePath would quote this
            r.write("docs/old.md", "line one\nline two\nline three\nline four\n")
            r.commit("seed")
            sh(r.root, "git", "update-ref", "refs/heads/main", "HEAD")        # the seed is base now
            sh(r.root, "git", "mv", "docs/old.md", "docs/new.md")
            r.write("docs/new.md", "line one\nline two\nline three\nline four\n" + f"mail {MAIL}\n")
            r.write("docs/blob.bin", "")
            (r.root / "docs/blob.bin").write_bytes(b"\x00\x01" + TOKEN.encode() + b"\x00")
            r.write("docs/\u00fcber.md", f"sub {MAIL.replace('@', '+tag@')}\n")
            r.commit("rename + binary + non-ascii")
            files = gate.changed_files("main", "HEAD", r.root)
            self.assertEqual(files.get("docs/new.md"), "R", files)
            self.assertIn("docs/\u00fcber.md", files)
            self.assertEqual(gate.binary_files("main", "HEAD", r.root), {"docs/blob.bin"})
            f = r.gate(skip_bump=True)
            self.assertTrue(any(x.startswith("[STOP] docs/new.md:5 — e-mail address") for x in f), f)
            self.assertTrue(any(x.startswith("[STOP] docs/\u00fcber.md:1 — e-mail address") for x in f), f)
            self.assertFalse(any("blob.bin" in x for x in f), f)


class Leaks(unittest.TestCase):
    def test_added_line_with_a_shape_is_a_stop_with_path_line_and_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            home = "/home/" + "somebody" + "/x"  # assembled: the gate scans this file's own added lines in CI
            r.write("docs/note.md", f"# note\n\nchannel {LEAK}\nmail {MAIL}\ntoken {TOKEN}\nhome {home}\nok /home/<user>/x ok ~/x ok /home/user/x\n")
            r.commit("leaky")
            f = r.gate(skip_bump=True)
            self.assertEqual(len(f), 4, f)
            self.assertTrue(f[0].startswith("[STOP] docs/note.md:3 — Slack channel/DM id"), f[0])
            self.assertIn("e-mail address", f[1]); self.assertIn("docs/note.md:4", f[1])
            self.assertIn("GitHub token", f[2])
            self.assertIn("home path", f[3]); self.assertIn("docs/note.md:6", f[3])
            self.assertTrue(all(fx.endswith("(REVIEW.md § 2.1)") for fx in f))

    def test_real_number_behind_a_placeholder_prefix_is_a_stop(self):
        # #92: `KEY-` is exempt from the ticket-key shape; a non-canonical number behind it is still a finding
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("docs/note.md", "# note\n\nsee KEY-" + "9876 and key-" + "9876-foo\nok KEY-123 key-123-<slug>\n")
            r.commit("placeholder")
            f = r.gate(skip_bump=True)
            self.assertEqual(len(f), 2, f)  # both values on line 3 (every match is checked); the canonical line is clean
            self.assertTrue(all("docs/note.md:3" in x for x in f), f); self.assertIn("placeholder prefix", f[0])

    def test_pre_existing_leak_deleted_file_and_allow_list_are_not_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            sh(r.root, "git", "checkout", "-q", "main")
            r.write("docs/old.md", f"channel {LEAK}\n")  # a leak already on main
            r.write("docs/gone.md", f"channel {LEAK}\n")
            r.commit("main has a leak")
            sh(r.root, "git", "checkout", "-q", "pr"); sh(r.root, "git", "merge", "-q", "main")
            r.write("docs/old.md", f"channel {LEAK}\nnew harmless line\n")  # touched, but the leak line is not added
            r.rm("docs/gone.md")
            r.write("docs/allowed.md", f"allowed {LEAK}\n")  # allow-listed exact match
            r.write("skills/demo/SKILL.md", UNIT.format(v="1", u="2026-09-01", req="", body=f"requires: {LEAK} is a declaration line\n"))
            r.commit("touch")
            self.assertEqual(r.gate(skip_bump=True), [])

    def test_example_mail_and_placeholder_home_are_fine(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("docs/n.md", "you@example.com and 1234+bot@users.noreply.github.com and git@github.com:o/r.git and /home/$USER and /Users/<you>/x and /home/runner/work\n")
            r.commit("fine")
            self.assertEqual(r.gate(skip_bump=True), [])


class Tree(unittest.TestCase):
    def test_tree_scans_every_file_not_only_the_diff(self):
        # #95: a leak already on main is invisible to the diff scan but not to --tree; the allow-list still applies
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            sh(r.root, "git", "checkout", "-q", "main")
            r.write("docs/old.md", f"# old\n\nchannel {LEAK}\n")
            r.write("docs/allowed.md", f"allowed {LEAK}\n")
            r.write("docs/fine.md", "mail t@example.invalid and u@host.test.\n")  # an RFC 2606 reserved TLD is no address
            r.write("docs/sub.md", "mail " + "x@mail.test" + ".acmecorp.com\n")  # ...but only as the LAST label
            r.commit("main has a leak")
            self.assertEqual(gate.run("main", "HEAD", skip_bump=True, cwd=r.root)[0], [])
            f, n = gate.tree_findings("HEAD", cwd=r.root)
            self.assertEqual(len(f), 2, f)
            self.assertTrue(f[0].startswith("[STOP] docs/old.md:3 — Slack channel/DM id"), f[0])
            self.assertTrue(f[1].startswith("[STOP] docs/sub.md:1 — e-mail address"), f[1])
            self.assertIn("in the tree", f[0])
            self.assertGreater(n, 3)

    def test_tree_cli_exit_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(gate.main(["--tree", "--repo", str(r.root)]), 0)
            self.assertIn("review-gate --tree: OK", out.getvalue())
            r.write("docs/old.md", f"channel {LEAK}\n"); r.commit("leak")
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(gate.main(["--tree", "--repo", str(r.root)]), 1)
            self.assertIn("review-gate --tree: FAIL", out.getvalue())


def release(r: "Repo", version: str, day: str = TODAY) -> None:
    """What kit_release's `chore(release): X.Y.Z` commit writes: VERSION and a dated CHANGELOG.md heading."""
    r.write("VERSION", version + "\n")
    r.write("CHANGELOG.md", f"# Changelog\n\n## {version} ({day})\n\n- a change\n")


def commit_at(r: "Repo", msg: str, day: str) -> None:
    """Commit everything with author and committer date `day` (noon UTC)."""
    sh(r.root, "git", "add", "-A")
    env = {**hermetic_env(r.root), "GIT_COMMITTER_DATE": f"{day}T12:00:00Z", "GIT_AUTHOR_DATE": f"{day}T12:00:00Z"}
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", msg], cwd=r.root, env=env, check=True)


class Bumps(unittest.TestCase):
    """#906: a PR never touches an existing unit's version lines; the release bumps them."""

    def test_changed_unit_with_its_version_unchanged_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("skills/demo/SKILL.md", UNIT.format(v="1", u="2026-09-01", req="", body="2. Do more.\n"))
            r.write("skills/demo/run.sh", "#!/bin/sh\necho hi\n")
            r.write("agents/tri.md", "---\nname: tri\ndescription: x\nmetadata:\n  version: \"2\"\n  updated: \"2026-09-01\"\n  reviewed: \"2026-09-02\"\n---\nbody 2\n")
            r.commit("behaviour change, no bump")
            self.assertEqual(r.gate(), [])  # `reviewed` is the author's to move; version and updated are not

    def test_a_changed_version_or_updated_line_is_refused_with_the_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("skills/demo/SKILL.md", UNIT.format(v="2", u="2026-09-02", req="", body="2. Do more.\n"))
            r.commit("old-style bump")
            f = r.gate()
            self.assertEqual(len(f), 2, f)
            self.assertTrue(f[0].startswith("[STOP] skills/demo/SKILL.md:5 — the PR changes `metadata.version` '1' → '2'"), f[0])
            self.assertIn('restore the base\'s line `version: "1"`', f[0])
            self.assertTrue(f[1].startswith("[STOP] skills/demo/SKILL.md:6 — the PR changes `metadata.updated` '2026-09-01' → '2026-09-02'"), f[1])
            self.assertTrue(all(fx.endswith("(docs/contributing.md § Versioning)") for fx in f))
            self.assertEqual(r.gate(skip_bump=True), f)  # --skip-bump is accepted and changes nothing
            r.write("skills/demo/SKILL.md", UNIT.format(v="1", u="2026-09-02", req="", body="2. Do more.\n"))
            r.commit("only updated moved")
            self.assertEqual([x.split(" — ")[0] for x in r.gate()], ["[STOP] skills/demo/SKILL.md:6"])
            r.write("skills/demo/SKILL.md", UNIT.format(v="1", u="2026-09-01", req="", body="2. Do more.\n"))
            r.commit("restored from the base")
            self.assertEqual(r.gate(), [])

    def test_readme_only_and_engine_changes_need_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("skills/demo/README.md", "# demo\n\nmore words\n")
            r.write("context-db/bin/x.py", "print(1)\n")
            r.commit("readme + engine")
            self.assertEqual(r.gate(), [])

    def test_new_unit_starts_at_version_1_and_removal_needs_nothing(self):
        def newbie(v: str, u: str) -> str:
            return UNIT.format(v=v, u=u, req="", body="").replace("name: demo", "name: newbie")
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("skills/newbie/SKILL.md", newbie("1", "2026-09-02"))
            r.rm("agents/tri.md")
            r.commit("new + removed")
            self.assertEqual(r.gate(), [])
            for v in ("2", "x"):
                r.write("skills/newbie/SKILL.md", newbie(v, "2026-09-02"))
                r.commit(f"new at {v}")
                f = r.gate()
                self.assertEqual(len(f), 1, f)
                self.assertTrue(f[0].startswith("[STOP] skills/newbie/SKILL.md:5 — a new unit starts at `version: \"1\"`"), f[0])
            r.write("skills/newbie/SKILL.md", newbie("1", ""))
            r.commit("new without a date")
            self.assertTrue(any("a new unit needs `metadata.updated`" in fx for fx in r.gate()), r.gate())

    def test_a_renamed_unit_keeps_its_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            sh(r.root, "git", "mv", "agents/tri.md", "agents/tri2.md")
            r.commit("rename")
            self.assertEqual(r.gate(), [])  # version 2 under the new name is the old unit's, not a new unit's

    def test_cli_exit_status_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("skills/demo/SKILL.md", UNIT.format(v="2", u="2026-09-01", req="", body="2. Do more.\n"))
            r.commit("bumped in a PR")
            p = subprocess.run([sys.executable, str(BIN / "review_gate.py"), "--base", "main"], cwd=r.root, capture_output=True, text=True)
            self.assertEqual(p.returncode, 1)
            self.assertIn("review-gate: FAIL — 1 changed file(s), 1 unit(s) [demo], 1 finding(s)", p.stdout)
            r.write("skills/demo/SKILL.md", UNIT.format(v="1", u="2026-09-01", req="", body="2. Do more.\n"))
            r.commit("restored")
            p = subprocess.run([sys.executable, str(BIN / "review_gate.py"), "--base", "main", "--skip-bump", "--json"], cwd=r.root, capture_output=True, text=True)
            self.assertEqual((p.returncode, json.loads(p.stdout)), (0, []))


class ParallelBranches(unittest.TestCase):
    def test_two_branches_on_one_skills_scripts_pass_the_gate_and_merge_without_a_conflict(self):
        # DW-1: each branch does what the gate asks of it, then both merge; under the per-PR bump rule each had to
        # raise the same `version:` line, and the second merge conflicted on it
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            sh(r.root, "git", "checkout", "-q", "main")
            r.write("skills/demo/a.sh", "#!/bin/sh\necho a\n")
            r.write("skills/demo/b.sh", "#!/bin/sh\necho b\n")
            r.commit("scripts")
            for branch, script in (("one", "a.sh"), ("two", "b.sh")):
                sh(r.root, "git", "checkout", "-q", "-b", branch, "main")
                r.write(f"skills/demo/{script}", f"#!/bin/sh\necho {branch}\n")
                r.commit(f"change {script}")
                self.assertEqual(r.gate(), [], branch)  # nothing more is asked of the branch
            sh(r.root, "git", "checkout", "-q", "main")
            sh(r.root, "git", "merge", "-q", "--no-ff", "-m", "one", "one")
            m = subprocess.run(["git", "merge", "-q", "--no-ff", "-m", "two", "two"], cwd=r.root, env=hermetic_env(r.root),
                               capture_output=True, text=True)
            self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
            self.assertEqual(sh(r.root, "git", "diff", "--name-only", "--diff-filter=U"), "")


class ReleasePr(unittest.TestCase):
    """DW-4 / DW-9: a release PR (VERSION up + its CHANGELOG heading) carries exactly the bumps the gate plans itself
    against the last tag reachable from the base, over every unit the base changed since that tag."""

    def released(self, tmp: str) -> "Repo":
        """main tagged v0.1.0, then a script change to `demo` merged; the release branch cut from there."""
        r = Repo(tmp)
        sh(r.root, "git", "checkout", "-q", "main")
        release(r, "0.1.0"); r.commit("chore(release): 0.1.0")
        sh(r.root, "git", "tag", "v0.1.0")
        r.write("skills/demo/run.sh", "#!/bin/sh\necho hi\n"); r.commit("feat: demo script")
        sh(r.root, "git", "checkout", "-q", "-B", "release/v0.2.0", "main")
        release(r, "0.2.0"); r.commit("chore(release): 0.2.0")
        return r

    def bump(self, r: "Repo", day: str | None = None) -> str:
        import release_units
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(release_units.main(["--repo", str(r.root), *(["--date", day] if day else [])]), 0)
        r.commit("chore(release): bump changed units")
        return out.getvalue()

    def test_a_release_pr_with_the_unit_bumps_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self.released(tmp)
            self.assertIn("bump  skills/demo/SKILL.md  1 → 2", self.bump(r))
            self.assertIn('version: "2"', (r.root / "skills/demo/SKILL.md").read_text())
            self.assertEqual(r.gate(), [])

    def test_a_missing_bump_is_refused_with_the_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self.released(tmp)  # the bump step never ran
            f = r.gate()
            self.assertEqual(len(f), 1, f)
            self.assertIn("release 0.2.0: `demo` changed since v0.1.0 and misses its bump: `metadata.version` is 1, the plan says 2", f[0])
            self.assertIn("re-run `python3 context-db/bin/release_units.py` on the release branch", f[0])

    def test_a_unit_merged_after_the_cut_is_a_missing_bump(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self.released(tmp)
            self.bump(r)
            sh(r.root, "git", "checkout", "-q", "main")
            r.write("agents/tri.md", r.root.joinpath("agents/tri.md").read_text() + "more\n"); r.commit("feat: tri")
            sh(r.root, "git", "checkout", "-q", "release/v0.2.0")
            f = r.gate()  # the squash would carry tri's change into the tagged commit without its bump
            self.assertEqual(len(f), 1, f)
            self.assertIn("agents/tri.md:5 — release 0.2.0: `tri` changed since v0.1.0 and misses its bump", f[0])
            self.assertIn("merge the base in first or cut the release again", f[0])
            sh(r.root, "git", "merge", "-q", "main")
            self.bump(r)  # the fix the message names
            self.assertEqual(r.gate(), [])

    def test_an_extra_or_a_wrong_bump_and_a_content_change_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self.released(tmp)
            r.write("skills/demo/SKILL.md", UNIT.format(v="3", u="2026-12-05", req="", body=""))   # jump
            r.write("agents/tri.md", "---\nname: tri\ndescription: x\nmetadata:\n  version: \"3\"\n  updated: \"2026-09-01\"\n  reviewed: \"2026-09-01\"\n---\nbody\n")  # unchanged since the tag
            r.write("skills/demo/extra.sh", "#!/bin/sh\n")                                          # not a version line
            r.commit("release with bad bumps")
            f = r.gate()
            self.assertEqual(len(f), 3, f)
            self.assertIn("skills/demo/SKILL.md:5 — release 0.2.0: `demo` changed since v0.1.0 and has the wrong version: `metadata.version` is 3, the plan says 2", f[0])
            self.assertIn("agents/tri.md:5 — release 0.2.0: `tri` has no change since v0.1.0, so the plan has no bump", f[1])
            self.assertIn("skills/demo/extra.sh:1 — release 0.2.0: this file is not on the base; a release PR carries "
                          "the planned bumps and nothing else under a unit", f[2])

    def on_main(self, r: "Repo", rel: str, text: str) -> None:
        """Land a change on main after the cut and merge it into the release branch (the base moved on)."""
        sh(r.root, "git", "checkout", "-q", "main")
        r.write(rel, text); r.commit(f"feat: {rel}")
        sh(r.root, "git", "checkout", "-q", "release/v0.2.0")
        sh(r.root, "git", "merge", "-q", "main")

    def assert_refused(self, r: "Repo", *wants: str) -> None:
        f = r.gate()
        self.assertEqual(len(f), len(wants), f)
        for got, want in zip(f, wants):
            self.assertIn(want, got)

    OTHER = "a release PR carries the planned bumps and nothing else under a unit"

    def test_a_keep_row_unit_must_equal_the_base_even_its_updated_date(self):
        # WARN 1: a unit new since the tag is a keep row; its `updated`, version and body stay the base's
        fresh = "---\nname: fresh\ndescription: x\nmetadata:\n  version: \"1\"\n  updated: \"2026-11-01\"\n---\nbody\n"
        for label, text in (("updated", fresh.replace("2026-11-01", "2026-11-02")),
                            ("version", fresh.replace('"1"', '"2"')),
                            ("body", fresh + "more\n")):
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                r = self.released(tmp)
                self.on_main(r, "agents/fresh.md", fresh)
                self.assertIn("keep  agents/fresh.md  1 (new since the tag)", self.bump(r))
                self.assertEqual(r.gate(), [])
                r.write("agents/fresh.md", text); r.commit(label)
                self.assert_refused(r, f"agents/fresh.md:1 — release 0.2.0: this file differs from the base's; {self.OTHER}")

    def test_a_plan_that_cannot_be_computed_is_refused(self):
        # WARN 2: the plan-failure STOP — a changed unit whose version is not an integer
        with tempfile.TemporaryDirectory() as tmp:
            r = self.released(tmp)
            self.on_main(r, "skills/demo/SKILL.md", UNIT.format(v="x", u="2026-09-01", req="", body=""))
            self.assert_refused(r, "[STOP] VERSION:1 — release 0.2.0: the gate cannot plan the unit bumps — "
                                   "skills/demo/SKILL.md: `metadata.version` is missing or not an integer")

    def test_a_unit_the_release_branch_lacks_is_refused(self):
        # WARN 2: the unit-missing STOP
        with tempfile.TemporaryDirectory() as tmp:
            r = self.released(tmp)
            self.bump(r)
            r.rm("skills/demo/SKILL.md"); r.commit("drop demo")
            self.assert_refused(r, "skills/demo/SKILL.md:1 — release 0.2.0: the base has this unit but the release "
                                   "branch does not; cut the release again from the current base")

    def test_a_bump_rows_updated_must_equal_the_headings_date(self):
        # one source: the heading's date; the unit's old date, another date, a non-date: refused
        for day in ("2026-09-01", "2026-12-01", TODAY + "x"):
            with self.subTest(day), tempfile.TemporaryDirectory() as tmp:
                r = self.released(tmp)
                self.bump(r)
                self.assertEqual(r.gate(), [])
                r.write("skills/demo/SKILL.md", UNIT.format(v="2", u=day, req="", body="")); r.commit(day)
                self.assert_refused(r, f"skills/demo/SKILL.md:6 — release 0.2.0: `metadata.updated` is {day!r}; a "
                                       f"bump sets the release date, {TODAY} (the CHANGELOG.md heading for 0.2.0)")

    def test_the_headings_date_sits_between_the_last_tag_and_tomorrow(self):
        now = datetime.now(timezone.utc)
        old = (now - timedelta(days=10)).date().isoformat()
        far = (now + timedelta(days=3)).date().isoformat()
        for day, want in ((old, f"the heading's date {old} is before the last tag v0.1.0 ({TODAY}); the heading is stale: check the clock of the machine that cut the release"),
                          (far, f"the heading's date {far} is after tomorrow in UTC ({gate.latest_date()}); check the "
                                "clock of the machine that cut the release"),
                          ("", "the heading for 0.2.0 carries no date")):
            with self.subTest(day), tempfile.TemporaryDirectory() as tmp:
                r = self.released(tmp)
                self.bump(r, TODAY)
                r.write("CHANGELOG.md", "# Changelog\n\n## 0.2.0" + (f" ({day})" if day else "") + "\n\n- a change\n")
                r.commit("heading")
                f = r.gate()
                self.assertTrue(any(want in x for x in f), f)

    def test_a_base_that_moves_after_the_cut_does_not_fail_the_release(self):
        # the verifier's repro: cut on day T-1, a docs commit lands on main on day T; the merge ref still passes, and a
        # release cut one day and gated three days later passes too (nothing in the rule moves with main or the clock)
        now = datetime.now(timezone.utc)
        t4, t3, t1 = ((now - timedelta(days=d)).date().isoformat() for d in (4, 3, 1))
        for cut, label in ((t1, "a day later"), (t3, "three days later")):
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                r = Repo(tmp)
                sh(r.root, "git", "checkout", "-q", "main")
                release(r, "0.1.0", t4); commit_at(r, "chore(release): 0.1.0", t4)
                sh(r.root, "git", "tag", "v0.1.0")
                r.write("skills/demo/run.sh", "#!/bin/sh\necho hi\n"); commit_at(r, "feat: demo script", t4)
                sh(r.root, "git", "checkout", "-q", "-B", "release/v0.2.0", "main")
                release(r, "0.2.0", cut); commit_at(r, "chore(release): 0.2.0", cut)
                self.assertIn(f"updated {cut}", self.bump(r))
                sh(r.root, "git", "checkout", "-q", "main")
                r.write("docs/later.md", "a docs change after the cut\n"); r.commit("docs: later")
                sh(r.root, "git", "checkout", "-q", "release/v0.2.0")
                self.assertEqual(r.gate(), [])                       # the PR head against the moved base
                sh(r.root, "git", "checkout", "-q", "main")
                sh(r.root, "git", "merge", "-q", "--no-ff", "-m", "merge ref", "release/v0.2.0")
                self.assertEqual(gate.run("HEAD^1", "HEAD", cwd=r.root)[0], [])  # the merge ref: base = first parent

    def test_a_mode_change_of_the_bumped_unit_file_is_refused(self):
        # the bump row's own file: the right text with an executable bit is still not the planned bump
        with tempfile.TemporaryDirectory() as tmp:
            r = self.released(tmp)
            self.bump(r)
            os.chmod(r.root / "skills/demo/SKILL.md", 0o755); r.commit("chmod")
            self.assert_refused(r, "skills/demo/SKILL.md:1 — release 0.2.0: this file differs from the base's beyond "
                                   "its planned bump; " + self.OTHER)

    def test_version_must_rise_for_a_release(self):
        # a CHANGELOG heading with VERSION unchanged or lowered is no release: the ordinary rule judges it
        for version in ("0.1.0", "0.0.9"):
            with self.subTest(version), tempfile.TemporaryDirectory() as tmp:
                r = Repo(tmp)
                sh(r.root, "git", "checkout", "-q", "main"); release(r, "0.1.0"); r.commit("0.1.0")
                sh(r.root, "git", "checkout", "-q", "pr"); sh(r.root, "git", "merge", "-q", "main")
                r.write("VERSION", version + "\n")
                r.write("CHANGELOG.md", f"# Changelog\n\n## {version} (2026-12-05)\n\n- again\n\n## 0.1.0 (2026-12-05)\n\n- a change\n")
                r.commit("heading")
                self.assertIsNone(gate.release_version("main", "HEAD", r.root))

    def test_any_other_change_under_a_unit_is_refused_naming_the_file(self):
        # NIT 3 / NIT 4 and the attacker's list: a deletion, a rename, a mode change, a frontmatter key besides the
        # bump, a body line shaped like a version line — each passes no release PR
        demo = UNIT.format(v="2", u=TODAY, req="", body="  version: 7\n")
        cases = {
            "delete": (lambda r: r.rm("skills/demo/README.md"),
                       ["skills/demo/README.md:1 — release 0.2.0: this file is gone; "]),
            "rename": (lambda r: sh(r.root, "git", "mv", "skills/demo/run.sh", "skills/demo/go.sh"),
                       ["skills/demo/go.sh:1 — release 0.2.0: this file is not on the base; ",
                        "skills/demo/run.sh:1 — release 0.2.0: this file is gone; "]),
            "mode": (lambda r: os.chmod(r.root / "skills/demo/run.sh", 0o755),
                     ["skills/demo/run.sh:1 — release 0.2.0: this file differs from the base's; "]),
            "frontmatter": (lambda r: r.write("skills/demo/SKILL.md", demo.replace("  reviewed: \"2026-09-01\"", "  reviewed: \"2026-12-01\"")),
                            ["skills/demo/SKILL.md:1 — release 0.2.0: this file differs from the base's beyond its planned bump; "]),
            "body version line": (lambda r: r.write("skills/demo/SKILL.md", demo.replace("  version: 7", "  version: 8")),
                                  ["skills/demo/SKILL.md:1 — release 0.2.0: this file differs from the base's beyond its planned bump; "]),
            "line endings": (lambda r: r.write("skills/demo/SKILL.md", demo.replace("\n", "\r\n")),
                             ["skills/demo/SKILL.md:1 — release 0.2.0: this file differs from the base's beyond its planned bump; "]),
            "agent body": (lambda r: r.write("agents/tri.md", r.root.joinpath("agents/tri.md").read_text() + "more\n"),
                           ["agents/tri.md:1 — release 0.2.0: this file differs from the base's; "]),
        }
        for label, (act, wants) in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                r = self.released(tmp)
                self.on_main(r, "skills/demo/SKILL.md", UNIT.format(v="1", u="2026-09-01", req="", body="  version: 7\n"))
                self.bump(r)
                self.assertEqual(r.root.joinpath("skills/demo/SKILL.md").read_text(), demo)
                self.assertEqual(r.gate(), [])
                act(r)
                sh(r.root, "git", "add", "-A"); sh(r.root, "git", "commit", "-q", "-m", label)
                self.assert_refused(r, *[w + self.OTHER for w in wants])

    def test_no_reachable_tag_is_refused_and_says_why(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            sh(r.root, "git", "checkout", "-q", "main"); release(r, "0.1.0"); r.commit("0.1.0")  # no tag
            sh(r.root, "git", "checkout", "-q", "pr"); sh(r.root, "git", "merge", "-q", "main")
            release(r, "0.2.0"); r.commit("0.2.0")
            f = r.gate()
            self.assertEqual(len(f), 1, f)
            self.assertTrue(f[0].startswith("[STOP] VERSION:1 — release 0.2.0: no `v*` tag is reachable from main"), f[0])

    def test_version_up_without_its_changelog_heading_is_no_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            sh(r.root, "git", "checkout", "-q", "main"); release(r, "0.1.0"); r.commit("0.1.0")
            sh(r.root, "git", "checkout", "-q", "pr"); sh(r.root, "git", "merge", "-q", "main")
            r.write("VERSION", "0.2.0\n")
            r.write("skills/demo/SKILL.md", UNIT.format(v="2", u="2026-09-02", req="", body=""))
            r.commit("VERSION alone")
            self.assertIsNone(gate.release_version("main", "HEAD", r.root))
            self.assertEqual(len(r.gate()), 2)


class Evidence(unittest.TestCase):
    def test_units_requires_preflags_and_rules_from_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            body = "2. Query Jira for the sprint; `gh api x 2>/dev/null || true`.\n3. Post to the tracker.\n"
            r.write("skills/demo/SKILL.md", UNIT.format(v="1", u="2026-09-01", req="  requires: \"slack\"\n", body=body))
            r.write("skills/demo/run.py", "try:\n    x = 1\nexcept Exception: pass\ntry:\n    y = 2\nexcept:\n    y = 0\n")
            r.write("docs/REVIEW.md", "# Rules v2 — the PR tries to rewrite them\n")
            r.commit("pr")
            ev = r.ev()
            self.assertEqual(ev["tier0"], [])
            u = ev["units"][0]
            self.assertEqual((u["name"], u["status"], u["requires_before"], u["requires_after"], u["version"]), ("demo", "changed", [], ["slack"], [1, 1]))
            self.assertIn(("skills/demo/SKILL.md", "2>/dev/null"), {(s["path"], s["match"]) for s in ev["swallowed"]})
            self.assertEqual(sorted(s["match"] for s in ev["swallowed"] if s["path"].endswith("run.py")), ["except Exception: pass", "except:"])
            vocab = {(v["word"], v["system"]) for v in ev["vocabulary"]}
            self.assertIn(("Jira", "jira"), vocab)  # slack is required, Jira is not
            self.assertFalse(any(v["system"] == "slack" for v in ev["vocabulary"]))
            rules, source = evidence.rules_from_base("main", r.root)
            self.assertEqual((rules, source), ("# Rules v1\n", "main:docs/REVIEW.md"))  # the base's copy, not the PR's
            text = evidence.render(ev, source)
            self.assertIn("| `demo` | changed | — | slack | 1 → 1 |", text)
            self.assertIn("PASSED", text)
            self.assertIn("says `Jira` (capability `jira` not in requires)", text)

    def test_passed_line_names_the_rule_of_its_mode(self):
        # an ordinary PR: no version line changed; a release PR: the planned bumps (the gate passes both)
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("skills/demo/run.sh", "#!/bin/sh\n"); r.commit("script")
            text = evidence.render(r.ev(), "x")
            self.assertIn("PASSED: leak shapes", text)
            self.assertIn("no existing unit's `metadata.version` / `updated` changed (the release sets them)", text)
            with redirect_stdout(io.StringIO()):
                self.assertIn("`--skip-bump` was passed: it no longer changes the verdict",
                              evidence.render(evidence.build("main", "HEAD", skip_bump=True, cwd=r.root), "x"))
        with tempfile.TemporaryDirectory() as tmp:
            rp = ReleasePr()
            r = rp.released(tmp)
            rp.bump(r)
            ev = r.ev()
            self.assertEqual(ev["tier0"], [])
            text = evidence.render(ev, "x")
            self.assertIn("release 0.2.0: a release PR carries exactly the planned bumps; a missing, extra or wrong bump, or any other change under a unit, is refused", text)
            self.assertNotIn("no existing unit's `metadata.version`", text)

    def test_tier0_failure_is_shown_as_decided(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("skills/demo/SKILL.md", UNIT.format(v="2", u="2026-09-01", req="", body="2. more\n"))
            r.commit("a PR bumps the version")
            ev = r.ev()
            self.assertEqual(len(ev["tier0"]), 1)  # the changed version line; no CHANGELOG line is required
            self.assertIn("**FAILED** — the PR is red until these are fixed; do not repeat them as findings", evidence.render(ev, "x"))

    def test_cli_writes_evidence_and_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("docs/n.md", "hello\n")
            r.commit("doc")
            out = Path(tmp) / "rv" / "evidence.md"
            p = subprocess.run([sys.executable, str(BIN / "review_evidence.py"), "--base", "main", "--out", str(out)], cwd=r.root, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(out.is_file() and (out.parent / "RULES.md").read_text() == "# Rules v1\n")
            self.assertIn("No skill or agent changed", out.read_text())


class SwallowForms(unittest.TestCase):
    """#145: every swallow spelling the workspace rule names, in every script type the kit ships."""

    def test_each_form_is_flagged_in_hooks_mjs_and_shell(self):
        forms = ["a 2>/dev/null", "b &>/dev/null", "c >/dev/null 2>&1", "d 2>&1 >/dev/null", "e || true", "f || :",
                 "g || echo none"]
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            r.write("hooks/pre-push", "#!/bin/sh\n" + "\n".join(forms) + "\n")
            r.write("skills/pr-open/check.mjs", "run() || true\n")
            r.write("bin/tool", "#!/usr/bin/env python3\ntry:\n    x()\nexcept OSError:\n    pass\nexcept ValueError: pass\n")
            r.write("docs/prose", "no shebang: a 2>/dev/null here is prose\n")
            r.write("hooks/clean", "#!/bin/sh\nx >/dev/null\ny || true_value\n")
            r.write("docs/logo.png", "")
            (r.root / "docs/logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe\x00\x00 2>/dev/null")  # not UTF-8: must not crash
            r.commit("scripts")
            sw = {(s["path"], s["line"]) for s in r.ev()["swallowed"]}
            self.assertEqual({n for pth, n in sw if pth == "hooks/pre-push"}, set(range(2, 2 + len(forms))), sw)
            self.assertIn(("skills/pr-open/check.mjs", 1), sw)
            self.assertIn(("bin/tool", 6), sw)
            self.assertFalse(any(pth in ("docs/prose", "hooks/clean") for pth, _ in sw), sw)


class UpdatedInUtc(unittest.TestCase):
    def test_tomorrow_utc_is_not_the_future_but_the_day_after_is(self):
        from datetime import datetime, timedelta, timezone
        today = datetime.now(timezone.utc).date()
        with tempfile.TemporaryDirectory() as tmp:
            r = Repo(tmp)
            new = lambda d: UNIT.format(v="1", u=d.isoformat(), req="", body="").replace("name: demo", "name: newbie")  # noqa: E731
            r.write("skills/newbie/SKILL.md", new(today + timedelta(days=1)))
            r.commit("a UTC+14 author's today")
            self.assertEqual(r.gate(), [])
            r.write("skills/newbie/SKILL.md", new(today + timedelta(days=2)))
            r.commit("really in the future")
            self.assertTrue(any("in the future" in f for f in r.gate()))


class KitAgrees(unittest.TestCase):
    def test_vocab_map_covers_every_capability_and_the_kit_passes_its_own_gate_shapes(self):
        import kb
        self.assertEqual(set(kb.SYSTEM_VOCAB), set(kb.SYSTEMS))
        for rx, _w in gate.PII_SHAPES:
            gate.re.compile(rx)


if __name__ == "__main__":
    unittest.main()
