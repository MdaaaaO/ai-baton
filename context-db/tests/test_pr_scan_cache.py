"""pr-scan.sh's enrichment cache (#786): a candidate's fetched inputs are kept in `enrich-cache.json`, keyed by
`repo#n` and the `updatedAt` the list/search call gave. A second sweep over unchanged input makes no per-candidate
`gh api` call (the list/search calls stay); a changed `updatedAt` enriches that PR afresh; an A-row (trivial-check
eligible) re-runs trivial-check every sweep, because `updatedAt` does not move when a check run ends.

A bot row the bot rule drops on a clean refusal keeps a `refused` entry: the next sweep with the same `updatedAt`
drops it again with no `gh` call; the entry never holds an eligible or transient result and never serves as a full hit.
`TrivialCheckRefusesEarly` runs trivial-check.py alone: a refusal the pull gives costs that one call.

A stub `gh` logs every call; a per-candidate call is one whose first word is `api`. No network. Stdlib unittest.
Run: make -C context-db test."""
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
PR_SCAN = KIT / "skills" / "pr-scan" / "pr-scan.sh"
LEDGER_APPEND = KIT / "skills" / "pr-review" / "scripts" / "ledger-append.sh"
TRIVIAL = KIT / "skills" / "pr-review" / "scripts" / "trivial-check.py"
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


def pr_json(updated: str, author: str = "alice", requested: bool = True) -> dict:
    return {
        "user": {"login": author}, "draft": False, "updated_at": updated, "state": "open",
        "head": {"sha": HEAD}, "base": {"ref": "main"}, "additions": 3, "deletions": 1, "changed_files": 1,
        "html_url": f"https://example.test/{REPO}/pull/{PR_NUM}", "title": f"pr {PR_NUM}",
        "requested_reviewers": [{"login": ME}] if requested else [], "requested_teams": [] if requested else [{"slug": "infra"}],
    }


def sweep_json(updated: str) -> list:
    return [{"number": PR_NUM, "updatedAt": updated, "isDraft": False,
             "author": {"login": "alice"}, "headRefOid": HEAD}]


def direct_json(updated: str, author: str = "alice") -> list:
    return [{"repository": {"nameWithOwner": REPO}, "number": PR_NUM, "updatedAt": updated, "isDraft": False,
             "author": {"login": author}}]


