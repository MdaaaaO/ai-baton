"""pr-scan.sh's unattended auto-COMMENT gate (`.auto_comment.eligible` in queue.json, config block
`auto_comment` in `.context/state/pr-review/config.json`, opt-in and off by default): eligibility is
computed inline, with no extra `gh` call, from the row's own prio/kind/author — never for a follow-up,
never for a bot author, and capped at `max_per_tick` rows per tick. This is the deterministic pre-filter
`pr-review/SKILL.md` § "Unattended auto-COMMENT path for direct review requests" spawns a `review-runner`
per row of; the fork that reports the queue never spawns anything itself.

Against a stub `gh` (and, for the bot-author case, a `python3` shim that fakes an eligible
`trivial-check.py` verdict without running the real gate — that gate's own `gh` surface is exercised by
`test_pr_review_scripts.py` / the trivial-check tests, not here). No network. Stdlib unittest.

`ReviewedHeadRows` drives the same stub through the rows whose head already carries our review: which ones
stay in the queue (and in which brief section `row-state.py` puts them), which drop, and that a failing
`row-state.py` is a counted sweep error. Run: make -C .claude/context-db test."""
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
OWNER = "acme"
REPO = "acme/widgets"
ME = "tester"

EMPTY_THREADS = {"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": []}}}}}


def follow_up_threads(opener: str, last: str) -> dict:
    return {"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": [
        {"isResolved": False,
         "opener": {"nodes": [{"author": {"login": opener}}]},
         "last": {"nodes": [{"author": {"login": last}}]}},
    ]}}}}}


def pr_json(num: int, author: str, head: str, **extra) -> dict:
    base = {
        "user": {"login": author}, "draft": False, "updated_at": "2026-01-02T00:00:00Z", "state": "open",
        "head": {"sha": head}, "base": {"ref": "main"}, "additions": 3, "deletions": 1, "changed_files": 1,
        "html_url": f"https://example.test/{REPO}/pull/{num}", "title": f"pr {num}",
        "requested_reviewers": [], "requested_teams": [],
    }
    base.update(extra)
    return base


def direct_entry(num: int, author: str, updated: str) -> dict:
    return {"repository": {"nameWithOwner": REPO}, "number": num, "updatedAt": updated,
            "isDraft": False, "author": {"login": author, "is_bot": False}}


GH_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
if [ "$1" = search ]; then
  shift 2  # drop "search prs"
  is_team=0
  for a in "$@"; do case "$a" in --review-requested=*) is_team=1 ;; esac; done
  if [ "$is_team" = 1 ]; then printf '%s\n' "${STUB_TEAM_JSON:-[]}"
  else printf '%s\n' "${STUB_DIRECT_JSON:-[]}"
  fi
  exit 0
fi
if [ "$1" = pr ] && [ "$2" = list ]; then printf '%s\n' "${STUB_SWEEP_JSON:-[]}"; exit 0; fi
[ "$1" = api ] || { echo "stub gh: unexpected call: $*" >&2; exit 9; }
shift
path=""; fval_n=""
while [ $# -gt 0 ]; do
  case "$1" in
    -X) shift 2 ;;
    --paginate) shift ;;
    -H) shift 2 ;;
    -F) key=${2%%=*}; val=${2#*=}; [ "$key" = n ] && fval_n=$val; shift 2 ;;
    -f) shift 2 ;;
    --input) shift 2 ;;
    *) [ -z "$path" ] && path=$1; shift ;;
  esac
done
case "$path" in
  graphql)
    var="STUB_GRAPHQL_${fval_n}_JSON"
    printf '%s\n' "${!var:-$STUB_GRAPHQL_DEFAULT}"
    exit 0 ;;
  */pulls/*/reviews\?per_page=100)
    num=$(printf '%s' "$path" | sed -E 's#.*/pulls/([0-9]+)/.*#\1#')
    var="STUB_REVIEWS_${num}_JSON"
    printf '%s\n' "${!var:-[]}"
    exit 0 ;;
  */pulls/*)
    num=$(printf '%s' "$path" | sed -E 's#.*/pulls/([0-9]+)$#\1#')
    var="STUB_PR_${num}_JSON"
    printf '%s\n' "${!var}"
    exit 0 ;;
  *) echo "stub gh: unhandled api path: $path" >&2; exit 9 ;;
esac
"""

# a `python3` shim that fails `row-state.py` the way a crash would — everything else passes through.
PY_SHIM_ROW_STATE_FAILS = r"""#!/usr/bin/env bash
for a in "$@"; do
  case "$a" in
    *row-state.py) echo "row-state: boom" >&2; exit 1 ;;
  esac
done
exec "__REAL_PYTHON3__" "$@"
"""

# a `python3` shim that fakes trivial-check.py as eligible (patch-bump) — everything else (kit_profile.py
# calls pr-scan.sh and bot-verdict.sh make) passes through to the real interpreter unchanged.
PY_SHIM = r"""#!/usr/bin/env bash
for a in "$@"; do
  case "$a" in
    *trivial-check.py)
      printf '%s\n' '{"eligible": true, "class": "patch-bump", "reasons": [], "packages": []}'
      exit 0 ;;
  esac
