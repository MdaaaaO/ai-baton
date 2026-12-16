""".github/scripts/ci-retry.sh and .github/workflows/ci-retry.yml — re-run a `ci` run's failed jobs only when every job
that did not succeed is one GitHub never gave a machine. The script runs for real with a stub `gh` first on PATH
(no network, no token) that answers from trimmed API answers and logs every call, so a test sees whether the re-run
was requested. The job lists are recorded from real `ci` runs (job names and shapes kept; job ids renumbered; fields
cut to the ones the script reads); the run around them — its id, event and conclusion, the annotations, the other
jobs beside them — is composed per case, so a run id names where a job list came from, not that run's whole answer.
Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SCRIPT = KIT / ".github" / "scripts" / "ci-retry.sh"
WORKFLOW = KIT / ".github" / "workflows" / "ci-retry.yml"
REPO = "owner/repo"
WF_ID = 367960403
RERUN = "repos/{repo}/actions/runs/{run}/rerun-failed-jobs"
POST_RERUN = "POST " + RERUN

# `gh api [-X METHOD] PATH`: log the call, answer from the file named after it, or fail like a 404.
GH_STUB = r"""#!/bin/sh
[ "$1" = api ] || exit 2
shift
method=GET path=
while [ $# -gt 0 ]; do
  case "$1" in
    -X|--method) method=$2; shift 2 ;;
    -H|--header) shift 2 ;;
    -*) shift ;;
    *) path=$1; shift ;;
  esac
