"""#863: which rows `pr-scan.sh` puts inside the first `max_rows` of `queue.json` (the rows the brief shows and
`--mark` records). An unseen row (not surfaced yet, not `done`) is chosen before rows already surfaced, so it never
hides below the cut; the summary counts the unseen rows the cut still hides as `hidden_new`.

Against a stub `gh`: eight direct requests with a `surfaced` ledger row (prio 1) and one team request that is a
re-review (we reviewed an older head: prio 2) that was never surfaced. No network. Stdlib unittest."""
from __future__ import annotations
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.test_pr_scan_brief import GH_STUB, OWNER, REPO, ME, PR_SCAN, direct_entry, pr_json

# the shared stub answers `/reviews` with []; a PR in STUB_REVIEWS_<n> gets that body instead
STUB = GH_STUB.replace(
    "  */reviews\\?per_page=100) printf '[]\\n' ;;",
    '  */reviews\\?per_page=100) num=${path%/reviews*}; num=${num##*/}; var="STUB_REVIEWS_${num}"; printf \'%s\\n\' "${!var:-[]}" ;;')
STUB = STUB.replace("--review-requested=*) printf '[]\\n'; exit 0 ;;",
                    "--review-requested=*) printf '%s\\n' \"${STUB_TEAM_JSON:-[]}\"; exit 0 ;;")
STUB = STUB.replace("if [ \"$1\" = pr ] && [ \"$2\" = list ]; then printf '[]\\n'; exit 0; fi",
                    "if [ \"$1\" = pr ] && [ \"$2\" = list ]; then printf '%s\\n' \"${STUB_SWEEP_JSON:-[]}\"; exit 0; fi")
RE_REVIEW_PR = 109