BOT = "dependabot[bot]"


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

    def set_auto(self, mode: str, bot_authors=()):
        self.state_dir.joinpath("config.json").write_text(json.dumps({
            "sweep_repos": [REPO], "days": 36500, "max_rows": 8, "enrich_cap": 40, "deep_lines": 600, "footer": "",
            "auto_approve": {"mode": mode, "bot_authors": list(bot_authors), "classes": ["docs"], "docs_globs": ["*.md"],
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

    def _append_self_reviewed(self):
        row = json.dumps({"status": "self_reviewed", "repo": REPO, "pr": PR_NUM, "head": HEAD,
                          "ts": "2026-01-03T00:00:00Z", "fixed": 2, "skipped": 1})
        ap = subprocess.run(["bash", str(LEDGER_APPEND), str(self.state_dir / "ledger.jsonl")],
                            input=row + "\n", capture_output=True, text=True, timeout=60)
        self.assertEqual(ap.returncode, 0, ap.stderr)

    def test_a_self_reviewed_row_leaves_another_authors_pr_unaffected(self):
        # regression guard (#870): passes on origin/main too; the row is no decision on the head
        self._append_self_reviewed()
        r = self.run_scan()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.row()["pr"], PR_NUM)

    def test_an_own_pr_with_a_self_reviewed_row_stays_out_of_the_queue(self):
        self._append_self_reviewed()
        own = json.dumps([{"number": PR_NUM, "updatedAt": T1, "isDraft": False,
                           "author": {"login": ME}, "headRefOid": HEAD}])
        r = self.run_scan(STUB_SWEEP_JSON=own)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        queue = json.loads((self.scanout / "latest" / "queue.json").read_text())
        self.assertEqual([x for x in queue if x["pr"] == PR_NUM], [], queue)

    def test_ledger_append_takes_the_self_reviewed_shape_and_refuses_a_row_without_a_head(self):
        self._append_self_reviewed()
        got = json.loads((self.state_dir / "ledger.jsonl").read_text().splitlines()[-1])
        self.assertEqual((got["status"], got["fixed"], got["skipped"]), ("self_reviewed", 2, 1))
        bad = subprocess.run(["bash", str(LEDGER_APPEND), str(self.state_dir / "ledger.jsonl")],
                             input='{"status":"self_reviewed","repo":"a/b","pr":1}\n', capture_output=True, text=True, timeout=60)
        self.assertEqual(bad.returncode, 1, bad.stderr)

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

    # --- a refused bot row ---

    def bot_env(self, updated=T1, requested=False, **extra) -> dict:
        """A direct row by a listed bot; `requested=False`: the user is not in its review scope (a team not in owner_teams)."""
        return {"STUB_DIRECT_JSON": json.dumps(direct_json(updated, BOT)),
                "STUB_PR_JSON": json.dumps(pr_json(updated, BOT, requested)), **extra}

    def set_bots(self, review_bot: str = ""):
        bots = [BOT] + ([review_bot] if review_bot else [])
        self.tmp.joinpath("ws", ".context", "reference", "env", "config.json").write_text(json.dumps(
            {"github": {"org": OWNER, "bots": bots, "review_bot": review_bot, "sandbox_token_prefix": ""}}))

    def entry(self):
        return json.loads(self.cache_path().read_text())["entries"].get(f"{REPO}#{PR_NUM}")

    def summary(self) -> str:
        return (self.scanout / "latest" / "summary.txt").read_text()

    def test_a_refused_bot_row_runs_no_trivial_check_on_the_next_sweep(self):
        self.set_bots(); self.set_auto("shadow", [BOT])
        r1 = self.run_scan(T1, True, **self.bot_env())
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        calls = self.api_calls()
        # pr-scan's pull, then trivial-check's pull alone: the scope refusal returns before any other read
        self.assertEqual(calls, [f"api repos/{REPO}/pulls/{PR_NUM}"] * 2, calls)
        self.assertIn("dropped(bots=1 ", self.summary())
        entry = self.entry()
        self.assertEqual((entry["refused"], entry["auto"]["eligible"], entry["auto"]["transient"]), (True, False, False), entry)
        self.assertNotIn("complete", entry)
        self.assertIn("not in the user's review scope", " ".join(entry["auto"]["reasons"]))
        r2 = self.run_scan(T1, True, **self.bot_env())   # same updatedAt
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertEqual(self.api_calls(), [])   # no pull, no trivial-check (every call it makes is an `api` call)
        self.assertIn("dropped(bots=1 ", self.summary())
        self.assertIn(" cache_hits=1 ", self.summary())
        self.assertEqual(json.loads((self.scanout / "latest" / "queue.json").read_text()), [])

    def test_a_refused_bot_row_is_read_again_when_its_updated_at_moves(self):
        self.set_bots(); self.set_auto("shadow", [BOT])
        self.assertEqual(self.run_scan(T1, True, **self.bot_env()).returncode, 0)
        r = self.run_scan(T2, True, **self.bot_env(T2, requested=True))   # a review request moved updatedAt
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertGreaterEqual(len([c for c in self.api_calls() if "/check-runs" in c]), 1, self.api_calls())
        self.assertTrue(self.row()["auto"]["eligible"], self.row()["auto"])   # now in scope: the bot row is an A-row

    def test_a_transient_refusal_is_not_kept_and_the_row_becomes_eligible(self):
        self.set_bots(); self.set_auto("shadow", [BOT])
        r1 = self.run_scan(T1, True, **self.bot_env(requested=True, STUB_CI="pending"))
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertIn("dropped(bots=1 ", self.summary())
        self.assertIsNone(self.entry())   # a refusal CI can clear without updatedAt moving is never kept
        r2 = self.run_scan(T1, True, **self.bot_env(requested=True))   # CI ended, updatedAt unmoved
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertTrue(self.row()["auto"]["eligible"], self.row()["auto"])

    def test_a_refused_entry_holding_an_eligible_result_is_never_read(self):
        self.set_bots(); self.set_auto("shadow", [BOT])
        self.assertEqual(self.run_scan(T1, True, **self.bot_env()).returncode, 0)
        cache = json.loads(self.cache_path().read_text())
        for flip in ({"eligible": True}, {"transient": True}, {"error": True}):
            with self.subTest(flip=flip):
                e = cache["entries"][f"{REPO}#{PR_NUM}"]
                e["auto"] = {**e["auto"], "eligible": False, "transient": False, "error": False, **flip}
                self.cache_path().write_text(json.dumps(cache))
                r = self.run_scan(T1, True, **self.bot_env())
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(self.api_calls(), [f"api repos/{REPO}/pulls/{PR_NUM}"] * 2, self.api_calls())   # read afresh
                self.assertIn("dropped(bots=1 ", self.summary())

    def test_a_refused_entry_is_never_a_full_hit_for_a_row_it_does_not_drop(self):
        self.set_bots(); self.set_auto("shadow", [BOT])
        self.assertEqual(self.run_scan(T1, True, **self.bot_env()).returncode, 0)
        cache = json.loads(self.cache_path().read_text())
        e = cache["entries"][f"{REPO}#{PR_NUM}"]
        e["pr"] = pr_json(T1)   # the same entry, now for a person's PR: the bot rule no longer drops it
        e["auto"] = None
        self.cache_path().write_text(json.dumps(cache))
        r = self.run_scan(T1, True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.api_calls()
        self.assertEqual(len(self.mine_calls(calls)), 1, calls)   # pr-scan's own threads read
        self.assertEqual(len([c for c in calls if "/reviews?per_page=100" in c]), 2, calls)   # pr-scan's and trivial-check's
        self.assertTrue(self.row()["auto"]["eligible"], self.row()["auto"])
        self.assertTrue(self.entry()["complete"])

    def test_a_bot_row_outside_the_gate_is_kept_refused_with_no_result(self):
        self.set_bots(); self.set_auto("shadow", [BOT])
        big = pr_json(T1, BOT, False); big["changed_files"] = 40   # over the size pre-filter: the gate does not run
        env = self.bot_env(STUB_PR_JSON=json.dumps(big))
        self.assertEqual(self.run_scan(T1, True, **env).returncode, 0)
        self.assertEqual(self.api_calls(), [f"api repos/{REPO}/pulls/{PR_NUM}"])
        self.assertIsNone(self.entry()["auto"])
        self.assertEqual(self.run_scan(T1, True, **env).returncode, 0)
        self.assertEqual(self.api_calls(), [])
        self.assertIn("dropped(bots=1 ", self.summary())

    def test_a_changed_auto_approve_block_drops_a_refused_entry(self):
        self.set_bots(); self.set_auto("shadow", [BOT])
        self.assertEqual(self.run_scan(T1, True, **self.bot_env()).returncode, 0)
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["auto_approve"]["classes"] = ["docs", "patch-bump"]   # a key the old fingerprint did not read
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        self.assertEqual(self.run_scan(T1, True, **self.bot_env()).returncode, 0)
        self.assertEqual(len(self.api_calls()), 2, self.api_calls())

    def test_a_changed_review_bot_login_drops_a_refused_entry(self):
        self.set_bots(); self.set_auto("shadow", [BOT])
        self.assertEqual(self.run_scan(T1, True, **self.bot_env()).returncode, 0)
        self.assertIsNotNone(self.entry())
        self.tmp.joinpath("ws", ".context", "reference", "env", "config.json").write_text(json.dumps(
            {"github": {"org": OWNER, "bots": [BOT], "review_bot": "reviewbot", "sandbox_token_prefix": ""}}))
        # github.review_bot set, the bots list unchanged: the fingerprint moves on the login alone
        self.assertEqual(self.run_scan(T1, True, **self.bot_env()).returncode, 0)
        self.assertEqual(self.api_calls(), [f"api repos/{REPO}/pulls/{PR_NUM}"] * 2, self.api_calls())   # read live

    def test_a_row_waiting_on_the_review_bot_is_not_kept_and_becomes_eligible_when_the_verdict_lands(self):
        self.set_bots("reviewbot"); self.set_auto("shadow", [BOT])
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["auto_approve"]["require_bot_review"] = [REPO]
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        r1 = self.run_scan(T1, True, **self.bot_env(requested=True))   # the bot has not posted yet
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertIn("dropped(bots=1 ", self.summary())
        self.assertIsNone(self.entry())   # "review on head not green (none)" waits on the bot: never kept
        green = [{"user": {"login": "reviewbot"}, "state": "COMMENTED", "commit_id": HEAD, "id": 9,
                  "body": "### Assessment: 🟢 looks fine"}]
        r2 = self.run_scan(T1, True, **self.bot_env(requested=True, STUB_REVIEWS_JSON=json.dumps(green)))   # updatedAt unmoved
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertTrue(self.row()["auto"]["eligible"], self.row()["auto"])

    def test_a_base_branch_refusal_is_not_kept(self):
        self.set_bots(); self.set_auto("shadow", [BOT])
        pr = pr_json(T1, BOT, True); pr["base"] = {"ref": "dev", "repo": {"default_branch": "main"}}
        env = self.bot_env(STUB_PR_JSON=json.dumps(pr))
        self.assertEqual(self.run_scan(T1, True, **env).returncode, 0)
        self.assertIn("dropped(bots=1 ", self.summary())
        self.assertIsNone(self.entry())   # the repo's default branch can change without the PR moving
        self.assertEqual(self.run_scan(T1, True, **env).returncode, 0)
        self.assertEqual(self.api_calls(), [f"api repos/{REPO}/pulls/{PR_NUM}"] * 2, self.api_calls())   # checked live

    def test_a_refused_entry_of_any_other_shape_is_never_read(self):
        self.set_bots(); self.set_auto("shadow", [BOT])
        self.assertEqual(self.run_scan(T1, True, **self.bot_env()).returncode, 0)
        good = json.loads(self.cache_path().read_text())
        k = f"{REPO}#{PR_NUM}"
        bad = {
            "eligible at the top": lambda e: e.update(eligible=True),
            "an extra key in auto": lambda e: e["auto"].update(packages=[]),
            "a reason off the list": lambda e: e["auto"].update(reasons=["reviewbot review on head not green (none)"]),
            "an off-list reason among listed ones": lambda e: e["auto"]["reasons"].append("check-runs not green: build"),
            "no reasons": lambda e: e["auto"].update(reasons=[]),
            "reasons as a string": lambda e: e["auto"].update(reasons="draft"),
            "eligible as a string": lambda e: e["auto"].update(eligible="false"),
            "a class": lambda e: e["auto"].update({"class": "docs"}),
            "a pull of another updatedAt": lambda e: e["pr"].update(updated_at=T2),
            "a null pull": lambda e: e.update(pr=None),
            "refused as a string": lambda e: e.update(refused="true"),
        }
        for name, spoil in bad.items():
            with self.subTest(name):
                cache = json.loads(json.dumps(good))
                spoil(cache["entries"][k])
                self.cache_path().write_text(json.dumps(cache))
                r = self.run_scan(T1, True, **self.bot_env())
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(self.api_calls(), [f"api repos/{REPO}/pulls/{PR_NUM}"] * 2, self.api_calls())   # read afresh
                self.assertIn("dropped(bots=1 ", self.summary())
        for name, text in (("truncated", json.dumps(good)[:-20]), ("huge", json.dumps(good) + " " * (32 * 1024 * 1024 + 1))):
            with self.subTest(name):
                self.cache_path().write_text(text)
                r = self.run_scan(T1, True, **self.bot_env())
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(self.api_calls(), [f"api repos/{REPO}/pulls/{PR_NUM}"] * 2, self.api_calls())

    def test_an_entry_whose_pull_is_not_the_rows_pull_cannot_hide_the_row(self):
        # DW-2: fails on origin/main, where a full hit trusts the cached pull whatever it says (state, draft, author)
        self.assertEqual(self.run_scan(T1).returncode, 0)
        good = json.loads(self.cache_path().read_text())
        k = f"{REPO}#{PR_NUM}"
        other = f"https://example.test/{REPO}/pull/{PR_NUM + 1}"
        bad = {
            "another pull, closed": lambda e: e["pr"].update(html_url=other, state="closed"),
            "another pull, a draft": lambda e: e["pr"].update(html_url=other, draft=True),
            "another pull, our own": lambda e: e["pr"].update(html_url=other, user={"login": ME}),
            "no url": lambda e: e["pr"].pop("html_url"),
            "a url that is no string": lambda e: e["pr"].update(html_url=7),
            "a pull of another updated_at": lambda e: e["pr"].update(updated_at=T2, state="closed"),
            "a null pull": lambda e: e.update(pr=None),
        }
        for name, spoil in bad.items():
            with self.subTest(name):
                cache = json.loads(json.dumps(good))
                spoil(cache["entries"][k])
                self.cache_path().write_text(json.dumps(cache))
                r = self.run_scan()
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(f"api repos/{REPO}/pulls/{PR_NUM}", self.api_calls())   # read afresh
                self.assertEqual(self.row()["pr"], PR_NUM)
                self.assertIn(" cache_hits=0 ", self.summary())

    def test_an_entry_claiming_eligible_never_lets_a_bot_row_through(self):
        self.set_bots(); self.set_auto("shadow", [BOT])
        self.assertEqual(self.run_scan(T1, True, **self.bot_env()).returncode, 0)
        cache = json.loads(self.cache_path().read_text())
        e = cache["entries"][f"{REPO}#{PR_NUM}"]
        e["auto"] = {"eligible": True, "class": "docs", "reasons": [], "transient": False, "error": False}
        e["complete"] = True   # even dressed as a full hit, the live gate decides
        self.cache_path().write_text(json.dumps(cache))
        r = self.run_scan(T1, True, **self.bot_env())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("dropped(bots=1 ", self.summary())
        self.assertEqual(json.loads((self.scanout / "latest" / "queue.json").read_text()), [])


@unittest.skipUnless(shutil.which("bash"), "bash needed")
class TrivialCheckRefusesEarly(unittest.TestCase):
    """trivial-check.py alone: a refusal the pull gives (here: review scope) costs that one `gh` call."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-trivial-early-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"; self.bin.mkdir()
        gh = self.bin / "gh"; gh.write_text(GH_STUB); gh.chmod(0o755)
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"; env_dir.mkdir(parents=True)
        env_dir.joinpath("config.json").write_text(json.dumps(
            {"github": {"org": OWNER, "bots": [], "review_bot": "", "sandbox_token_prefix": "", "owner_teams": ["core"]}}))
        self.home = self.tmp / "home"; self.home.mkdir()
        self.home.joinpath("config.json").write_text(json.dumps({"auto_approve": {
            "mode": "shadow", "classes": ["docs"], "docs_globs": ["*.md"], "max_files": 10, "max_lines": 200}}))
        self.log = self.tmp / "gh.log"; self.log.write_text("")

    def check(self, pr: dict) -> dict:
        self.log.write_text("")
        env = {k: v for k, v in os.environ.items() if k not in ("PR_WATCH_BOT_LOGIN",)}
        env.update(PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                   PR_REVIEW_HOME=str(self.home), WORKSPACE_GITHUB_LOGIN=ME, STUB_LOG=str(self.log),
                   STUB_PR_JSON=json.dumps(pr))
        r = subprocess.run([sys.executable, str(TRIVIAL), REPO, str(PR_NUM)], env=env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def test_a_pr_outside_the_review_scope_costs_one_gh_call(self):
        out = self.check(pr_json(T1, "alice", requested=False))
        self.assertEqual(self.log.read_text().splitlines(), [f"api repos/{REPO}/pulls/{PR_NUM}"])
        self.assertFalse(out["eligible"])
        self.assertIsNone(out["class"])
        self.assertEqual(out["reasons"], ["not in the user's review scope (requested: @infra)"])

    def test_every_refusal_from_the_pull_alone_returns_after_it(self):
        for name, change in (("draft", {"draft": True}), ("state", {"state": "closed"}),
                             ("own", {"user": {"login": ME}}), ("max_files", {"changed_files": 11}),
                             ("base", {"base": {"ref": "dev", "repo": {"default_branch": "main"}}})):
            with self.subTest(name=name):
                out = self.check({**pr_json(T1), **change})
                self.assertEqual(len(self.log.read_text().splitlines()), 1, self.log.read_text())
                self.assertFalse(out["eligible"])
                self.assertEqual(len(out["reasons"]), 1, out["reasons"])

    def test_a_pr_in_scope_still_gets_every_read(self):
        for pr in (pr_json(T1), {**pr_json(T1, requested=False), "requested_teams": [{"slug": "core"}]}):
            with self.subTest(pr=pr["requested_teams"]):
                out = self.check(pr)
                calls = self.log.read_text()
                for read in ("/files", "/reviews", "graphql", "/check-runs", "/status"):
                    self.assertIn(read, calls)
                self.assertTrue(out["eligible"], out)


class SelfModeSkillText(unittest.TestCase):
    def test_the_self_contract_states_the_no_post_rule_and_the_ledger_row(self):
        skill = (KIT / "skills" / "pr-review" / "SKILL.md").read_text()
        self.assertIn("[--self]", skill.split("---", 2)[1])
        self.assertIn("`--self` (`reference/self.md`)", skill)
        ref = (KIT / "skills" / "pr-review" / "reference" / "self.md").read_text()
        for needle in ("never calls `submit-review.sh` or `reply-threads.sh`", "posts nothing", "no commit, no push",
                       '"status":"self_reviewed"', "scripts/ledger-append.sh", "refuses", "differs from the reviewed head",
                       "takes no `:review` claim and releases none", "releases it at the end of the run", "as in `SKILL.md`", "written by hand"):
            self.assertIn(needle, ref)

    def test_the_other_paths_of_the_skill_are_still_there(self):
        skill = (KIT / "skills" / "pr-review" / "SKILL.md").read_text()
        for h in ("## Auto-approve path for trivial PRs", "## Unattended auto-COMMENT path for direct review requests",
                  "## Not in scope"):
            self.assertIn(h, skill)


if __name__ == "__main__":
    unittest.main()