done
echo "$method $path" >> "$CI_RETRY_STUB/calls.log"
key=$(printf '%s' "$method $path" | tr -c 'A-Za-z0-9._-' '_')
if [ -f "$CI_RETRY_STUB/$key" ]; then cat "$CI_RETRY_STUB/$key"; exit 0; fi
echo "gh: Not Found (HTTP 404)" >&2
exit 1
"""

DROPPED = "The job was not acquired by Runner of type hosted even after multiple attempts"
BY_PUSH = "Canceling since a higher priority waiting request for ci-refs/pull/1/merge exists"
BY_HAND = "The run was canceled by @someone."
EXIT_2 = "Process completed with exit code 2."
M1, M2, M3 = (f"macos {n}/3 (portable.sh, bash/sh/dash parse)" for n in (1, 2, 3))
FSIGN = "forced-signing (hostile ambient git config)"


def job(id_, name, conclusion, runner_id, steps, status="completed"):
    return {"id": id_, "name": name, "status": status, "conclusion": conclusion, "runner_id": runner_id,
            "steps": [{"name": f"step {i}", "conclusion": conclusion} for i in range(steps)]}


# Run 49838472900, attempt 1 (a push to main): `macos 2/3` dropped after 15 minutes, everything else green.
ONE_DROPPED = [
    job(70001, "python-floor (3.9)", "success", 1000027029, 10),
    job(70002, "kit-verify", "success", 1000027032, 21),
    job(70003, "test-isolation", "success", 1000027030, 8),
    job(70004, "install-smoke (plugin)", "success", 1000027034, 6),
    job(70005, "changed-paths", "success", 1000027031, 5),
    job(70006, "install-smoke (clone)", "success", 1000027033, 6),
    job(70007, M1, "success", 1000027043, 9),
    job(70008, FSIGN, "success", 1000027040, 8),
    job(70009, M2, "cancelled", 0, 0),
    job(70010, M3, "success", 1000027044, 7),
]
# Run 49827675465 (a pull request): three jobs whose tests ran and failed, the path-gated legs skipped.
REAL_FAILURE = [
    job(70011, "python-floor (3.9)", "failure", 1000026937, 10),
    job(70012, "test-isolation", "failure", 1000026938, 8),
    job(70013, "kit-verify", "failure", 1000026939, 21),
    job(70014, "install-smoke (clone)", "success", 1000026941, 6),
    job(70015, "changed-paths", "success", 1000026940, 5),
    job(70016, "install-smoke (plugin)", "success", 1000026942, 6),
    job(70017, M2, "skipped", None, 0),
    job(70018, M3, "skipped", None, 0),
    job(70019, FSIGN, "skipped", None, 0),
    job(70020, M1, "skipped", None, 0),
]
# Run 49706000551 (a pull request a newer push superseded): running jobs cancelled with their steps, one queued
# shard cancelled bare — the same shape as a drop, told apart only by its annotation.
BY_NEWER_PUSH = [
    job(70021, "install-smoke (plugin)", "success", 1000026456, 6),
    job(70022, "test-isolation", "cancelled", 1000026457, 8),
    job(70023, "changed-paths", "success", 1000026460, 5),
    job(70024, M2, "cancelled", 0, 0),
]


class CiRetry(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        (bin_ / "gh").write_text(GH_STUB)
        (bin_ / "gh").chmod(0o755)
        self.answers = self.tmp / "answers"
        self.answers.mkdir()
        self.env = {**os.environ, "PATH": f"{bin_}{os.pathsep}{os.environ.get('PATH', '')}",
                    "CI_RETRY_STUB": str(self.answers), "GH_TOKEN": "stub", "REPO": REPO}
        for k in ("RUN_ID", "RUN_ATTEMPT", "CI_RETRY_DRY", "CI_RETRY_MAX_ATTEMPTS"):
            self.env.pop(k, None)

    # --- the recorded answers ---------------------------------------------------------------------------------
    def answer(self, path: str, body, method: str = "GET"):
        text = body if isinstance(body, str) else json.dumps(body)
        (self.answers / re.sub(r"[^A-Za-z0-9._-]", "_", f"{method} {path}")).write_text(text)

    def given(self, run_id, jobs, *, attempt=1, conclusion="failure", status="completed", event="push",
              sha="58fcae537da6e4fa74a858854dcc7f12cb4a27ad", branch="main", notes=None, latest=None):
        """A finished run, the jobs of `attempt`, each bad job's annotations, and a re-run endpoint that accepts."""
        self.run_id, self.attempt = run_id, attempt
        self.answer(f"repos/{REPO}/actions/runs/{run_id}",
                    {"id": run_id, "status": status, "conclusion": conclusion, "run_attempt": latest or attempt,
                     "event": event, "head_sha": sha, "head_branch": branch, "workflow_id": WF_ID})
        if latest:
            self.answer(f"repos/{REPO}/actions/runs/{run_id}/attempts/{attempt}",
                        {"id": run_id, "status": status, "conclusion": conclusion, "run_attempt": attempt,
                         "event": event, "head_sha": sha, "head_branch": branch, "workflow_id": WF_ID})
        self.answer(f"repos/{REPO}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100",
                    {"total_count": len(jobs), "jobs": jobs})
        for j in jobs:
            if j["conclusion"] not in ("success", "skipped"):
                self.answer(f"repos/{REPO}/check-runs/{j['id']}/annotations?per_page=100",
                            [{"annotation_level": "failure", "message": (notes or {}).get(j["id"], DROPPED)}])
        self.answer(RERUN.format(repo=REPO, run=run_id), "", method="POST")

    def pull_request(self, branch, *, newest, open_prs, ref=None):
        self.answer(f"repos/{REPO}/actions/workflows/{WF_ID}/runs?branch={branch.replace('/', '%2F')}&event=pull_request&per_page=1",
                    {"total_count": 3, "workflow_runs": [{"id": newest}]})
        self.answer(f"repos/{REPO}/commits/{self.sha}/pulls",
                    [{"number": n, "state": state, "head": {"ref": ref or branch, "sha": head}} for n, state, head in open_prs])

    # --- running the script -----------------------------------------------------------------------------------
    def decide(self, **env) -> str:
        env = {**self.env, "RUN_ID": str(self.run_id), **{k: str(v) for k, v in env.items()}}
        p = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)  # never a red run, whatever it decided
        lines = p.stdout.strip().splitlines()
        self.assertEqual(len(lines), 1, p.stdout)  # one line says what it did, or why not
        return lines[0]

    def calls(self) -> list[str]:
        log = self.answers / "calls.log"
        return log.read_text().splitlines() if log.exists() else []

    def reran(self) -> bool:
        return POST_RERUN.format(repo=REPO, run=self.run_id) in self.calls()

    def assertNoRerun(self, out: str, why: str, level: str = "notice"):
        self.assertTrue(out.startswith(f"::{level} title=ci-retry::"), out)
        self.assertIn("no re-run", out)
        self.assertIn(why, out)
        self.assertFalse(self.reran(), self.calls())

    # --- DW-2: the decision -----------------------------------------------------------------------------------
    def test_one_dropped_job_is_rerun(self):
        self.given(49838472900, ONE_DROPPED)
        out = self.decide()
        self.assertTrue(self.reran(), self.calls())
        self.assertTrue(out.startswith("::notice title=ci-retry::run 49838472900 attempt 1 — re-ran the failed jobs"), out)
        self.assertIn("attempt 2 of 4", out)
        self.assertIn(M2, out)

    def test_two_dropped_jobs_are_rerun(self):
        jobs = [*ONE_DROPPED[:6], job(70025, M1, "cancelled", 0, 0), *ONE_DROPPED[7:]]
        self.given(49833919402, jobs)
        out = self.decide()
        self.assertTrue(self.reran())
        self.assertIn("2 job(s)", out)

    def test_a_dropped_job_beside_a_really_failed_one_is_not_rerun(self):
        self.given(49833919402, [*ONE_DROPPED, *REAL_FAILURE[:1]])
        self.assertNoRerun(self.decide(), "job 'python-floor (3.9)' concluded failure after it got a machine")

    def test_really_failed_jobs_are_not_rerun(self):
        self.given(49827675465, REAL_FAILURE, event="pull_request", branch="release/v0.18.0")
        self.assertNoRerun(self.decide(), "concluded failure after it got a machine")

    def test_a_run_cancelled_by_a_newer_push_is_not_rerun(self):
        self.given(49706000551, BY_NEWER_PUSH, conclusion="cancelled", event="pull_request", notes={70024: BY_PUSH})
        self.assertNoRerun(self.decide(), "the run concluded cancelled")
        self.assertEqual(len(self.calls()), 1, "a cancelled run needs no more than the run itself")

    def test_a_queued_job_cancelled_by_a_push_or_by_hand_is_not_a_drop(self):
        # the same bare shape as a drop (no steps, no runner) inside a failed run: only the annotation tells
        for note in (BY_PUSH, BY_HAND):
            with self.subTest(note=note):
                self.given(49709670365, ONE_DROPPED, notes={70009: note})
                self.assertNoRerun(self.decide(), "was cancelled before it got a machine, not dropped")

    def test_a_bare_job_with_an_unknown_or_no_annotation_is_a_warning(self):
        # a bare job in a FAILED run that no known cancel explains: an anomaly or GitHub's new wording, never a quiet no
        for body in ([], [{"message": "The job was not picked up by a hosted runner"}]):
            with self.subTest(body=body):
                self.given(49838472900, ONE_DROPPED)
                self.answer(f"repos/{REPO}/check-runs/70009/annotations?per_page=100", body)
                self.assertNoRerun(self.decide(), "unrecognised annotation on job 'macos 2/3", level="warning")

    def test_the_drop_annotation_matches_in_any_case(self):
        self.given(49838472900, ONE_DROPPED, notes={70009: DROPPED.lower()})
        self.decide()
        self.assertTrue(self.reran(), self.calls())

    def test_a_drop_needs_every_part_of_the_bare_shape(self):
        # cancelled AND no steps AND no runner: drop any one and the job ran, whatever its annotation says
        for odd in (job(70009, M2, "cancelled", 0, 3), job(70009, M2, "cancelled", 1000027045, 0),
                    job(70009, M2, "failure", 0, 0)):
            with self.subTest(job=odd):
                self.given(49838472900, [*ONE_DROPPED[:8], odd, ONE_DROPPED[9]])
                self.assertNoRerun(self.decide(), "after it got a machine")

    def test_a_job_not_yet_completed_is_not_rerun(self):
        self.given(49838472900, [*ONE_DROPPED[:8], job(70009, M2, "cancelled", 0, 0, status="in_progress"), ONE_DROPPED[9]])
        self.assertNoRerun(self.decide(), f"job '{M2}' is in_progress")

    def test_a_job_cancelled_while_it_ran_is_not_a_drop(self):
        self.given(49706000551, BY_NEWER_PUSH, notes={70024: BY_PUSH})
        self.assertNoRerun(self.decide(), "job 'test-isolation' concluded cancelled after it got a machine")

    def test_the_fourth_attempt_is_not_rerun(self):
        self.given(49838472900, ONE_DROPPED, attempt=4)
        self.assertNoRerun(self.decide(), "attempt 4 of 4 — the attempts are used up")
        self.assertEqual(len(self.calls()), 1)

    def test_the_third_attempt_is_still_rerun(self):
        self.given(49838472900, ONE_DROPPED, attempt=3)
        self.assertIn("attempt 4 of 4", self.decide())
        self.assertTrue(self.reran())

    def test_an_older_attempt_is_not_rerun_once_a_newer_one_started(self):
        self.given(49838472900, ONE_DROPPED, attempt=1, latest=2, status="completed")
        self.assertNoRerun(self.decide(RUN_ATTEMPT=1), "attempt 2 has started since")

    def test_an_older_attempt_is_judged_by_its_own_answer(self):
        # the latest attempt still runs; the one that finished is judged on its own status and jobs
        self.given(49838472900, ONE_DROPPED, attempt=1, latest=2)
        self.answer(f"repos/{REPO}/actions/runs/49838472900",
                    {"id": 49838472900, "status": "in_progress", "conclusion": None, "run_attempt": 2, "event": "push",
                     "head_sha": "58fcae537da6e4fa74a858854dcc7f12cb4a27ad", "head_branch": "main", "workflow_id": WF_ID})
        self.assertNoRerun(self.decide(RUN_ATTEMPT=1), "attempt 2 has started since")

    def test_a_run_still_going_is_not_rerun(self):
        self.given(49838472900, ONE_DROPPED, status="in_progress", conclusion=None)
        self.assertNoRerun(self.decide(), "the run is in_progress")

    def test_api_errors_warn_and_never_rerun(self):
        run, pr = 49838472900, 49709670365
        push = lambda: self.given(run, ONE_DROPPED)  # noqa: E731
        older = lambda: self.given(run, ONE_DROPPED, attempt=1, latest=2)  # noqa: E731
        cases = {  # every GET the script makes
            "the run": (push, f"repos/{REPO}/actions/runs/{run}"),
            "the attempt": (older, f"repos/{REPO}/actions/runs/{run}/attempts/1"),
            "the jobs": (push, f"repos/{REPO}/actions/runs/{run}/attempts/1/jobs?per_page=100"),
            "the annotations": (push, f"repos/{REPO}/check-runs/70009/annotations?per_page=100"),
            "the branch's runs": (lambda: self.given_pr(newest=pr, open_prs=[(42, "open", self.sha)]),
                                  f"repos/{REPO}/actions/workflows/{WF_ID}/runs?branch=fix%2Fretry-dropped-job&event=pull_request&per_page=1"),
            "the pulls": (lambda: self.given_pr(newest=pr, open_prs=[(42, "open", self.sha)]),
                          f"repos/{REPO}/commits/{self.sha}/pulls"),
        }
        for what, (setup, path) in cases.items():
            for broken in (None, "<html>502 Bad Gateway</html>", "null"):
                with self.subTest(what=what, answer=broken):
                    setup()
                    key = self.answers / re.sub(r"[^A-Za-z0-9._-]", "_", f"GET {path}")
                    if broken is None:
                        key.unlink()
                    else:
                        key.write_text(broken)
                    (self.answers / "calls.log").unlink(missing_ok=True)
                    self.assertNoRerun(self.decide(RUN_ATTEMPT=1), path, level="warning")

    def test_a_page_that_misses_jobs_is_unreadable_not_green(self):
        self.given(49838472900, ONE_DROPPED)
        self.answer(f"repos/{REPO}/actions/runs/49838472900/attempts/1/jobs?per_page=100",
                    {"total_count": 120, "jobs": ONE_DROPPED})
        self.assertNoRerun(self.decide(), "unreadable answer", level="warning")

    def test_a_refused_rerun_is_a_warning_not_a_red_run(self):
        self.given(49838472900, ONE_DROPPED)
        (self.answers / re.sub(r"[^A-Za-z0-9._-]", "_", POST_RERUN.format(repo=REPO, run=49838472900))).unlink()
        out = self.decide()
        self.assertTrue(out.startswith("::warning title=ci-retry::"), out)
        self.assertIn("the re-run request failed", out)

    def test_a_job_name_can_not_start_a_workflow_command(self):
        # job names come from the run's own ci.yml, which a pull request can change
        evil = "x\n::add-mask::secret\r\n::error::forged"
        self.given(49838472900, [*ONE_DROPPED[:8], job(70009, evil, "cancelled", 0, 0)],
                   notes={70009: DROPPED + "\n::warning::forged"})
        out = self.decide()  # decide() asserts a single output line
        self.assertTrue(self.reran())
        self.assertIn("x ::add-mask::secret", out)

    def test_a_dry_run_decides_and_never_reruns(self):
        self.given(49838472900, ONE_DROPPED)
        out = self.decide(CI_RETRY_DRY=1)
        self.assertIn("would re-run the failed jobs (dry run)", out)
        self.assertFalse(self.reran())
        self.assertTrue(all(c.startswith("GET ") for c in self.calls()), self.calls())

    # --- a pull request's run: never cancel the newer one -------------------------------------------------------
    sha = "79f7dc1f83ff294bf7357d774a7c970929f766fc"
    BRANCH = "fix/retry-dropped-job"

    def given_pr(self, **kw):
        self.given(49709670365, ONE_DROPPED, event="pull_request", sha=self.sha, branch=self.BRANCH)
        self.pull_request(self.BRANCH, **kw)

    def test_a_pull_request_run_at_its_head_is_rerun(self):
        self.given_pr(newest=49709670365, open_prs=[(42, "open", self.sha)])
        self.decide()
        self.assertTrue(self.reran(), self.calls())

    def test_a_pull_request_whose_head_moved_on_is_not_rerun(self):
        self.given_pr(newest=49709670365, open_prs=[(42, "open", "d440140dade34c475ff90f8fb40aa5f35f576c9d")])
        self.assertNoRerun(self.decide(), "the head of pull request #42 moved on to d440140")

    def test_an_older_run_of_the_branch_is_not_rerun(self):
        self.given_pr(newest=49710350360, open_prs=[(42, "open", self.sha)])
        self.assertNoRerun(self.decide(), "a newer ci run (49710350360) exists")

    def test_two_open_pull_requests_at_the_head_are_not_rerun(self):
        self.given_pr(newest=49709670365, open_prs=[(42, "open", self.sha), (43, "open", self.sha)])
        self.assertNoRerun(self.decide(), "more than one open pull request")

    def test_an_open_pull_request_of_another_branch_does_not_count(self):
        self.given_pr(newest=49709670365, open_prs=[(44, "open", self.sha)], ref="other/branch")
        self.assertNoRerun(self.decide(), "no open pull request")

    def test_a_closed_pull_request_is_not_rerun(self):
        self.given_pr(newest=49709670365, open_prs=[(42, "closed", self.sha)])
        self.assertNoRerun(self.decide(), "no open pull request")

    def test_the_pull_request_checks_come_last_right_before_the_rerun(self):
        self.given_pr(newest=49709670365, open_prs=[(42, "open", self.sha)])
        self.decide()
        calls = self.calls()
        self.assertTrue(calls[-1].startswith("POST "), calls)
        self.assertIn("/pulls", calls[-2])
        self.assertIn("/runs?branch=", calls[-3])


