"""ci_evidence.py — the hosted CI run at one exact commit as gate evidence (`check`, against a stub `gh`), whether a
moved head only took conflict-free merges of its base (`merge-only`, on a throw-away git repository), and the rule
text that points the verifier, the builder and the assignment template at them (#831).
Run: make -C .claude/context-db test T=test_ci_evidence."""
from __future__ import annotations
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BIN = Path(__file__).resolve().parents[1] / "bin"
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ci_evidence as ce  # noqa: E402
from tests import hermetic_env  # noqa: E402
from tests.fakes.gh_stub import write_gh_stub  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40
REPO = "octo/kit"


def run_(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(BIN / "ci_evidence.py"), *args], capture_output=True, text=True,
                          env=env)


class Check(unittest.TestCase):
    """One stub `gh` per case: each state of the newest run at the sha prints its own line and exit code."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.bin, self.log = self.tmp / "bin", self.tmp / "gh.log"

    def tearDown(self):
        self._td.cleanup()

    def check(self, reply, *extra: str) -> subprocess.CompletedProcess:
        write_gh_stub(self.bin, {"run list": reply}, self.log)
        env = {**os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
               "CONTEXT_ROOT": str(self.tmp / "nostore")}
        return run_("check", "--repo", REPO, "--sha", SHA, "--workflow", "ci", *extra, env=env)

    @staticmethod
    def runs(*rows: dict) -> str:
        return json.dumps(list(rows))

    def test_a_completed_successful_run_at_the_sha_passes(self):
        p = self.check(self.runs({"databaseId": 7, "status": "completed", "conclusion": "success", "headSha": SHA,
                                  "createdAt": "2026-12-03T10:00:00Z", "event": "pull_request",
                                  "headBranch": "feat/x"}))
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (0, f"CI: pass ci run 7 at {SHA} (event pull_request, branch feat/x)"), p.stderr)
        call = self.log.read_text(encoding="utf-8")
        self.assertIn(f"--commit {SHA}", call)
        self.assertIn("--workflow ci", call)

    def test_a_run_list_cut_at_the_limit_is_an_error_never_a_pass(self):
        rows = [{"databaseId": i, "status": "completed", "conclusion": "success", "headSha": SHA,
                 "event": "pull_request"} for i in range(ce.RUN_LIMIT)]
        p = self.check(self.runs(*rows))
        self.assertEqual((p.returncode, p.stdout.strip()), (7, f"CI: error — run list truncated at {ce.RUN_LIMIT}"))

    def test_a_pending_run_is_not_a_pass(self):
        p = self.check(self.runs({"databaseId": 8, "status": "in_progress", "conclusion": "", "headSha": SHA}))
        self.assertEqual((p.returncode, p.stdout.strip()), (3, f"CI: pending ci run 8 at {SHA} (in_progress)"))

    def test_a_failed_run_is_not_a_pass(self):
        p = self.check(self.runs({"databaseId": 9, "status": "completed", "conclusion": "failure", "headSha": SHA}))
        self.assertEqual((p.returncode, p.stdout.strip()), (1, f"CI: failed ci run 9 at {SHA} (failure)"))

    def test_no_run_is_not_a_pass(self):
        p = self.check("[]")
        self.assertEqual((p.returncode, p.stdout.strip()), (4, f"CI: no run of ci at {SHA}"))

    def test_a_run_on_another_sha_is_not_a_pass(self):
        p = self.check(self.runs({"databaseId": 10, "status": "completed", "conclusion": "success",
                                  "headSha": OTHER}))
        self.assertEqual(p.returncode, 5)
        self.assertEqual(p.stdout.strip(), f"CI: other sha — run 10 of ci is at {OTHER}, not {SHA}")

    @staticmethod
    def run_at(rid: int, conclusion: str, status: str = "completed", when: str = "2026-12-03T10:00:00Z",
               event: str = "pull_request") -> dict:
        return {"databaseId": rid, "status": status, "conclusion": conclusion, "headSha": SHA, "createdAt": when,
                "event": event, "headBranch": "feat/x"}

    def test_an_older_failure_beside_a_newer_success_is_failed(self):
        p = self.check(self.runs(self.run_at(1, "failure", when="2026-12-03T09:00:00Z"),
                                 self.run_at(2, "success", when="2026-12-03T11:00:00Z")))
        self.assertEqual((p.returncode, p.stdout.strip()), (1, f"CI: failed ci run 1 at {SHA} (failure)"))

    def test_a_cancelled_run_beside_a_success_passes(self):
        p = self.check(self.runs(self.run_at(1, "cancelled"), self.run_at(2, "success")))
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertTrue(p.stdout.startswith("CI: pass ci run 2 "), p.stdout)

    def test_only_cancelled_or_skipped_runs_are_no_run(self):
        p = self.check(self.runs(self.run_at(1, "cancelled"), self.run_at(2, "skipped")))
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (4, f"CI: no run of ci at {SHA} that counts (1 cancelled, 1 skipped)"))

    def test_a_pending_run_beside_a_success_is_pending(self):
        p = self.check(self.runs(self.run_at(1, "success"), self.run_at(2, "", status="queued")))
        self.assertEqual((p.returncode, p.stdout.strip()), (3, f"CI: pending ci run 2 at {SHA} (queued)"))

    def test_event_filters_the_runs_and_is_passed_to_gh(self):
        reply = self.runs(self.run_at(1, "failure", event="push"), self.run_at(2, "success"))
        p = self.check(reply, "--event", "pull_request")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("--event pull_request", self.log.read_text(encoding="utf-8"))
        p = self.check(reply, "--event", "push")
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertEqual(self.check(reply, "--event", "Bad Event").returncode, 2)

    def test_a_missing_workflow_is_not_available(self):
        p = self.check((1, "", "could not find any workflows named ci\n"))
        self.assertEqual(p.returncode, 6)
        self.assertTrue(p.stdout.startswith("CI: not available — "), p.stdout)

    def test_another_gh_failure_is_an_error(self):
        p = self.check((4, "", "HTTP 401: Bad credentials\n"))
        self.assertEqual(p.returncode, 7)
        self.assertEqual(p.stdout.strip(), "CI: error — gh exit 4: HTTP 401: Bad credentials")

    def test_output_that_is_no_run_list_is_an_error(self):
        p = self.check("not json")
        self.assertEqual(p.returncode, 7)
        self.assertTrue(p.stdout.startswith("CI: error — "), p.stdout)

    def test_no_gh_on_path_is_not_available(self):
        with mock.patch.object(ce.subprocess, "run", side_effect=FileNotFoundError("gh")):
            self.assertEqual(ce.check(REPO, SHA, "ci")[0], ce.EXIT_NA)

    def test_a_short_sha_is_refused(self):
        p = run_("check", "--repo", REPO, "--sha", "abc1234", "--workflow", "ci")
        self.assertEqual((p.returncode, p.stdout), (2, ""))
        self.assertIn("full commit sha", p.stderr)

    def test_a_bad_repo_or_workflow_value_is_refused(self):
        self.assertEqual(run_("check", "--repo", "kit", "--sha", SHA, "--workflow", "ci").returncode, 2)
        self.assertEqual(run_("check", "--repo", REPO, "--sha", SHA, "--workflow", " ").returncode, 2)

    def test_the_workflow_comes_from_config_and_a_bad_value_is_refused(self):
        with mock.patch.object(ce.profile, "get", return_value="build"):
            self.assertEqual(ce.workflow_name(None), "build")
        with mock.patch.object(ce.profile, "get", return_value=None):
            self.assertEqual(ce.workflow_name(None), "ci")
        for bad in (3, "", ["ci"]):
            with mock.patch.object(ce.profile, "get", return_value=bad):
                with self.assertRaises(ce.UsageError):
                    ce.workflow_name(None)


def git_at_least(major: int, minor: int) -> bool:
    try:
        return ce.git_version() >= (major, minor)
    except ce.GitError:
        return False


@unittest.skipUnless(git_at_least(2, 38), "merge-only needs git 2.38+ (`merge-tree --write-tree`)")
class MergeOnly(unittest.TestCase):
    """A throw-away repository: `main` and a feature branch, a read head, then merges of main into the branch."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.repo = str(Path(self._td.name).resolve() / "r")
        self.env = hermetic_env(Path(self._td.name).resolve())
        os.makedirs(self.repo)
        self.git("init", "-q", "-b", "main")
        self.commit("a.txt", "one\n", "base")
        self.git("checkout", "-q", "-b", "feat")
        self.commit("b.txt", "feature\n", "feature")
        self.read = self.head()
        self.git("checkout", "-q", "main")
        self.commit("c.txt", "main moved\n", "main moves")
        self.git("checkout", "-q", "feat")

    def tearDown(self):
        self._td.cleanup()

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", self.repo, *args], env=self.env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, name: str, text: str, msg: str) -> None:
        (Path(self.repo) / name).write_text(text, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", msg)

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def merge_only(self, to: str, frm: str | None = None) -> subprocess.CompletedProcess:
        return run_("merge-only", "--repo-dir", self.repo, "--from", frm or self.read, "--to", to, "--base", "main",
                    env=self.env)

    def test_a_conflict_free_merge_of_the_base_passes(self):
        self.git("merge", "-q", "--no-edit", "main")
        p = self.merge_only(self.head())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(p.stdout.startswith("MERGE-ONLY: yes — 1 merge of main"), p.stdout)

    def test_the_same_head_passes(self):
        self.assertEqual(self.merge_only(self.read).returncode, 0)

    def test_a_merge_commit_that_carries_a_hand_edit_is_refused(self):
        self.git("merge", "-q", "--no-commit", "main")
        (Path(self.repo) / "b.txt").write_text("feature, edited in the merge\n", encoding="utf-8")
        self.git("add", "b.txt")
        self.git("commit", "-q", "--no-edit")
        p = self.merge_only(self.head())
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("a hand edit", p.stdout)

    def test_a_range_that_holds_a_non_merge_commit_is_refused(self):
        self.git("merge", "-q", "--no-edit", "main")
        self.commit("b.txt", "feature, changed after the read\n", "a fix")
        p = self.merge_only(self.head())
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("is not a merge", p.stdout)

    def test_a_merge_of_another_branch_is_refused(self):
        self.git("checkout", "-q", "-b", "side", self.read)
        self.commit("d.txt", "side\n", "side")
        self.git("checkout", "-q", "feat")
        self.git("merge", "-q", "--no-ff", "--no-edit", "side")
        p = self.merge_only(self.head())
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("not in main", p.stdout)

    def test_a_read_head_off_the_chain_is_refused(self):
        p = self.merge_only(self.read, frm=self.git("rev-parse", "main"))
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_a_hand_resolved_conflict_is_refused(self):
        self.git("checkout", "-q", "main")
        self.commit("b.txt", "main's b\n", "main touches b")
        self.git("checkout", "-q", "feat")
        subprocess.run(["git", "-C", self.repo, "merge", "-q", "--no-edit", "main"], env=self.env, capture_output=True)
        (Path(self.repo) / "b.txt").write_text("resolved by hand\n", encoding="utf-8")
        self.git("add", "b.txt")
        self.git("commit", "-q", "--no-edit")
        p = self.merge_only(self.head())
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("resolves a conflict by hand", p.stdout)

    def test_an_octopus_merge_is_refused(self):
        self.git("checkout", "-q", "-b", "side", "main~1")  # beside main, not on it: git keeps all three parents
        self.commit("d.txt", "side\n", "side")
        self.git("checkout", "-q", "feat")
        self.git("merge", "-q", "--no-edit", "main", "side")
        p = self.merge_only(self.head())
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("a merge of 3 parents", p.stdout)

    def test_a_directory_that_is_no_repository_is_a_bad_call(self):
        with tempfile.TemporaryDirectory() as td:
            p = run_("merge-only", "--repo-dir", td, "--from", "a", "--to", "b", "--base", "main", env=self.env)
            self.assertEqual((p.returncode, p.stdout), (2, ""))
            self.assertIn("not a git repository", p.stderr)

    def test_an_old_git_is_refused_with_its_own_line(self):
        with mock.patch.object(ce, "git_version", return_value=(2, 37)):
            with self.assertRaises(ce.GitError) as e:
                ce.merge_only(self.repo, self.read, self.read, "main")
        self.assertIn("older than 2.38", str(e.exception))

    def test_a_ref_that_does_not_resolve_is_a_bad_call(self):
        p = self.merge_only(self.read, frm="nope")
        self.assertEqual((p.returncode, p.stdout), (2, ""))


class RuleText(unittest.TestCase):
    """The rules that send the CI-command id to the hosted run: the verifier in both phases with the local run as the
    fallback, and the builder and assignment template with the full local run for the first READY and the hosted
    pass for a fix round."""

    @staticmethod
    def text(rel: str) -> str:
        return " ".join((ROOT / rel).read_text(encoding="utf-8").split())

    def test_the_verifier_takes_the_hosted_run_for_the_ci_command_id_in_both_phases(self):
        t = self.text("agents/verifier.md")
        for needle in ("swarm.ci_command", "ci_evidence.py check", "at `phase=read` the PR head `HEAD`",
                       "at `phase=merged` the merge commit on the default branch", "--skip DW-<n>",
                       "exit 1 is `FAIL DW-<n>` with the `CI: failed` line as evidence, never the local run",
                       "the other exits (4 after the window, 5, 6, 7): the fallback is the local run",
                       "The worker's line is never this evidence",
                       "a local command that cannot run in this repo is `FAIL DW-<n>` with the line "
                       "`NEEDS swarm.ci_command <owner/repo>` as its evidence, not a bare `NEEDS`"):
            self.assertIn(needle, t)

    def test_the_builder_and_the_template_state_the_fix_round_rule(self):
        for rel in ("agents/builder.md", "context-db/_templates/assignment.md"):
            t = self.text(rel)
            with self.subTest(rel=rel):
                self.assertIn("full local run", t)
                self.assertIn("First `READY`" if rel.startswith("agents") else "First `READY`: no PR exists yet", t)
                self.assertIn("test files you touched", t)
                self.assertIn("ci_evidence.py check", t)
                self.assertIn("send `READY` only on `CI: pass` at exactly that sha", t.replace("Send", "send"))
                self.assertIn("`NEEDS swarm.ci_command <owner/repo>` instead of `READY`", t)

    def test_the_ci_keys_are_machine_wide_and_a_command_that_cannot_run_is_never_a_pass(self):
        t = self.text("docs/swarm.md")
        for needle in ("Both keys are machine-wide today", "never a pass and never a silent skip",
                       "the worker sends `NEEDS swarm.ci_command <owner/repo>` instead of `READY`",
                       "the verifier returns `FAIL` for the CI id with that line", "the orchestrator does not ready"):
            with self.subTest(needle=needle):
                self.assertIn(needle, t)

    def test_the_carry_over_names_both_conditions_wherever_it_stands(self):
        both = {
            "skills/swarm-run/SKILL.md": ["keeps its `phase=read` pass only on two conditions, both: `ci_evidence.py "
                                          "merge-only` exits 0 against the read head AND `ci_evidence.py check` exits 0 "
                                          "at the new head", "--carry-read", "moves the READY head in force to the new head"],
            "skills/swarm-run/reference/integrate.md": [
                "keeps that read on two conditions, both:", "exits 0 AND `ci_evidence.py check … --event pull_request` exits 0 at the new head",
                "Either condition missing", "--carry-read --note", "The ledger's `ready_head` moves to the new head"],
            "docs/swarm.md": [
                "A merge-only head keeps its read, on two conditions, both.",
                "AND `ci_evidence.py check … --event pull_request` exits 0 at the new head: hosted CI is read again there",
                "merge-only against it AND where `ci_evidence.py check … --event pull_request` passes, both",
                "--carry-read", "moves the ledger's `ready_head` to the new head", "writes a `carry` log line",
                "From then on the pinned head IS the new head: `status ready-to-merge --head`, `pr-merge.sh`'s sha and "
                "the verifier's `HEAD` at `phase=merged` all take it", "This is the one exception to",
                "pinned to the READY head in force (the ledger's `ready_head`; after a carry-over the new head, "
                "§ Hosted CI as evidence, rule 2)"],
            "agents/verifier.md": ["`HEAD` is the ledger's READY head in force (the carried head after a carry-over)"],
        }
        for rel, needles in both.items():
            t = self.text(rel)
            for needle in needles:
                with self.subTest(rel=rel, needle=needle):
                    self.assertIn(needle, t)

    def test_the_fallback_is_stated_once_as_an_exit_table(self):
        t = self.text("docs/swarm.md")
        for row in ("| 1 | `CI: failed …` | fixes the head; the local run is never a way around a failed hosted run |",
                    "| 3 | `CI: pending …` | waits, and checks again |",
                    "| 4 | `CI: no run …` | waits up to 10 minutes after the push, then runs the local command |",
                    "| 5, 6, 7 | other sha, not available, error | runs the local command at once |"):
            self.assertIn(row, t)
        for rel in ("agents/builder.md", "agents/verifier.md", "context-db/_templates/assignment.md",
                    "skills/swarm-run/reference/integrate.md"):
            with self.subTest(rel=rel):
                t = self.text(rel)
                self.assertIn("Hosted CI as evidence", t)
                for drift in ("no run after 10", "up to 10 minutes", "exit 4, 5, 6 or 7"):  # the window lives in the table
                    self.assertFalse(drift in t, f"{rel} restates the fallback: {drift!r}")


if __name__ == "__main__":
    unittest.main()
