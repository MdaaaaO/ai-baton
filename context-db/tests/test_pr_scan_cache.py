"""pr-scan.sh's enrichment cache (#786): a candidate's fetched inputs are kept in `enrich-cache.json`, keyed by
`repo#n` and the `updatedAt` the list/search call gave. A second sweep over unchanged input makes no per-candidate
`gh api` call (the list/search calls stay); a changed `updatedAt` enriches that PR afresh; an A-row (trivial-check
eligible) re-runs trivial-check every sweep, because `updatedAt` does not move when a check run ends.

A stub `gh` logs every call; a per-candidate call is one whose first word is `api`. No network. Stdlib unittest.
Run: make -C context-db test."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
PR_SCAN = KIT / "skills" / "pr-scan" / "pr-scan.sh"
OWNER = "acme"
REPO = "acme/widgets"
ME = "tester"
PR_NUM = 77
HEAD = "d" * 40
T1 = "2026-01-02T00:00:00Z"
T2 = "2026-01-03T00:00:00Z"

GH_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"; ALL="$*"
if [ "$1" = search ]; then
  case "$*" in *user-review-requested*) printf '%s\n' "${STUB_DIRECT_JSON:-[]}";; *) printf '%s\n' "[]";; esac
  exit 0
fi
if [ "$1" = pr ] && [ "$2" = list ]; then printf '%s\n' "${STUB_SWEEP_JSON:-[]}"; exit 0; fi
[ "$1" = api ] || { echo "stub gh: unexpected call: $*" >&2; exit 9; }
shift
path=""
while [ $# -gt 0 ]; do
  case "$1" in
    -X|-H|-f|-F|--input) shift 2 ;;
    --paginate) shift ;;
    *) [ -z "$path" ] && path=$1; shift ;;
  esac
done
case "$path" in
  graphql)
    case ",${STUB_FAIL:-}," in *,threads,*) echo "stub: threads down" >&2; exit 1;; esac
    case "$ALL" in *opener:comments*) [ "${STUB_THREAD_STATE:-}" = open ] && { printf '%s\n' '{"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":false,"endCursor":null},"nodes":[{"isResolved":false,"opener":{"nodes":[{"author":{"login":"tester"}}]},"last":{"nodes":[{"author":{"login":"bob"}}]}}]}}}}}'; exit 0; };; esac
    [ "${STUB_TRIVIAL_THREAD:-}" = open ] && { printf '%s\n' '{"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":false,"endCursor":null},"nodes":[{"isResolved":false}]}}}}}'; exit 0; }
    printf '%s\n' '{"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":false,"endCursor":null},"nodes":[]}}}}}' ;;
  */pulls/*/reviews\?per_page=100)
    case ",${STUB_FAIL:-}," in *,reviews,*) echo "stub: reviews down" >&2; exit 1;; esac
    printf '%s\n' "${STUB_REVIEWS_JSON:-[]}" ;;
  */pulls/*/files*) printf '%s\n' '[{"filename":"README.md","additions":1,"deletions":0}]' ;;
  */pulls/*) printf '%s\n' "$STUB_PR_JSON" ;;
  */rules/branches/*) printf '%s\n' "[]" ;;
  */check-runs*)
    case ",${STUB_FAIL:-}," in *,checkruns,*) echo "stub: checks down" >&2; exit 1;; esac
    if [ "${STUB_CI:-success}" = pending ]; then printf '%s\n' '{"check_runs":[{"name":"build","status":"in_progress","conclusion":null}]}'
    else printf '%s\n' '{"check_runs":[{"name":"build","status":"completed","conclusion":"success"}]}'; fi ;;
  */status) printf '%s\n' '{"state":"success","total_count":0,"statuses":[]}' ;;
  *) printf '%s\n' "{}" ;;
esac
exit 0
"""