class CiRetryWorkflow(unittest.TestCase):
    """DW-3: the workflow that holds `actions: write` runs main's copy of the script, checks out nothing, interpolates
    no event text into a shell, holds only the permissions the script uses and runs on GitHub-hosted Linux."""

    TEXT = WORKFLOW.read_text(encoding="utf-8")
    CODE = "\n".join(l for l in TEXT.splitlines() if not l.lstrip().startswith("#"))

    def test_runs_after_ci_completes_and_only_for_a_failed_run(self):
        self.assertRegex(self.CODE, r"on:\n  workflow_run:\n    workflows: \[ci\]\n    types: \[completed\]\n")
        self.assertIn("if: github.event.workflow_run.conclusion == 'failure'", self.CODE)

    def test_checks_out_nothing_and_reads_mains_copy_of_the_script(self):
        self.assertNotIn("actions/checkout", self.CODE)
        self.assertNotIn("uses:", self.CODE)
        self.assertIn("MAIN_SHA: ${{ github.sha }}", self.CODE)
        self.assertIn('"repos/$REPO/contents/.github/scripts/ci-retry.sh?ref=$MAIN_SHA"', self.CODE)
        self.assertIn('bash "$RUNNER_TEMP/ci-retry.sh"', self.CODE)

    def test_the_script_judges_the_ci_run_with_the_workflow_token(self):
        # the run and attempt are the EVENT's (github.run_id / run_attempt would be ci-retry's own)
        env = self.CODE.split("        env:\n", 1)[1].split("        run: |", 1)[0]
        pairs = dict(re.findall(r"^ {10}(\w+): (.+?)(?:  #.*)?$", env, re.M))
        self.assertEqual(pairs, {"GH_TOKEN": "${{ github.token }}", "REPO": "${{ github.repository }}",
                                 "RUN_ID": "${{ github.event.workflow_run.id }}",
                                 "RUN_ATTEMPT": "${{ github.event.workflow_run.run_attempt }}",
                                 "MAIN_SHA": "${{ github.sha }}"})

    def test_a_failed_fetch_is_a_warning_not_a_red_run(self):
        self.assertRegex(self.CODE, r'> "\$RUNNER_TEMP/ci-retry\.sh" \\\n +\|\| \{ echo "::warning title=ci-retry::[^"]*"; exit 0; \}\n')

    def test_no_expression_inside_the_shell(self):
        run = self.CODE.split("run: |\n", 1)[1]
        self.assertNotIn("${{", run)

    def test_holds_only_the_permissions_it_uses(self):
        block = self.CODE.split("\npermissions:\n", 1)[1].split("\n\n", 1)[0]
        perms = dict(re.findall(r"^  ([\w-]+): (\w+)", block, re.M))
        self.assertEqual(perms, {"actions": "write", "checks": "read", "pull-requests": "read", "contents": "read"})
        self.assertEqual(self.CODE.count("permissions:"), 1, "no job widens the workflow's permissions")

    def test_runs_hosted_linux_briefly_one_at_a_time_per_run(self):
        self.assertEqual(re.findall(r"runs-on: (.+)", self.CODE), ["ubuntu-latest"])
        self.assertLessEqual(int(re.search(r"timeout-minutes: (\d+)", self.CODE).group(1)), 10)
        self.assertIn("group: ci-retry-${{ github.event.workflow_run.id }}", self.CODE)
        self.assertIn("cancel-in-progress: false", self.CODE)

    def test_the_script_never_runs_code_it_reads(self):
        script = SCRIPT.read_text(encoding="utf-8")
        for bad in ("git clone", "git checkout", "git fetch", "eval ", "source ", ". ./", "curl ", "contents/"):
            self.assertNotIn(bad, script)


if __name__ == "__main__":
    unittest.main()
