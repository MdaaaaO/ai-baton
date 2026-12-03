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
echo "$*" >> "$STUB_LOG"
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
  graphql) printf '%s\n' '{"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":false,"endCursor":null},"nodes":[]}}}}}' ;;
  */pulls/*/reviews\?per_page=100) printf '%s\n' "[]" ;;
  */pulls/*/files*) printf '%s\n' "[]" ;;
  */pulls/*) printf '%s\n' "$STUB_PR_JSON" ;;
  */rules/branches/*) printf '%s\n' "[]" ;;
  */check-runs*) printf '%s\n' '{"check_runs":[]}' ;;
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
        "requested_reviewers": [], "requested_teams": [],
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
            "auto_approve": {"mode": mode, "bot_authors": []},
            "auto_comment": {"mode": "off", "prios": [1], "max_per_tick": 3},
        }))

    def run_scan(self, updated=T1, direct=False, *flags):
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
        return self.scanout / "enrich-cache.json"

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

    def test_an_a_row_reruns_trivial_check_but_a_plain_row_does_not(self):
        self.set_auto("shadow")
        r1 = self.run_scan(T1, True)
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertNotEqual(self.api_calls(), [])
        r2 = self.run_scan(T1, True)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertEqual(self.api_calls(), [])   # cached and not eligible: nothing re-run
        cache = json.loads(self.cache_path().read_text())
        entry = cache["entries"][f"{REPO}#{PR_NUM}"]
        entry["auto"] = {"eligible": True, "class": "docs", "reasons": [], "packages": [], "error": False}
        self.cache_path().write_text(json.dumps(cache))
        self.run_scan(T1, True)
        calls = self.api_calls()
        self.assertTrue(any(c.startswith(f"api repos/{REPO}/pulls/{PR_NUM}") for c in calls), calls)  # trivial-check ran
        self.assertFalse(any("opener:comments" in c for c in calls), calls)  # pr-scan's own fetches did not


if __name__ == "__main__":
    unittest.main()