def pr_json(updated: str) -> dict:
    return {
        "user": {"login": "alice"}, "draft": False, "updated_at": updated, "state": "open",
        "head": {"sha": HEAD}, "base": {"ref": "main"}, "additions": 3, "deletions": 1, "changed_files": 1,
        "html_url": f"https://example.test/{REPO}/pull/{PR_NUM}", "title": f"pr {PR_NUM}",
        "requested_reviewers": [{"login": ME}], "requested_teams": [],
    }


def sweep_json(updated: str) -> list:
    return [{"number": PR_NUM, "updatedAt": updated, "isDraft": False,
             "author": {"login": "alice"}, "headRefOid": HEAD}]


def direct_json(updated: str) -> list:
    return [{"repository": {"nameWithOwner": REPO}, "number": PR_NUM, "updatedAt": updated, "isDraft": False,
             "author": {"login": "alice"}}]


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class EnrichmentCache(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prscan-cache-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"; self.bin.mkdir()
        gh = self.bin / "gh"; gh.write_text(GH_STUB); gh.chmod(0o755)
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"; env_dir.mkdir(parents=True)
        env_dir.joinpath("config.json").write_text(json.dumps(
            {"github": {"org": OWNER, "bots": [], "review_bot": "", "sandbox_token_prefix": ""}}))
        self.state_dir = self.tmp / "ws" / ".context" / "state" / "pr-review"; self.state_dir.mkdir(parents=True)
        self.set_auto("off")
        self.log = self.tmp / "gh.log"
        self.scanout = self.tmp / "scanout"

    def set_auto(self, mode: str):
        self.state_dir.joinpath("config.json").write_text(json.dumps({
            "sweep_repos": [REPO], "days": 36500, "max_rows": 8, "enrich_cap": 40, "deep_lines": 600, "footer": "",
            "auto_approve": {"mode": mode, "bot_authors": [], "classes": ["docs"], "docs_globs": ["*.md"],
                             "max_files": 10, "max_lines": 200},
            "auto_comment": {"mode": "off", "prios": [1], "max_per_tick": 3},
        }))

    def run_scan(self, updated=T1, direct=False, *flags, **extra):
        self.log.write_text("")
        env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"),
            "PR_SCAN_OUT": str(self.scanout),
            "WORKSPACE_GITHUB_LOGIN": ME,
            "STUB_LOG": str(self.log),
            "STUB_SWEEP_JSON": json.dumps([] if direct else sweep_json(updated)),
            "STUB_DIRECT_JSON": json.dumps(direct_json(updated) if direct else []),
            "STUB_PR_JSON": json.dumps(pr_json(updated)),
            **extra,
        }
        return subprocess.run(["bash", str(PR_SCAN), "--quiet", *flags], env=env, capture_output=True,
                               text=True, timeout=120)

    def api_calls(self) -> list[str]:
        return [ln for ln in self.log.read_text().splitlines() if ln.startswith("api ")]

    def row(self):
        queue = json.loads((self.scanout / "latest" / "queue.json").read_text())
        rows = [r for r in queue if r["pr"] == PR_NUM]
        self.assertEqual(len(rows), 1, queue)
        return rows[0]

    def cache_path(self) -> Path:
        return self.state_dir / "enrich-cache.json"

    def test_second_run_on_unchanged_input_makes_no_per_candidate_call(self):
        r1 = self.run_scan()
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertGreaterEqual(len(self.api_calls()), 3, self.api_calls())   # pull, reviews, threads
        first = self.row()
        r2 = self.run_scan()
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertEqual(self.api_calls(), [])
        self.assertIn("pr list", self.log.read_text())   # the list call still runs
        self.assertEqual(self.row(), first)
        summary = (self.scanout / "latest" / "summary.txt").read_text()
        self.assertIn(" cache_hits=1 ", summary)

    def test_changed_updated_at_forces_a_fresh_enrichment(self):
        self.assertEqual(self.run_scan(T1).returncode, 0)
        r = self.run_scan(T2)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertGreaterEqual(len(self.api_calls()), 3, self.api_calls())
        self.assertEqual(self.row()["updated"], T2)
        self.assertEqual(self.run_scan(T2).returncode, 0)
        self.assertEqual(self.api_calls(), [])   # the fresh entry is the one reused now

    def test_no_cache_flag_enriches_in_full_and_writes_nothing(self):
        r = self.run_scan(T1, False, "--no-cache")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(self.cache_path().exists())
        self.assertGreaterEqual(len(self.api_calls()), 3)

    def test_unreadable_cache_is_a_full_enrichment_not_a_failure(self):
        self.assertEqual(self.run_scan().returncode, 0)
        self.cache_path().write_text("not json")
        r = self.run_scan()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertGreaterEqual(len(self.api_calls()), 3)
        json.loads(self.cache_path().read_text())   # rewritten valid

    def test_changed_auto_approve_settings_invalidate_the_cache(self):
        self.assertEqual(self.run_scan().returncode, 0)
        self.set_auto("shadow")
        self.assertEqual(self.run_scan().returncode, 0)
        self.assertGreaterEqual(len(self.api_calls()), 3)

    def mine_calls(self, calls):   # pr-scan's own per-candidate fetches, not trivial-check's
        return [c for c in calls if "opener:comments" in c]

    def test_a_row_alone_costs_trivial_check_calls_on_unchanged_input(self):
        self.set_auto("shadow")
        r1 = self.run_scan(T1, True)
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertEqual(self.row()["auto"]["eligible"], True, self.row()["auto"])   # the stub PR is an A-row
        r2 = self.run_scan(T1, True)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        calls = self.api_calls()
        # trivial-check's own calls only: exactly one pull call and one reviews call, and none of pr-scan's fetches
        self.assertEqual(len([c for c in calls if c == f"api repos/{REPO}/pulls/{PR_NUM}"]), 1, calls)
        self.assertEqual(len([c for c in calls if "/reviews?per_page=100" in c]), 1, calls)
        self.assertEqual(self.mine_calls(calls), [], calls)
        self.assertEqual(self.row()["auto"]["eligible"], True)

    def test_a_row_first_swept_with_pending_ci_becomes_a_row_when_ci_ends(self):
        self.set_auto("shadow")
        r1 = self.run_scan(T1, True, STUB_CI="pending")
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertFalse(self.row()["auto"]["eligible"])
        entry = json.loads(self.cache_path().read_text())["entries"][f"{REPO}#{PR_NUM}"]
        self.assertTrue(entry["auto"]["transient"], entry["auto"])
        r2 = self.run_scan(T1, True, STUB_CI="success")   # same updatedAt: the check run ended without moving it
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertTrue(self.row()["auto"]["eligible"], self.row()["auto"])

    def test_a_row_failing_on_an_open_thread_and_pending_ci_becomes_a_row_when_both_clear(self):
        self.set_auto("shadow")
        r1 = self.run_scan(T1, True, STUB_CI="pending", STUB_TRIVIAL_THREAD="open")
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertFalse(self.row()["auto"]["eligible"])
        entry = json.loads(self.cache_path().read_text())["entries"][f"{REPO}#{PR_NUM}"]
        self.assertTrue(entry["auto"]["transient"], entry["auto"])
        r2 = self.run_scan(T1, True, STUB_CI="success")   # thread resolved, check ended; updatedAt unmoved
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertTrue(self.row()["auto"]["eligible"], self.row()["auto"])

    def test_a_row_that_stops_being_direct_carries_no_gate_result(self):
        self.set_auto("shadow")
        self.assertEqual(self.run_scan(T1, True).returncode, 0)
        self.assertTrue(self.row()["auto"]["eligible"], self.row()["auto"])
        r2 = self.run_scan(T1, False)    # same updatedAt, now only a sweep row (the request is gone)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        row = self.row()
        self.assertEqual(row["src"], "sweep")
        self.assertIsNone(row["auto"], row)
        self.assertIn(" auto=0 ", (self.scanout / "latest" / "summary.txt").read_text())
        entry = json.loads(self.cache_path().read_text())["entries"][f"{REPO}#{PR_NUM}"]
        self.assertIsNone(entry["auto"])
        self.assertEqual((self.state_dir / "ledger.jsonl").read_text(), "")   # a sweep never writes the ledger

    def test_a_static_ineligible_row_is_not_rechecked(self):
        self.set_auto("shadow")
        self.assertEqual(self.run_scan(T1, True, STUB_CI="pending").returncode, 0)
        cache = json.loads(self.cache_path().read_text())
        cache["entries"][f"{REPO}#{PR_NUM}"]["auto"]["transient"] = False   # a static reason (class, size, scope)
        self.cache_path().write_text(json.dumps(cache))
        self.assertEqual(self.run_scan(T1, True).returncode, 0)
        self.assertEqual(self.api_calls(), [])

    def test_a_row_first_seen_as_sweep_runs_the_gate_when_it_arrives_as_direct(self):
        self.set_auto("shadow")
        self.assertEqual(self.run_scan(T1, False).returncode, 0)   # sweep row: the gate is skipped, auto null
        entry = json.loads(self.cache_path().read_text())["entries"][f"{REPO}#{PR_NUM}"]
        self.assertIsNone(entry["auto"])
        self.assertEqual(self.run_scan(T1, True).returncode, 0)    # same updatedAt, now a direct request
        self.assertTrue(self.row()["auto"]["eligible"], self.row()["auto"])

    def test_a_failed_enrichment_is_not_cached(self):
        for fail, direct in (("reviews", False), ("threads", False), ("checkruns", True)):
            with self.subTest(fail=fail):
                shutil.rmtree(self.scanout, ignore_errors=True)
                self.cache_path().unlink(missing_ok=True)
                self.set_auto("shadow")
                r1 = self.run_scan(T1, direct, STUB_FAIL=fail)
                self.assertEqual(r1.returncode, 1, r1.stdout + r1.stderr)   # errors=, never an empty queue
                entries = json.loads(self.cache_path().read_text())["entries"] if self.cache_path().exists() else {}
                self.assertNotIn(f"{REPO}#{PR_NUM}", entries)
                r2 = self.run_scan(T1, direct)
                self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
                self.assertGreaterEqual(len(self.api_calls()), 3, self.api_calls())

    def test_a_row_we_reviewed_or_with_our_open_thread_rereads_its_threads(self):
        reviewed = [{"user": {"login": ME}, "state": "COMMENTED", "body": "", "commit_id": HEAD, "id": 1}]
        self.assertEqual(self.run_scan(T1, False, STUB_REVIEWS_JSON=json.dumps(reviewed),
                                       STUB_THREAD_STATE="open").returncode, 0)
        self.assertEqual(self.row()["kind"], "follow_up")
        # the thread is resolved without updatedAt moving: the cached count is stale, the re-read corrects it
        r2 = self.run_scan(T1, False, STUB_REVIEWS_JSON=json.dumps(reviewed), STUB_THREAD_STATE="resolved")
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        calls = self.api_calls()
        self.assertEqual(len(self.mine_calls(calls)), 1, calls)    # the threads call, and only it
        self.assertEqual(len(calls), 1, calls)
        queue = json.loads((self.scanout / "latest" / "queue.json").read_text())
        self.assertEqual(queue, [], queue)   # no stale follow_up: our review stands on this head, nothing waits on us
        self.assertIn("done=1", (self.scanout / "latest" / "summary.txt").read_text())

    def test_a_plain_row_makes_no_thread_call_on_a_hit(self):
        self.assertEqual(self.run_scan().returncode, 0)
        self.assertEqual(self.run_scan().returncode, 0)
        self.assertEqual(self.api_calls(), [])

    def test_the_cache_lives_in_the_workspace_state_dir(self):
        self.assertEqual(self.run_scan().returncode, 0)
        self.assertTrue(self.cache_path().is_file())
        self.assertFalse((self.scanout / "enrich-cache.json").exists())


if __name__ == "__main__":
    unittest.main()