done
exec "__REAL_PYTHON3__" "$@"
"""


class ScanHarness:
    """A workspace, a stub `gh` and the helpers to run one sweep and read its queue.json back."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prscan-autocomment-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"; self.bin.mkdir()
        gh = self.bin / "gh"; gh.write_text(GH_STUB); gh.chmod(0o755)
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"; env_dir.mkdir(parents=True)
        env_dir.joinpath("config.json").write_text(json.dumps(
            {"github": {"org": OWNER, "bots": ["dependabot[bot]"], "review_bot": "", "sandbox_token_prefix": ""}}))
        self.state_dir = self.tmp / "ws" / ".context" / "state" / "pr-review"; self.state_dir.mkdir(parents=True)
        self.log = self.tmp / "gh.log"
        self.out = self.tmp / "out"

    def write_config(self, **auto_comment) -> None:
        cfg = {
            "sweep_repos": [], "days": 14, "max_rows": 8, "enrich_cap": 40, "deep_lines": 600, "footer": "",
            "auto_approve": {"mode": "off", "bot_authors": []},
            "auto_comment": {"mode": "shadow", "prios": [1], "max_per_tick": 3, **auto_comment},
        }
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))

    def env(self, use_py_shim: bool = False, py_shim: str = PY_SHIM, **stub) -> dict:
        path = f"{self.bin}{os.pathsep}{os.environ['PATH']}"
        if use_py_shim:
            shim_dir = self.tmp / "pyshim"; shim_dir.mkdir(exist_ok=True)
            shim = shim_dir / "python3"
            shim.write_text(py_shim.replace("__REAL_PYTHON3__", sys.executable))
            shim.chmod(0o755)
            path = f"{shim_dir}{os.pathsep}{path}"
        base = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME", "PR_SCAN_OUT")}
        base.update(
            PATH=path, CONTEXT_ROOT=str(self.tmp / "ws" / ".context"), PR_SCAN_OUT=str(self.tmp / "scanout"),
            STUB_LOG=str(self.log), STUB_GRAPHQL_DEFAULT=json.dumps(EMPTY_THREADS), WORKSPACE_GITHUB_LOGIN=ME,
        )
        base.update(stub)
        return base

    def run_scan(self, env: dict, *args: str):
        return subprocess.run(["bash", str(PR_SCAN), "--quiet", *args], env=env, capture_output=True, text=True, timeout=60)

    def mark_only(self, env: dict):
        """Marks the most recent sweep's shown rows as surfaced — the main session's step, run separately
        from the (read-only) sweep itself, against the exact run dir `run_scan` just wrote (`--run` is
        required; no `latest`-fallback in the script itself, but nothing newer has run in these tests, so
        `latest` still names that same run)."""
        run_dir = str(self.tmp / "scanout" / "latest")
        return subprocess.run(["bash", str(PR_SCAN), "--mark-only", "--run", run_dir], env=env,
                              capture_output=True, text=True, timeout=60)

    def queue(self):
        latest = self.tmp / "scanout" / "latest"
        return json.loads((latest / "queue.json").read_text())

    def row(self, num: int):
        rows = [r for r in self.queue() if r["pr"] == num]
        self.assertEqual(len(rows), 1, self.queue())
        return rows[0]

    def write_ledger(self, rows: list) -> None:
        self.state_dir.joinpath("ledger.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows))


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class AutoCommentGate(ScanHarness, unittest.TestCase):

    # --- prio filter: a direct review request (prio 1, in `auto_comment.prios`) is eligible ---

    def test_direct_request_in_configured_prios_is_eligible(self):
        self.write_config(prios=[1])
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([direct_entry(101, "alice", "2026-01-02T00:00:00Z")]),
            STUB_PR_101_JSON=json.dumps(pr_json(101, "alice", "a" * 40)),
            STUB_REVIEWS_101_JSON="[]",
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row = self.row(101)
        self.assertEqual(row["prio"], 1)
        self.assertEqual(row["kind"], "new")
        self.assertTrue(row["auto_comment"]["eligible"], row["auto_comment"])

    # --- prio filter: the same row is NOT eligible once its prio is dropped from the configured list ---

    def test_prio_not_in_configured_list_is_not_eligible(self):
        self.write_config(prios=[3])  # direct requests are always prio 1 — never 3
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([direct_entry(102, "alice", "2026-01-02T00:00:00Z")]),
            STUB_PR_102_JSON=json.dumps(pr_json(102, "alice", "b" * 40)),
            STUB_REVIEWS_102_JSON="[]",
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row = self.row(102)
        self.assertEqual(row["prio"], 1)
        self.assertFalse(row["auto_comment"]["eligible"])
        self.assertIn("prio", row["auto_comment"]["reason"])

    # --- author not a bot: a bot author that survived the pre-existing bot-drop (AUTO_BOTS + trivial-
    # eligible) must still never qualify for the unattended auto-COMMENT path ---

    def test_bot_author_is_not_eligible_even_when_auto_approve_eligible(self):
        self.write_config(prios=[1])
        env = self.env(
            use_py_shim=True,
            STUB_DIRECT_JSON=json.dumps([direct_entry(103, "dependabot[bot]", "2026-01-02T00:00:00Z")]),
            STUB_PR_103_JSON=json.dumps(pr_json(103, "dependabot[bot]", "c" * 40)),
            STUB_REVIEWS_103_JSON="[]",
        )
        # this scenario needs the trivial-approve gate to pass (bot_authors + eligible) or the bot is
        # dropped from the queue entirely before it ever reaches the auto-COMMENT gate — see the module
        # docstring: that gate's own `gh` surface is exercised elsewhere, here it is faked eligible.
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["auto_approve"] = {"mode": "shadow", "bot_authors": ["dependabot[bot]"], "max_files": 10, "max_lines": 200}
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row = self.row(103)
        self.assertEqual(row["prio"], 1)  # it did survive the bot-drop and reach the gate
        self.assertFalse(row["auto_comment"]["eligible"])
        self.assertIn("bot", row["auto_comment"]["reason"])

    # --- follow-up excluded: a direct request is still prio 1 even when it is a follow-up (kind stays
    # relevant to auto-COMMENT even though it does not move prio for src=="direct") ---

    def test_follow_up_is_not_eligible_even_at_prio_1(self):
        self.write_config(prios=[1])
        head = "d" * 40
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([direct_entry(104, "alice", "2026-01-02T00:00:00Z")]),
            STUB_PR_104_JSON=json.dumps(pr_json(104, "alice", head)),
            STUB_REVIEWS_104_JSON=json.dumps([
                {"user": {"login": ME}, "state": "APPROVED", "body": "", "commit_id": head},
            ]),
            STUB_GRAPHQL_104_JSON=json.dumps(follow_up_threads(ME, "alice")),
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row = self.row(104)
        self.assertEqual(row["prio"], 1)
        self.assertEqual(row["kind"], "follow_up")
        self.assertFalse(row["auto_comment"]["eligible"])
        self.assertEqual(row["auto_comment"]["reason"], "follow-up")

    # --- re-review excluded by default: a direct re-request on a PR we already reviewed on an older head
    # (kind=re_review) must not ride the trailer on the strength of the prior review's prio alone ---

    def test_re_review_is_not_eligible_by_default(self):
        self.write_config(prios=[1])
        old_head = "6" * 40
        new_head = "7" * 40
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([direct_entry(501, "alice", "2026-01-02T00:00:00Z")]),
            STUB_PR_501_JSON=json.dumps(pr_json(501, "alice", new_head)),
            STUB_REVIEWS_501_JSON=json.dumps([
                {"user": {"login": ME}, "state": "APPROVED", "body": "", "commit_id": old_head},
            ]),
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row = self.row(501)
        self.assertEqual(row["prio"], 1)
        self.assertEqual(row["kind"], "re_review")
        self.assertFalse(row["auto_comment"]["eligible"])
        self.assertEqual(row["auto_comment"]["reason"], "re-review")

    # --- re-review opted back in: `include_re_review: true` makes the same row eligible again ---

    def test_re_review_is_eligible_when_include_re_review_true(self):
        self.write_config(prios=[1], include_re_review=True)
        old_head = "8" * 40
        new_head = "9" * 40
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([direct_entry(502, "alice", "2026-01-02T00:00:00Z")]),
            STUB_PR_502_JSON=json.dumps(pr_json(502, "alice", new_head)),
            STUB_REVIEWS_502_JSON=json.dumps([
                {"user": {"login": ME}, "state": "APPROVED", "body": "", "commit_id": old_head},
            ]),
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row = self.row(502)
        self.assertEqual(row["kind"], "re_review")
        self.assertTrue(row["auto_comment"]["eligible"], row["auto_comment"])

    # --- cap: at most `max_per_tick` rows are marked eligible per tick, newest (processed) first ---

    def _two_direct(self):
        return self.env(
            STUB_DIRECT_JSON=json.dumps([
                direct_entry(201, "alice", "2026-01-03T00:00:00Z"),   # newer request
                direct_entry(202, "bob", "2026-01-02T00:00:00Z"),     # older request
            ]),
            STUB_PR_201_JSON=json.dumps(pr_json(201, "alice", "e" * 40)),
            STUB_REVIEWS_201_JSON="[]",
            STUB_PR_202_JSON=json.dumps(pr_json(202, "bob", "f" * 40)),
            STUB_REVIEWS_202_JSON="[]",
        )

    def test_cap_limits_eligible_rows_to_max_per_tick_older_request_first(self):
        # DW-1: with cap 1 and two eligible rows, the older request is reviewed first
        self.write_config(prios=[1], max_per_tick=1)
        r = self.run_scan(self._two_direct())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row201, row202 = self.row(201), self.row(202)
        self.assertTrue(row202["auto_comment"]["eligible"], row202["auto_comment"])
        self.assertFalse(row201["auto_comment"]["eligible"])
        self.assertIn("max_per_tick", row201["auto_comment"]["reason"])

    def test_a_deferred_surfaced_row_leads_the_next_tick_and_keeps_pending_auto(self):
        # DW-2: the deferred row was surfaced first, so it leads the next tick even against an older request
        # and, while deferred and already surfaced, still counts in pending_auto with new=0
        self.write_config(prios=[1], max_per_tick=1)
        self.write_ledger([
            {"repo": REPO, "pr": 201, "head": "e" * 40, "status": "surfaced", "kind": "new", "ts": "2026-01-04T00:00:00Z"},
            {"repo": REPO, "pr": 202, "head": "f" * 40, "status": "surfaced", "kind": "new", "ts": "2026-01-05T00:00:00Z"},
        ])
        r = self.run_scan(self._two_direct())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.row(201)["auto_comment"]["eligible"], self.row(201)["auto_comment"])
        self.assertFalse(self.row(202)["auto_comment"]["eligible"])
        self.assertIn(" new=0 ", r.stdout)
        self.assertIn(" pending_auto=2 ", r.stdout)   # one eligible, one deferred: both still owed a review

    def test_a_ledger_over_128_kib_still_orders_and_counts(self):
        # a ledger passed to jq as an argument would hit E2BIG past ~128 KiB and read as an empty (NO-OP) queue
        self.write_config(prios=[1], max_per_tick=1)
        pad = [{"repo": REPO, "pr": 5000 + i, "head": "a" * 40, "status": "surfaced", "kind": "new",
                "ts": "2025-01-01T00:00:00Z"} for i in range(1200)]
        self.write_ledger(pad + [
            {"repo": REPO, "pr": 201, "head": "e" * 40, "status": "surfaced", "kind": "new", "ts": "2026-01-04T00:00:00Z"},
            {"repo": REPO, "pr": 202, "head": "f" * 40, "status": "surfaced", "kind": "new", "ts": "2026-01-05T00:00:00Z"},
        ])
        self.assertGreater((self.state_dir / "ledger.jsonl").stat().st_size, 131072)
        r = self.run_scan(self._two_direct())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.row(201)["auto_comment"]["eligible"], self.row(201)["auto_comment"])
        self.assertFalse(self.row(202)["auto_comment"]["eligible"])
        self.assertIn(" pending_auto=2 ", r.stdout)
        self.assertIn(" errors=0 ", r.stdout)

    def test_rows_beyond_max_rows_never_cut_the_eligible_row_or_pin_pending_auto(self):
        # more prio-1 rows than max_rows: the eligible (oldest-first) row is shown, and the cut rows
        # neither hide it nor keep pending_auto above 0 once it is done
        self.write_config(prios=[1], max_per_tick=1)
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["max_rows"] = 2
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        nums = [301, 302, 303, 304]   # 301 oldest ... 304 newest
        stub = {"STUB_DIRECT_JSON": json.dumps([direct_entry(n, "alice", f"2026-01-0{n - 300}T00:00:00Z") for n in nums])}
        for n in nums:
            stub[f"STUB_PR_{n}_JSON"] = json.dumps(pr_json(n, "alice", str(n % 10) * 40))
            stub[f"STUB_REVIEWS_{n}_JSON"] = "[]"
        r = self.run_scan(self.env(**stub))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.queue()[0]["pr"], 301)   # eligible row leads its prio, so max_rows keeps it
        self.assertTrue(self.row(301)["auto_comment"]["eligible"])
        self.assertIn(" shown=2 ", r.stdout)
        self.assertIn(" pending_auto=2 ", r.stdout)   # shown rows only: 301 eligible + the cap-deferred newest shown; the cut rows are not counted
        # the runner reviews 301: the next oldest takes the slot, and the count falls with the shown rows
        self.write_ledger([{"repo": REPO, "pr": 301, "head": "1" * 40, "status": "reviewed", "ts": "2026-01-09T00:00:00Z"}])
        r = self.run_scan(self.env(**stub))
        self.assertTrue(self.row(302)["auto_comment"]["eligible"], r.stdout)
        self.assertIn(" pending_auto=2 ", r.stdout)

    def _held_direct_plus_team(self, max_rows: int, max_per_tick: int):
        # three prio-1 rows already `held` (never eligible, always shown first) + one prio-3 team row (eligible)
        self.write_config(prios=[1, 3], max_per_tick=max_per_tick)
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["max_rows"] = max_rows
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        nums = [501, 502, 503]
        self.write_ledger([{"repo": REPO, "pr": n, "head": str(n % 10) * 40, "status": "held",
                            "ts": "2026-01-01T00:00:00Z"} for n in nums])
        stub = {"STUB_DIRECT_JSON": json.dumps([direct_entry(n, "alice", f"2026-01-0{n - 500}T00:00:00Z") for n in nums]),
                "STUB_TEAM_JSON": json.dumps([direct_entry(510, "carol", "2026-01-05T00:00:00Z")])}
        for n in nums + [510]:
            stub[f"STUB_PR_{n}_JSON"] = json.dumps(pr_json(n, "alice" if n < 510 else "carol", str(n % 10) * 40))
            stub[f"STUB_REVIEWS_{n}_JSON"] = "[]"
        return self.run_scan(self.env(**stub))

    def test_lower_prio_eligible_row_is_never_cut_by_max_rows_when_prios_beyond_one(self):
        # prios [1,3], more prio-1 rows than max_rows: the prio-3 row that took a max_per_tick slot is shown
        # (trailer + pending_auto carry it) while the table still reads in prio order
        r = self._held_direct_plus_team(max_rows=2, max_per_tick=1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        shown = [x["pr"] for x in self.queue()[:2]]
        self.assertIn(510, shown, self.queue())
        self.assertTrue(self.row(510)["auto_comment"]["eligible"])
        self.assertEqual([x["prio"] for x in self.queue()[:2]], [1, 3])   # shown set stays in prio order
        self.assertEqual(len(self.queue()), 4)                           # cut rows still follow
        self.assertIn(" shown=2 ", r.stdout)
        self.assertIn(" auto_comment=1 ", r.stdout)
        self.assertIn(" pending_auto=1 ", r.stdout)

    def test_more_eligible_rows_than_max_rows_still_count_in_pending_auto(self):
        # max_per_tick (3) > max_rows (1): the eligible rows past max_rows are cut, but never silently;
        # the row shown is the oldest slot holder (601), not the newest
        self.write_config(prios=[1], max_per_tick=3)
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["max_rows"] = 1
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        nums = [601, 602, 603]   # 601 oldest request ... 603 newest; the PR's own updated_at follows the same order
        stub = {"STUB_DIRECT_JSON": json.dumps([direct_entry(n, "alice", f"2026-01-0{n - 600}T00:00:00Z") for n in nums])}
        for n in nums:
            stub[f"STUB_PR_{n}_JSON"] = json.dumps(pr_json(n, "alice", str(n % 10) * 40, updated_at=f"2026-01-0{n - 600}T00:00:00Z"))
            stub[f"STUB_REVIEWS_{n}_JSON"] = "[]"
        r = self.run_scan(self.env(**stub))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(" shown=1 ", r.stdout)
        self.assertIn(" pending_auto=3 ", r.stdout)
        self.assertEqual([x["pr"] for x in self.queue()][0], 601, [x["pr"] for x in self.queue()])

    def test_failed_union_counts_into_errors_and_is_not_a_clean_tick(self):
        # a ledger line that is valid JSON but not an object makes the union jq fail: `FAIL union`, errors>0
        self.write_config(prios=[1], max_per_tick=1)
        self.state_dir.joinpath("ledger.jsonl").write_text("5\n")
        r = self.run_scan(self._two_direct())
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r" errors=[1-9]")
        self.assertNotRegex(r.stdout, r" errors=0 ")
        errs = list((self.tmp / "scanout" / "latest").glob("errors.txt"))
        self.assertTrue(errs and "FAIL union" in errs[0].read_text(), errs)

    def _unreadable_ledger_sweep(self, extra_lines: list):
        # the verifier's case: a held row for #401 that lacks `head` (the old writer accepted it), a fresh #402
        self.write_config(prios=[1], max_per_tick=3)
        lines = [json.dumps({"repo": REPO, "pr": 401, "status": "held", "ts": "2026-01-04T00:00:00Z"})] + extra_lines
        self.state_dir.joinpath("ledger.jsonl").write_text("".join(ln + "\n" for ln in lines))
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([direct_entry(401, "alice", "2026-01-03T00:00:00Z"),
                                         direct_entry(402, "bob", "2026-01-02T00:00:00Z")]),
            STUB_PR_401_JSON=json.dumps(pr_json(401, "alice", "4" * 40)), STUB_REVIEWS_401_JSON="[]",
            STUB_PR_402_JSON=json.dumps(pr_json(402, "bob", "5" * 40)), STUB_REVIEWS_402_JSON="[]")
        return self.run_scan(env, "--brief")

    def _assert_nothing_unattended(self, r):
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotRegex(r.stdout, r"\*\*AUTO-COMMENT\*\* \(\w+\) · \[")
        self.assertNotRegex(r.stdout, r"\*\*Auto\*\* \(\w+\) · \[")
        self.assertRegex(r.stderr, r" auto=0 ")
        self.assertRegex(r.stderr, r" auto_comment=0 ")
        self.assertRegex(r.stderr, r" pending_auto=0 ")
        self.assertIn("the ledger is unreadable", r.stdout)
        for row in self.queue():
            self.assertFalse((row.get("auto") or {}).get("eligible"), row)
            self.assertFalse(row["auto_comment"]["eligible"], row)

    def test_a_ledger_row_without_head_lists_no_unattended_row_and_counts_no_auto_work(self):
        self._assert_nothing_unattended(self._unreadable_ledger_sweep([]))

    def test_an_added_empty_object_line_changes_nothing(self):
        self._assert_nothing_unattended(self._unreadable_ledger_sweep(["{}"]))

    def test_a_clean_ledger_still_lists_the_eligible_row(self):
        self.write_config(prios=[1], max_per_tick=3)
        self.write_ledger([{"repo": REPO, "pr": 401, "head": "4" * 40, "status": "held", "ts": "2026-01-04T00:00:00Z"}])
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([direct_entry(401, "alice", "2026-01-03T00:00:00Z"),
                                         direct_entry(402, "bob", "2026-01-02T00:00:00Z")]),
            STUB_PR_401_JSON=json.dumps(pr_json(401, "alice", "4" * 40)), STUB_REVIEWS_401_JSON="[]",
            STUB_PR_402_JSON=json.dumps(pr_json(402, "bob", "5" * 40)), STUB_REVIEWS_402_JSON="[]")
        r = self.run_scan(env, "--brief")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"\*\*AUTO-COMMENT\*\* \(\w+\) · \[widgets#402\]|\*\*AUTO-COMMENT\*\* \(\w+\) · \[#402\]")
        self.assertNotIn("the ledger is unreadable", r.stdout)

    def test_skill_noop_rule_requires_new_zero_and_pending_auto_zero(self):
        # DW-3: the fork answers NO-OP from SKILL.md step 3; its rule must need both counts the script emits
        text = (KIT / "skills" / "pr-scan" / "SKILL.md").read_text()
        step = next(ln for ln in text.splitlines() if "NO-OP vs brief" in ln)
        self.assertIn("`new=0`", step)
        self.assertIn("`pending_auto=0`", step)
        self.assertRegex(step, r"`new=0`\s+\*\*and\*\*\s+`pending_auto=0`")
        self.assertIn("answer with the single word `NO-OP`", step)

    def test_pending_auto_zero_when_nothing_is_owed(self):
        # DW-3: new=0 and pending_auto=0 is the NO-OP tick (SKILL.md step 3)
        self.write_config(prios=[1], max_per_tick=1)
        self.write_ledger([
            {"repo": REPO, "pr": 201, "head": "e" * 40, "status": "surfaced", "kind": "new", "ts": "2026-01-04T00:00:00Z"},
            {"repo": REPO, "pr": 201, "head": "e" * 40, "status": "held", "ts": "2026-01-04T00:00:00Z"},
        ])
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([direct_entry(201, "alice", "2026-01-03T00:00:00Z")]),
            STUB_PR_201_JSON=json.dumps(pr_json(201, "alice", "e" * 40)),
            STUB_REVIEWS_201_JSON="[]",
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(" new=0 ", r.stdout)
        self.assertIn(" pending_auto=0 ", r.stdout)

    # --- mode off (the kit default): the gate never marks anything eligible ---

    def test_mode_off_never_marks_eligible(self):
        self.write_config(mode="off", prios=[1])
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([direct_entry(105, "alice", "2026-01-02T00:00:00Z")]),
            STUB_PR_105_JSON=json.dumps(pr_json(105, "alice", "1" * 40)),
            STUB_REVIEWS_105_JSON="[]",
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row = self.row(105)
        self.assertFalse(row["auto_comment"]["eligible"])
        self.assertIn("auto_comment=0", r.stdout)

    # --- a head already `shadow_comment`-decided is fully "done" for this path, the same way a
    # `shadow_approve` head already is (PR#373 review): it must not resurface as `kind=new` and steal a
    # `max_per_tick` slot a fresh direct request needs ---

    def test_shadow_comment_row_is_dropped_and_never_counts_toward_cap(self):
        self.write_config(prios=[1], max_per_tick=1)
        shadow_head = "2" * 40
        fresh_head = "3" * 40
        self.write_ledger([{"repo": REPO, "pr": 301, "head": shadow_head, "status": "shadow_comment",
                             "ts": "2026-01-01T00:00:00Z"}])
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([
                direct_entry(301, "alice", "2026-01-03T00:00:00Z"),   # newer — processed first, already shadow-decided
                direct_entry(302, "bob", "2026-01-02T00:00:00Z"),
            ]),
            STUB_PR_301_JSON=json.dumps(pr_json(301, "alice", shadow_head)),
            STUB_REVIEWS_301_JSON="[]",
            STUB_PR_302_JSON=json.dumps(pr_json(302, "bob", fresh_head)),
            STUB_REVIEWS_302_JSON="[]",
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        nums = [row["pr"] for row in self.queue()]
        self.assertNotIn(301, nums, self.queue())        # dropped like shadow_approve — done for this head
        row302 = self.row(302)
        self.assertTrue(row302["auto_comment"]["eligible"], row302["auto_comment"])  # cap slot not stolen

    # `auto_approved_clean` (approve_on_clean live) is terminal for the head the same way
    def test_clean_approve_row_is_dropped_and_counted_in_done(self):
        self.write_config(prios=[1], max_per_tick=1)
        shadow_head = "2" * 40
        status = "auto_approved_clean"
        fresh_head = "3" * 40
        self.write_ledger([{"repo": REPO, "pr": 301, "head": shadow_head, "status": status,
                             "ts": "2026-01-01T00:00:00Z"}])
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([
                direct_entry(301, "alice", "2026-01-03T00:00:00Z"),   # newer — processed first, already shadow-decided
                direct_entry(302, "bob", "2026-01-02T00:00:00Z"),
            ]),
            STUB_PR_301_JSON=json.dumps(pr_json(301, "alice", shadow_head)),
            STUB_REVIEWS_301_JSON="[]",
            STUB_PR_302_JSON=json.dumps(pr_json(302, "bob", fresh_head)),
            STUB_REVIEWS_302_JSON="[]",
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        nums = [row["pr"] for row in self.queue()]
        self.assertNotIn(301, nums, self.queue())        # dropped like shadow_comment — done for this head
        row302 = self.row(302)
        self.assertTrue(row302["auto_comment"]["eligible"], row302["auto_comment"])  # cap slot not stolen
        self.assertRegex(r.stdout, r"done=1\b")  # counted in the summary line

    # --- `shadow_approve_clean` alone is not done: shadow posts the COMMENT beside it, and only that
    # COMMENT's `auto_commented` row ends the head — a verdict row with no COMMENT must not swallow the post
    def test_shadow_approve_clean_alone_keeps_the_row_eligible(self):
        self.write_config(prios=[1])
        head = "4" * 40
        self.write_ledger([{"repo": REPO, "pr": 303, "head": head, "status": "shadow_approve_clean",
                            "ts": "2026-01-01T00:00:00Z"}])
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([direct_entry(303, "alice", "2026-01-02T00:00:00Z")]),
            STUB_PR_303_JSON=json.dumps(pr_json(303, "alice", head)),
            STUB_REVIEWS_303_JSON="[]",
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row = self.row(303)
        self.assertTrue(row["auto_comment"]["eligible"], row["auto_comment"])
        self.assertRegex(r.stdout, r"done=0\b")

    # --- a push after an unattended APPROVE is a re-review of our own verdict, never a fresh `C` row
    def test_push_after_auto_approved_clean_is_re_review_not_c(self):
        self.write_config(prios=[1])
        old_head = "8" * 40
        new_head = "9" * 40
        self.write_ledger([{"repo": REPO, "pr": 304, "head": old_head, "status": "auto_approved_clean",
                            "ts": "2026-01-01T00:00:00Z"}])
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([direct_entry(304, "alice", "2026-01-02T00:00:00Z")]),
            STUB_PR_304_JSON=json.dumps(pr_json(304, "alice", new_head)),
            STUB_REVIEWS_304_JSON=json.dumps([
                {"user": {"login": ME}, "state": "APPROVED", "body": "Checked: nothing to flag.", "commit_id": old_head},
            ]),
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row = self.row(304)
        self.assertEqual(row["kind"], "re_review")
        self.assertFalse(row["auto_comment"]["eligible"], row["auto_comment"])
        self.assertEqual(row["auto_comment"]["reason"], "re-review")

    # --- a head already `held` (an `on_stop: hold` STOP decision) must stay an ordinary queue row for the
    # next interactive `pr-review` walk, but must never be re-flagged `C` or counted toward `max_per_tick`
    # again until the head changes (PR#373 review) ---

    def test_held_row_stays_visible_but_is_never_reflagged_or_counted(self):
        self.write_config(prios=[1], max_per_tick=1)
        held_head = "4" * 40
        fresh_head = "5" * 40
        self.write_ledger([{"repo": REPO, "pr": 401, "head": held_head, "status": "held",
                             "ts": "2026-01-01T00:00:00Z"}])
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([
                direct_entry(401, "alice", "2026-01-03T00:00:00Z"),   # newer — processed first, already held
                direct_entry(402, "bob", "2026-01-02T00:00:00Z"),
            ]),
            STUB_PR_401_JSON=json.dumps(pr_json(401, "alice", held_head)),
            STUB_REVIEWS_401_JSON="[]",
            STUB_PR_402_JSON=json.dumps(pr_json(402, "bob", fresh_head)),
            STUB_REVIEWS_402_JSON="[]",
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row401 = self.row(401)   # still an ordinary row — the interactive walk still needs to see it
        self.assertFalse(row401["auto_comment"]["eligible"])
        self.assertEqual(row401["auto_comment"]["reason"], "held")
        row402 = self.row(402)
        self.assertTrue(row402["auto_comment"]["eligible"], row402["auto_comment"])  # cap slot not stolen

    # --- a head with an `uncertain` row (submit-review.sh exit 7): the review may have landed, so no runner
    # starts again; it stays an ordinary row, reads needs_you, and is not pending auto work ---

    def _scan_uncertain(self, uncertain_head: str, head: str, reviews=None):
        self.write_config(prios=[1], max_per_tick=2)
        self.write_ledger([{"repo": REPO, "pr": 501, "head": uncertain_head, "status": "uncertain",
                            "event": "COMMENT", "ts": "2026-01-01T00:00:00Z"}])
        env = self.env(
            STUB_DIRECT_JSON=json.dumps([direct_entry(501, "alice", "2026-01-03T00:00:00Z")]),
            STUB_PR_501_JSON=json.dumps(pr_json(501, "alice", head)),
            STUB_REVIEWS_501_JSON=json.dumps(reviews or []),
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_uncertain_head_is_not_eligible_not_pending_and_needs_you(self):
        head = "6" * 40
        r = self._scan_uncertain(head, head)
        row = self.row(501)
        self.assertFalse(row["auto_comment"]["eligible"], row["auto_comment"])
        self.assertEqual(row["auto_comment"]["reason"], "uncertain")
        self.assertEqual(row["state"], "uncertain")
        self.assertEqual(row["section"], "Needs you")
        self.assertIn(" auto_comment=0 ", r.stdout)
        self.assertIn(" pending_auto=0 ", r.stdout)

    def test_uncertain_head_with_our_review_listed_follows_the_existing_rule(self):
        head = "6" * 40
        self._scan_uncertain(head, head, reviews=[my_review("APPROVED", head, 5010)])
        row = self.row(501)
        self.assertFalse(row["auto_comment"]["eligible"])
        self.assertEqual(row["auto_comment"]["reason"], "already reviewed")   # the existing rule wins
        self.assertEqual(row["state"], "watching")

    def test_uncertain_row_on_an_older_head_does_not_block_the_new_head(self):
        r = self._scan_uncertain("6" * 40, "7" * 40)
        row = self.row(501)
        self.assertTrue(row["auto_comment"]["eligible"], row["auto_comment"])
        self.assertIn(" pending_auto=1 ", r.stdout)

    # --- the trivial auto-approve (A) path: the same uncertain head is never an A row either ---

    def _scan_a_path(self, event: str, uncertain_head: str, head: str):
        self.write_config(prios=[1], max_per_tick=2)
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["auto_approve"] = {"mode": "live", "bot_authors": [], "max_files": 10, "max_lines": 200}
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        self.write_ledger([{"repo": REPO, "pr": 502, "head": uncertain_head, "status": "uncertain",
                            "event": event, "ts": "2026-01-01T00:00:00Z"}])
        env = self.env(
            use_py_shim=True,
            STUB_DIRECT_JSON=json.dumps([direct_entry(502, "alice", "2026-01-03T00:00:00Z")]),
            STUB_PR_502_JSON=json.dumps(pr_json(502, "alice", head)),
            STUB_REVIEWS_502_JSON="[]",
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_uncertain_approve_row_is_not_auto_approve_eligible(self):
        head = "8" * 40
        r = self._scan_a_path("APPROVE", head, head)
        row = self.row(502)
        self.assertFalse(row["auto"]["eligible"], row["auto"])
        self.assertIn("uncertain", " ".join(row["auto"]["reasons"]))
        self.assertIn(" auto=0 ", r.stdout)
        self.assertEqual(row["auto_comment"]["reason"], "uncertain")

    def test_uncertain_comment_row_is_not_auto_approve_eligible(self):
        head = "8" * 40
        r = self._scan_a_path("COMMENT", head, head)
        row = self.row(502)
        self.assertFalse(row["auto"]["eligible"], row["auto"])
        self.assertIn(" auto=0 ", r.stdout)

    def test_uncertain_row_on_an_older_head_leaves_the_new_head_auto_approve_eligible(self):
        r = self._scan_a_path("APPROVE", "8" * 40, "9" * 40)
        row = self.row(502)
        self.assertTrue(row["auto"]["eligible"], row["auto"])
        self.assertIn(" auto=1 ", r.stdout)

    # --- a posted row on the head wins over `uncertain` and `post_failed` on both gates (row-state.py 5c, 5d): a person
    # who posted from the interactive walk cleared the head. A follow-up row (an author reply in our thread) is the one
    # that still carries an A result after such a post ---

    def _scan_posted(self, ledger: list, reviews=None):
        self._run_posted(ledger, reviews)
        return self.row(503)

    def _run_posted(self, ledger: list, reviews=None):
        self.write_config(prios=[1], max_per_tick=2)
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["auto_approve"] = {"mode": "live", "bot_authors": [], "max_files": 10, "max_lines": 200}
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        self.write_ledger([{"repo": REPO, "pr": 503, "ts": "2026-01-01T00:00:00Z", **e} for e in ledger])
        env = self.env(
            use_py_shim=True,
            STUB_DIRECT_JSON=json.dumps([direct_entry(503, "alice", "2026-01-03T00:00:00Z")]),
            STUB_PR_503_JSON=json.dumps(pr_json(503, "alice", "a" * 40)),
            STUB_REVIEWS_503_JSON=json.dumps(reviews or []),
            STUB_GRAPHQL_503_JSON=json.dumps(follow_up_threads(ME, "alice")),
        )
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_posted_row_on_the_head_clears_post_failed_on_the_a_gate(self):
        # the C gate is already stopped by the follow-up (or done) rule on such a head: the change shows on A only
        head = "a" * 40
        row = self._scan_posted([{"head": head, "status": "post_failed", "event": "APPROVE", "rc": 1, "error": "HTTP 422"},
                                 {"head": head, "status": "reviewed", "event": "COMMENT", "review_id": 9}])
        self.assertEqual(row["kind"], "follow_up", row)
        self.assertNotIn("post failed on this head", row["auto"]["reasons"], row["auto"])
        self.assertEqual(row["auto_comment"]["reason"], "follow-up")
        self.assertEqual(row["ledger"], "reviewed")

    def test_our_review_listed_on_the_head_clears_uncertain_on_the_a_gate(self):
        head = "a" * 40
        row = self._scan_posted([{"head": head, "status": "uncertain", "event": "APPROVE"}],
                                reviews=[my_review("COMMENTED", head, 5031)])
        self.assertEqual(row["kind"], "follow_up", row)
        self.assertNotIn("post uncertain on this head", row["auto"]["reasons"], row["auto"])

    def test_a_posted_row_on_an_older_head_leaves_post_failed_blocking(self):
        head, old = "a" * 40, "b" * 40
        row = self._scan_posted([{"head": head, "status": "post_failed", "event": "APPROVE", "rc": 1, "error": "HTTP 422"},
                                 {"head": old, "status": "reviewed", "event": "COMMENT", "review_id": 9}])
        self.assertEqual(row["kind"], "new", row)
        self.assertFalse(row["auto"]["eligible"], row["auto"])
        self.assertIn("post failed on this head", row["auto"]["reasons"])
        self.assertEqual(row["auto_comment"], {"eligible": False, "reason": "post failed"})
        self.assertEqual(row["state"], "post_failed")

    def test_a_posted_row_on_an_older_head_leaves_uncertain_blocking(self):
        head, old = "a" * 40, "b" * 40
        row = self._scan_posted([{"head": head, "status": "uncertain", "event": "APPROVE"},
                                 {"head": old, "status": "auto_commented", "event": "COMMENT", "review_id": 9}])
        self.assertFalse(row["auto"]["eligible"], row["auto"])
        self.assertIn("post uncertain on this head", row["auto"]["reasons"])
        self.assertEqual(row["auto_comment"], {"eligible": False, "reason": "uncertain"})

    def test_a_shadow_comment_row_beside_post_failed_gives_no_unattended_row(self):
        head = "a" * 40   # a shadow row posted nothing and is not a posted row; the head is done for the sweep
        self._run_posted([{"head": head, "status": "post_failed", "event": "APPROVE", "rc": 1, "error": "HTTP 422"},
                          {"head": head, "status": "shadow_comment", "event": "COMMENT"}])
        self.assertEqual([r for r in self.queue() if r["pr"] == 503], [])

    def test_a_posted_row_on_the_head_leaves_held_stopping_the_a_gate(self):
        head = "a" * 40
        row = self._scan_posted([{"head": head, "status": "held", "event": "COMMENT"},
                                 {"head": head, "status": "reviewed", "event": "COMMENT", "review_id": 9}])
        self.assertFalse(row["auto"]["eligible"], row["auto"])
        self.assertEqual(row["auto"]["reasons"], ["held on this head"])

    def test_a_reviewed_ledger_row_after_uncertain_clears_it_on_the_a_gate(self):
        head = "a" * 40   # no review of ours listed (the reviews list lags): the ledger row alone clears it
        row = self._scan_posted([{"head": head, "status": "uncertain", "event": "APPROVE"},
                                 {"head": head, "status": "reviewed", "event": "COMMENT", "review_id": 9}])
        self.assertNotIn("post uncertain on this head", row["auto"]["reasons"], row["auto"])


def my_review(state: str, head: str, review_id: int) -> dict:
    return {"id": review_id, "user": {"login": ME}, "state": state, "body": "", "commit_id": head}


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class ClaimedRows(ScanHarness, unittest.TestCase):
    """#784: a row another live session claims in its `prs.tsv` is left out of the C cap; a stale, ended or unreadable claim
    changes nothing (the row is treated as it was before claims existed)."""

    def claim(self, num: int, session: str = "lane-x", hours: float = 0.5, status: str = "active", row: str = "") -> None:
        from datetime import datetime, timedelta, timezone
        hb = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        sess = self.tmp / "ws" / ".context" / "sessions"
        (sess / session).mkdir(parents=True, exist_ok=True)
        sess.joinpath(f"{session}.md").write_text(f"---\nsession: {session}\nstatus: {status}\nheartbeat: {hb}\n---\n\n# Session\n")
        sess.joinpath(session, "prs.tsv").write_text(
            "repo\tpr\thead7\tstate\tticket\trole\n" + (row or f"{REPO}\t{num}\t\tclaimed\t\treview") + "\n")

    def two(self):
        return AutoCommentGate._two_direct(self)

    def test_a_claimed_row_takes_no_c_slot_and_the_next_row_gets_it(self):
        # DW-2: 202 is the older request and would take the one slot; its claim passes the slot to 201
        self.write_config(prios=[1], max_per_tick=1)
        self.claim(202)
        r = self.run_scan(self.two())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row201, row202 = self.row(201), self.row(202)
        self.assertTrue(row201["auto_comment"]["eligible"], row201["auto_comment"])
        self.assertFalse(row202["auto_comment"]["eligible"])
        self.assertEqual(row202["auto_comment"]["reason"], "claimed by lane-x")
        self.assertEqual(row202["claimed_by"], "lane-x")
        self.assertEqual(row201["claimed_by"], "")

    def test_a_stale_an_ended_and_a_garbled_claim_leave_the_cap_as_it_was(self):
        self.write_config(prios=[1], max_per_tick=1)
        for kw in ({"hours": 13}, {"status": "ended"}, {"row": f"{REPO}\t202\t\tclaimed\t\tnonsense"}):
            with self.subTest(**kw):
                self.claim(202, **kw)
                r = self.run_scan(self.two())
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertTrue(self.row(202)["auto_comment"]["eligible"], self.row(202)["auto_comment"])
                self.assertEqual(self.row(202)["claimed_by"], "")
                self.assertIn("max_per_tick", self.row(201)["auto_comment"]["reason"])

    def test_a_claims_reader_that_fails_reads_as_no_claim_and_the_sweep_stays_clean(self):
        self.write_config(prios=[1], max_per_tick=1)
        self.claim(202)
        shim = '#!/usr/bin/env bash\ncase "$*" in *session_claims.py*) echo boom >&2; exit 1;; esac\nexec "__REAL_PYTHON3__" "$@"\n'
        r = self.run_scan(self.env(use_py_shim=True, py_shim=shim, **{k: v for k, v in self.two().items() if k.startswith("STUB_")}))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.row(202)["auto_comment"]["eligible"], self.row(202)["auto_comment"])

    def _three_a_and_c(self, max_rows: int = 2):
        """Three direct rows, all A-eligible (auto_approve live, trivial-check shimmed), one C slot, `max_rows` shown."""
        self.write_config(prios=[1], max_per_tick=1)
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["max_rows"] = max_rows
        cfg["auto_approve"] = {"mode": "live", "bot_authors": [], "max_files": 10, "max_lines": 200}
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        stub = {"STUB_DIRECT_JSON": json.dumps([direct_entry(301, "alice", "2026-01-04T00:00:00Z"),
                                                 direct_entry(302, "bob", "2026-01-03T00:00:00Z"),
                                                 direct_entry(303, "carol", "2026-01-02T00:00:00Z")])}
        for n, a in ((301, "alice"), (302, "bob"), (303, "carol")):
            stub.update({f"STUB_PR_{n}_JSON": json.dumps(pr_json(n, a, str(n % 10) * 40)), f"STUB_REVIEWS_{n}_JSON": "[]"})
        return self.env(use_py_shim=True, **stub)

    def _cut(self, env, m: int = 2):
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        q = self.queue()
        return q, [x["pr"] for x in q[:m]], [x["pr"] for x in q[:m] if (x.get("auto") or {}).get("eligible")]

    def test_a_claim_never_moves_the_shown_cut_or_the_auto_approve_list_and_its_slot_stays_shown(self):
        # BLOCK-1 of the pre-ready review: 303 holds the one C slot; claimed, it must not fall out of the cut (and pull 301
        # in, A-eligible), and its slot goes to 302, the next SHOWN row, never to 301, which the cut hides
        env = self._three_a_and_c()
        _, shown0, auto0 = self._cut(env)
        self.assertEqual((shown0, auto0), ([303, 302], [303, 302]))
        self.claim(303)
        q, shown1, auto1 = self._cut(env)
        self.assertEqual((shown1, auto1), (shown0, auto0))
        by = {x["pr"]: x for x in q}
        self.assertEqual(by[303]["auto_comment"], {"eligible": False, "reason": "claimed by lane-x"})
        self.assertEqual(by[302]["auto_comment"], {"eligible": True, "reason": ""})
        self.assertEqual(by[301]["auto_comment"]["reason"], "max_per_tick reached")
        self.assertNotIn("ac_pre", by[302])

    def test_an_empty_claim_file_and_the_callers_own_claim_give_the_queue_of_no_claim(self):
        env = self._three_a_and_c()
        base, _, _ = self._cut(env)
        strip = lambda q: [{k: v for k, v in x.items() if k != "claimed_by"} for x in q]  # noqa: E731
        sess = self.tmp / "ws" / ".context" / "sessions"
        self.claim(303, row="")
        sess.joinpath("lane-x", "prs.tsv").write_text("repo\tpr\thead7\tstate\tticket\trole\n")
        with self.subTest("header-only prs.tsv"):
            self.assertEqual(strip(self._cut(env)[0]), strip(base))
        self.claim(303)
        doc = sess / "lane-x.md"
        doc.write_text(doc.read_text().replace("status: active", "status: active\nsession_id: sid-own"))
        with self.subTest("the caller's own claim"):
            q = self._cut({**env, "CLAUDE_CODE_SESSION_ID": "sid-own"})[0]
            self.assertEqual(strip(q), strip(base))
            self.assertEqual({x["claimed_by"] for x in q}, {""})

    def test_pending_auto_does_not_count_a_claimed_row(self):
        self.write_config(prios=[1], max_per_tick=3)
        self.claim(202)
        r = self.run_scan(self.two())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(" pending_auto=1 ", r.stdout)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class ReviewedHeadRows(ScanHarness, unittest.TestCase):
    """A head that already carries our review, with no reply waiting on us: the row stays in the queue
    as `kind=done` while our verdict stands, once for a review the kit posted, and drops otherwise."""

    def sweep_env(self, entries: dict, **stub) -> dict:
        """entries: pr number -> (head, my reviews on it); every PR arrives via the repo sweep."""
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["sweep_repos"] = [REPO]
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        sweep = [{"number": n, "updatedAt": "2099-01-01T00:00:00Z", "isDraft": False,
                  "author": {"login": "alice", "is_bot": False}, "headRefOid": head}
                 for n, (head, _) in entries.items()]
        env = {"STUB_SWEEP_JSON": json.dumps(sweep)}
        for n, (head, reviews) in entries.items():
            env[f"STUB_PR_{n}_JSON"] = json.dumps(pr_json(n, "alice", head, updated_at="2099-01-01T00:00:00Z"))
            env[f"STUB_REVIEWS_{n}_JSON"] = json.dumps(reviews)
        env.update(stub)
        return self.env(**env)

    def test_our_verdict_on_the_current_head_keeps_the_row_as_watching(self):
        self.write_config(prios=[1])
        h1, h2, h3 = "a" * 40, "b" * 40, "c" * 40
        env = self.sweep_env({
            701: (h1, [my_review("APPROVED", h1, 7001)]),
            702: (h2, [my_review("CHANGES_REQUESTED", h2, 7002)]),
            703: (h3, []),
        })
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for num, label in ((701, "watching (you approved)"), (702, "watching (you requested changes)")):
            row = self.row(num)
            self.assertEqual((row["kind"], row["prio"], row["section"], row["state_label"]),
                             ("done", 6, "Watching", label), row)
            self.assertFalse(row["auto_comment"]["eligible"])
        self.assertEqual(self.row(703)["section"], "New — not started")
        self.assertEqual([row["pr"] for row in self.queue()][0], 703)   # a reviewed row never outranks an open one
        self.assertIn(" new=1 ", r.stdout)                              # only the unreviewed PR counts as new
        # the main session's step, not the sweep's: marks this run's shown rows as surfaced
        m = self.mark_only(env)
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        # still open, same heads: the next sweep keeps watching them and has nothing new to report
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.row(701)["section"], "Watching")
        self.assertIn(" new=0 ", r.stdout)

    def test_a_reviewed_head_alone_is_not_news(self):
        self.write_config(prios=[1])
        head = "d" * 40
        r = self.run_scan(self.sweep_env({704: (head, [my_review("APPROVED", head, 7004)])}))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.row(704)["section"], "Watching")
        self.assertIn(" new=0 ", r.stdout)   # the fork answers NO-OP: our own review is not a reason for a brief

    def test_a_kit_posted_comment_is_handled_once_then_dropped(self):
        self.write_config(prios=[1])
        head, other = "e" * 40, "f" * 40
        self.write_ledger([{"repo": REPO, "pr": 705, "head": head, "status": "auto_commented", "event": "COMMENT",
                            "review_id": 7005, "comments": 2, "ts": "2026-01-01T00:00:00Z"}])
        env = self.sweep_env({705: (head, [my_review("COMMENTED", head, 7005)]), 706: (other, [])})
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row = self.row(705)
        self.assertEqual((row["kind"], row["section"], row["state_label"]),
                         ("done", "Handled this tick", "handled (review #7005)"), row)
        m = self.mark_only(env)
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        r = self.run_scan(env)   # shown and marked above: this sweep drops it as done
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(705, [row["pr"] for row in self.queue()], self.queue())
        self.assertIn("done=1 ", r.stdout)

    def test_a_comment_posted_outside_the_kit_still_drops_as_done(self):
        self.write_config(prios=[1])
        head = "1" * 40
        r = self.run_scan(self.sweep_env({707: (head, [my_review("COMMENTED", head, 7007)])}))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.queue(), [])
        self.assertIn("done=1 ", r.stdout)

    def test_a_reply_in_our_thread_outranks_the_verdict_we_left(self):
        self.write_config(prios=[1])
        head = "2" * 40
        env = self.sweep_env({708: (head, [my_review("CHANGES_REQUESTED", head, 7008)])},
                             STUB_GRAPHQL_708_JSON=json.dumps(follow_up_threads(ME, "alice")))
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        row = self.row(708)
        self.assertEqual((row["kind"], row["section"], row["state_label"]),
                         ("follow_up", "Needs you", "needs you (author replied)"), row)

    def test_a_failing_row_state_is_a_counted_sweep_error(self):
        self.write_config(prios=[1])
        env = self.sweep_env({709: ("3" * 40, [])})
        shim_env = self.env(use_py_shim=True, py_shim=PY_SHIM_ROW_STATE_FAILS)
        env["PATH"] = shim_env["PATH"]
        r = self.run_scan(env)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("errors=1 ", r.stdout)
        errors = (self.tmp / "scanout" / "latest" / "errors.txt").read_text()
        self.assertIn("FAIL row-state", errors)
        self.assertIn("boom", errors)
        self.assertEqual(self.row(709)["kind"], "new")   # the queue itself survives, without a section
        self.assertNotIn("section", self.row(709))


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class SweepLeavesTheLedgerAlone(ScanHarness, unittest.TestCase):
    """The sweep (`pr-scan.sh` with no `--mark-only`) is read-only against the ledger — the one write
    this skill causes moves to the separate `--mark-only` step, run by the main session, never the
    (forked, read-only) sweep itself."""

    def test_a_sweep_with_new_rows_does_not_touch_the_ledger(self):
        self.write_config(prios=[1])
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["sweep_repos"] = [REPO]
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        env = self.env(STUB_SWEEP_JSON=json.dumps([
            {"number": 801, "updatedAt": "2099-01-01T00:00:00Z", "isDraft": False,
             "author": {"login": "alice", "is_bot": False}, "headRefOid": "9" * 40},
        ]), STUB_PR_801_JSON=json.dumps(pr_json(801, "alice", "9" * 40, updated_at="2099-01-01T00:00:00Z")),
            STUB_REVIEWS_801_JSON=json.dumps([]))
        ledger_path = self.state_dir / "ledger.jsonl"
        self.assertFalse(ledger_path.exists())            # nothing seeded it before the sweep runs
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(" new=1 ", r.stdout)               # the sweep did find a new, unsurfaced row …
        self.assertEqual(ledger_path.read_text(), "")    # … and still never wrote it

    def test_mark_only_is_the_only_thing_that_writes(self):
        self.write_config(prios=[1])
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["sweep_repos"] = [REPO]
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        env = self.env(STUB_SWEEP_JSON=json.dumps([
            {"number": 802, "updatedAt": "2099-01-01T00:00:00Z", "isDraft": False,
             "author": {"login": "alice", "is_bot": False}, "headRefOid": "8" * 40},
        ]), STUB_PR_802_JSON=json.dumps(pr_json(802, "alice", "8" * 40, updated_at="2099-01-01T00:00:00Z")),
            STUB_REVIEWS_802_JSON=json.dumps([]))
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ledger_path = self.state_dir / "ledger.jsonl"
        self.assertEqual(ledger_path.read_text(), "")
        m = self.mark_only(env)
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        rows = [json.loads(ln) for ln in ledger_path.read_text().splitlines() if ln.strip()]
        self.assertEqual([r["pr"] for r in rows], [802])
        self.assertEqual(rows[0]["status"], "surfaced")


if __name__ == "__main__":
    unittest.main()