def sweep_entry(num: int) -> dict:
    """A recent open PR of the sweep repo (the sweep drops anything not updated within `days`)."""
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return {"number": num, "updatedAt": now, "isDraft": False, "author": {"login": "alice", "is_bot": False},
            "headRefOid": f"{num:040d}"}


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class UnseenRowsAreShownFirst(unittest.TestCase):
    SURFACED = tuple(range(101, 109))
    PRS = SURFACED + (RE_REVIEW_PR,)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prscan-rows.")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.assertIn("STUB_REVIEWS_", STUB)
        self.assertIn("STUB_TEAM_JSON", STUB)
        self.assertIn("STUB_SWEEP_JSON", STUB)
        self.bin = self.tmp / "bin"; self.bin.mkdir()
        gh = self.bin / "gh"; gh.write_text(STUB); gh.chmod(0o755)
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"; env_dir.mkdir(parents=True)
        env_dir.joinpath("config.json").write_text(json.dumps(
            {"github": {"org": OWNER, "bots": [], "review_bot": "", "sandbox_token_prefix": ""}}))
        self.state = self.tmp / "ws" / ".context" / "state" / "pr-review"; self.state.mkdir(parents=True)
        self.out = self.tmp / "scanout"

    def config(self, max_rows: int, sweep: bool = False):
        self.state.joinpath("config.json").write_text(json.dumps({
            "sweep_repos": [REPO] if sweep else [], "days": 14, "max_rows": max_rows, "enrich_cap": 40, "deep_lines": 600,
            "auto_approve": {"mode": "off", "bot_authors": []},
            "auto_comment": {"mode": "off", "prios": [1], "max_per_tick": 3}}))

    def surface(self, nums, held=()):
        """A `surfaced` ledger row for each of nums, and a `held` one (a STOP finding: needs the user) for held."""
        lines = [json.dumps({"repo": REPO, "pr": n, "head": f"{n:040d}", "status": "surfaced",
                             "ts": "2026-01-01T00:00:00Z", "src": "direct", "kind": "new", "auto": False})
                 for n in nums]
        lines += [json.dumps({"repo": REPO, "pr": n, "head": f"{n:040d}", "status": "held", "ts": "2026-01-01T00:00:01Z"})
                  for n in held]
        self.state.joinpath("ledger.jsonl").write_text("\n".join(lines) + "\n")

    def run_scan(self, nums, max_rows: int, sweep_nums=(), *args):
        self.config(max_rows, bool(sweep_nums))
        env = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME", "PR_SCAN_OUT")}
        env.update(PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                   PR_SCAN_OUT=str(self.out), WORKSPACE_GITHUB_LOGIN=ME,
                   STUB_DIRECT_JSON=json.dumps([direct_entry(n) for n in nums if n != RE_REVIEW_PR]),
                   STUB_TEAM_JSON=json.dumps([direct_entry(n) for n in nums if n == RE_REVIEW_PR]),
                   STUB_SWEEP_JSON=json.dumps([sweep_entry(n) for n in sweep_nums]))
        for n in sweep_nums:
            env[f"STUB_PR_{n}_JSON"] = json.dumps({**pr_json(n), "updated_at": sweep_entry(n)["updatedAt"]})
        for n in nums:
            env[f"STUB_PR_{n}_JSON"] = json.dumps(pr_json(n))
        # the 9th PR is a team request with our earlier review on another head: a re_review, prio 2
        env[f"STUB_REVIEWS_{RE_REVIEW_PR}"] = json.dumps([{"user": {"login": ME}, "state": "COMMENTED", "body": "",
                                                           "commit_id": "f" * 40, "id": 1}])
        return subprocess.run(["bash", str(PR_SCAN), *(args or ("--quiet",))], env=env, capture_output=True, text=True,
                              timeout=90)

    def ledger(self) -> list:
        p = self.state / "ledger.jsonl"
        return [json.loads(ln) for ln in p.read_text().splitlines() if ln.strip()] if p.exists() else []

    def tick(self, nums, max_rows: int, sweep_nums=()):
        """One `/loop` tick: `--brief --mark`; returns (stdout, summary line)."""
        r = self.run_scan(nums, max_rows, sweep_nums, "--brief", "--mark")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout, next(ln for ln in r.stderr.splitlines() if ln.startswith("summary: "))

    def sweep(self, nums, max_rows: int, sweep_nums=()):
        r = self.run_scan(nums, max_rows, sweep_nums)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        run = (self.out / "latest").resolve()
        return json.loads((run / "queue.json").read_text()), (run / "summary.txt").read_text()

    def test_an_unseen_prio_2_row_is_inside_the_first_max_rows_behind_8_surfaced_prio_1_rows(self):
        # DW-1: fails on origin/main, where the unseen prio 2 row sorts to index 8 of 9 and new=0
        self.surface(self.SURFACED)
        queue, summary = self.sweep(self.PRS, 8)
        first = [r["pr"] for r in queue[:8]]
        self.assertIn(RE_REVIEW_PR, first, first)
        row = next(r for r in queue if r["pr"] == RE_REVIEW_PR)
        self.assertEqual((row["prio"], row["kind"], row["surfaced"]), (2, "re_review", False))
        self.assertEqual([r["prio"] for r in queue[:8]], sorted(r["prio"] for r in queue[:8]))   # re-ranked for display
        self.assertIn(" new=1 ", summary)
        self.assertIn(" hidden_new=0 ", summary)

    def test_more_unseen_rows_than_max_rows_are_counted_as_hidden_new(self):
        queue, summary = self.sweep(self.PRS, 4)   # nothing surfaced: 9 unseen rows, 4 slots
        self.assertIn(" new=4 ", summary)
        self.assertIn(" hidden_new=5 ", summary)
        self.assertTrue(all(not r["surfaced"] for r in queue[:4]))

    def test_surfaced_rows_fill_what_the_unseen_rows_leave(self):
        self.surface(self.SURFACED)
        queue, summary = self.sweep(self.PRS, 3)
        self.assertIn(RE_REVIEW_PR, [r["pr"] for r in queue[:3]])   # the unseen row and 2 surfaced rows
        self.assertEqual(sum(1 for r in queue[:3] if r["surfaced"]), 2)
        self.assertIn(" new=1 hidden_new=0 ", summary)
        self.assertEqual(re.findall(r"hidden_new=(\d+)", summary), ["0"])

    def test_a_surfaced_row_that_needs_the_user_is_not_pushed_off_by_unseen_sweep_rows(self):
        # W1 of the review: max_rows 8, one surfaced held row (needs you), one surfaced direct row, nine unseen
        # sweep rows. Fails on 791fe80, where the 8 shown rows were all unseen sweep rows.
        held, direct, sweepers = 201, 202, tuple(range(211, 220))
        self.surface((held, direct), held=(held,))
        queue, summary = self.sweep((direct,), 8, sweep_nums=(held,) + sweepers)
        first = [r["pr"] for r in queue[:8]]
        self.assertIn(held, first, first)
        self.assertIn(direct, first, first)
        self.assertEqual(sum(1 for r in queue[:8] if not r["surfaced"]), 6)
        self.assertIn(" new=6 hidden_new=3 hidden_needs=0 ", summary)

    def test_all_rows_unseen_keep_the_rank_order_and_a_second_sweep_agrees(self):
        # ties stay stable: the same input ranks the same way twice
        queue, summary = self.sweep(self.PRS, 4)
        again, _ = self.sweep(self.PRS, 4)
        self.assertEqual([r["pr"] for r in queue], [r["pr"] for r in again])
        prios = [r["prio"] for r in queue[:4]]
        self.assertEqual(prios, sorted(prios))
        self.assertIn(" hidden_new=5 hidden_needs=0 ", summary)

    def test_more_rows_that_need_the_user_than_max_rows_are_counted_in_hidden_needs(self):
        # surfaced direct rows all need the user: 8 of them, 3 slots -> 5 hidden, none marked, none lost from the summary
        self.surface(self.SURFACED)
        queue, summary = self.sweep(self.SURFACED, 3)
        self.assertEqual(len(queue), 8)
        self.assertTrue(all(r["surfaced"] for r in queue[:3]))
        self.assertIn(" new=0 hidden_new=0 hidden_needs=5 ", summary)

    # --- a hidden unseen row wakes a tick once (the bot's finding 1 on PR 875) ---

    def test_a_hidden_unseen_row_wakes_one_tick_and_a_second_hidden_row_wakes_one_more(self):
        # two surfaced direct rows (they need the user) fill both slots; the unseen sweep row 301 is cut.
        # Fails at 9b66806, where hidden_new stays 1 on every tick and each tick reprints the brief.
        self.surface((101, 102))
        out, summary = self.tick((101, 102), 2, (301,))
        self.assertIn(" hidden_new=1 ", summary)
        self.assertRegex(out, r"\n\+1 more unseen, not shown: \[widgets#301\]\(")
        self.assertEqual([(x["pr"], x["status"]) for x in self.ledger() if x["pr"] == 301], [(301, "announced")])
        out, summary = self.tick((101, 102), 2, (301,))   # same input: the row was announced, so a NO-OP
        self.assertEqual(out, "NO-OP\n")
        self.assertIn(" hidden_new=0 ", summary)
        out, summary = self.tick((101, 102), 2, (301, 302))   # a new hidden unseen row wakes once more
        self.assertIn(" hidden_new=1 ", summary)
        self.assertRegex(out, r"\+1 more unseen, not shown: \[widgets#302\]\(")
        self.assertNotIn("301", out.split("**Auto**")[0].split("more unseen")[1])
        self.assertEqual(sorted(x["pr"] for x in self.ledger() if x["status"] == "announced"), [301, 302])
        out, _ = self.tick((101, 102), 2, (301, 302))
        self.assertEqual(out, "NO-OP\n")

    def test_an_announced_row_is_shown_as_new_when_a_slot_frees_and_is_then_seen(self):
        self.surface((101, 102))
        self.tick((101, 102), 2, (301,))
        out, summary = self.tick((101, 102), 3, (301,))   # max_rows 3: a slot frees
        self.assertIn(" new=1 hidden_new=0 ", summary)
        self.assertRegex(out, r"\| \[#301\]\(")
        self.assertNotIn("more unseen", out)
        self.assertEqual([x["status"] for x in self.ledger() if x["pr"] == 301], ["announced", "surfaced"])
        out, _ = self.tick((101, 102), 3, (301,))   # seen now
        self.assertEqual(out, "NO-OP\n")


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class ReviewBotIsPerRepository(unittest.TestCase):
    """#963: pr-scan reads the review bot of each repository of its rows through `kit_profile.py review-bot`, once per
    repository: the bot off in one repository and on in a second gives a bot verdict only on the second's row, the
    cache fingerprint follows each repository's login, and a resolver that fails is a FAIL line, never no-bot mode."""
    QUIET, LOUD, ODD = "acme/quiet", "acme/loud", "acme/odd"
    NUMS = {QUIET: 401, LOUD: 402, ODD: 403}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prscan-botrepo.")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"; self.bin.mkdir()
        gh = self.bin / "gh"; gh.write_text(STUB); gh.chmod(0o755)
        self.env_dir = self.tmp / "ws" / ".context" / "reference" / "env"; self.env_dir.mkdir(parents=True)
        self.state = self.tmp / "ws" / ".context" / "state" / "pr-review"; self.state.mkdir(parents=True)
        self.state.joinpath("config.json").write_text(json.dumps({
            "sweep_repos": [], "days": 14, "max_rows": 8, "enrich_cap": 40, "deep_lines": 600,
            "auto_approve": {"mode": "off", "bot_authors": []},
            "auto_comment": {"mode": "off", "prios": [1], "max_per_tick": 3}}))
        self.out = self.tmp / "scanout"

    def store(self, bots: dict) -> None:
        self.env_dir.joinpath("config.json").write_text(json.dumps(
            {"github": {"org": OWNER, "bots": [], "review_bot": "", "review_bots": bots, "sandbox_token_prefix": ""}}))

    bin_path = None

    def scan(self, repos, extra_pr=None) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME", "PR_SCAN_OUT", "PR_WATCH_BOT_LOGIN")}
        env.update(PATH=self.bin_path or f"{self.bin}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                   PR_SCAN_OUT=str(self.out), WORKSPACE_GITHUB_LOGIN=ME)
        direct = []
        if extra_pr:
            direct.append({**direct_entry(extra_pr[1]), "repository": {"nameWithOwner": extra_pr[0]}})
            env[f"STUB_PR_{extra_pr[1]}_JSON"] = json.dumps(pr_json(extra_pr[1]))
        for repo in repos:
            n = self.NUMS[repo]
            direct.append({**direct_entry(n), "repository": {"nameWithOwner": repo}})
            env[f"STUB_PR_{n}_JSON"] = json.dumps(pr_json(n))
        env["STUB_DIRECT_JSON"] = json.dumps(direct)
        return subprocess.run(["bash", str(PR_SCAN), "--quiet"], env=env, capture_output=True, text=True, timeout=90)

    def fp(self) -> str:
        return json.loads((self.state / "enrich-cache.json").read_text())["fp"]

    def test_a_bot_verdict_is_expected_only_in_the_repository_where_the_bot_is_on(self):
        self.store({self.QUIET: "", self.LOUD: "loud-bot"})
        r = self.scan([self.QUIET, self.LOUD])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = {x["repo"]: x for x in json.loads((self.out / "latest" / "queue.json").read_text())}
        self.assertEqual(rows[self.QUIET]["bot"], "")       # off there: no verdict to expect
        self.assertEqual(rows[self.LOUD]["bot"], "none")    # on there: the bot has not posted yet
        first = self.fp()
        self.store({self.QUIET: "", self.LOUD: "other-bot"})
        self.assertEqual(self.scan([self.QUIET, self.LOUD]).returncode, 0)
        self.assertNotEqual(self.fp(), first)               # the machine-wide key is "" in both: only the per-repo login moved

    def test_the_fingerprint_does_not_follow_which_repositories_are_in_the_union(self):
        self.store({self.QUIET: "", self.LOUD: "loud-bot"})
        self.assertEqual(self.scan([self.QUIET]).returncode, 0)
        one = self.fp()
        self.assertEqual(self.scan([self.QUIET, self.LOUD]).returncode, 0)   # a second repository enters the sweep
        self.assertEqual(self.fp(), one)

    def test_one_resolve_per_repository_not_per_pull_request(self):
        self.store({self.LOUD: "loud-bot"})
        shim = self.tmp / "py"; shim.mkdir()
        log = self.tmp / "resolver.log"
        real = sys.executable
        (shim / "python3").write_text(f'#!/bin/sh\ncase "$*" in *review-bot*) echo "$*" >> "{log}";; esac\nexec "{real}" "$@"\n')
        (shim / "python3").chmod(0o755)
        env_path = f"{shim}{os.pathsep}{self.bin}{os.pathsep}{os.environ['PATH']}"
        self.bin_path = env_path
        r = self.scan([self.LOUD], extra_pr=(self.LOUD, 405))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(log.read_text().splitlines()), 1, log.read_text())   # two pulls of one repo, one resolve

    def test_a_resolver_that_fails_is_a_fail_line_never_no_bot_mode(self):
        self.store({self.LOUD: "loud-bot", self.ODD: 5})
        r = self.scan([self.LOUD, self.ODD])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        errors = (self.out / "latest" / "errors.txt").read_text()
        self.assertRegex(errors, rf"FAIL review-bot {self.ODD}: .*github\.review_bots\[{self.ODD}\]")
        self.assertNotIn(f"FAIL review-bot {self.LOUD}", errors)
        rows = {x["repo"]: x for x in json.loads((self.out / "latest" / "queue.json").read_text())}
        self.assertEqual(sorted(rows), [self.LOUD, self.ODD])                # the other repository's row still renders
        self.assertEqual(rows[self.ODD]["bot"], "error")                     # never the empty value of a bot-off repo
        self.assertIn("bot", rows[self.ODD]["degraded"])
        self.assertEqual(rows[self.LOUD]["bot"], "none")


if __name__ == "__main__":
    unittest.main()
