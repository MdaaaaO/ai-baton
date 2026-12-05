"""pr-scan.sh `--pr owner/name#n`: a sweep narrowed to the named PRs, for the re-review watch that
`pr-review/SKILL.md` offers (`pr-scan-monitor.sh --every 1800 --pr …`).

One stub `gh` (the one `test_pr_scan_auto_comment.py` uses, no network). Checked here: only the named PRs come back, also a PR no
search or sweep repo lists (DW-1); a watched PR with a new head after our review gives one `PR QUEUE` line and a quiet tick prints
nothing (DW-2); a `--pr` run keeps the enrichment-cache entries of the other PRs and does not repoint `latest` (DW-3); a named
row has the kind, section and label a full sweep gives it while both unattended gates stay closed; a bad key is a usage error.
Stdlib unittest. Run: make -C context-db test T=test_pr_scan_pr_filter."""
from __future__ import annotations
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.test_pr_scan_auto_comment import ScanHarness, PR_SCAN, REPO, ME, pr_json, direct_entry

MONITOR = PR_SCAN.parent / "pr-scan-monitor.sh"
T = "2026-01-02T00:00:00Z"
OLD, NEW = "a" * 40, "b" * 40


BASE = {"ref": "main", "repo": {"full_name": REPO}}


def key(n: int) -> str:
    return f"{REPO}#{n}"


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class PrFilter(ScanHarness, unittest.TestCase):

    def run_dir(self, r) -> Path:
        m = re.search(r" out=(\S+)", r.stdout)
        self.assertIsNotNone(m, r.stdout + r.stderr)
        return Path(m.group(1))

    def rows(self, r) -> dict:
        return {x["pr"]: x for x in json.loads((self.run_dir(r) / "queue.json").read_text())}

    def stubs(self) -> dict:
        reviewed = json.dumps([{"user": {"login": ME}, "state": "COMMENTED", "body": "x", "commit_id": OLD}])
        return dict(
            STUB_DIRECT_JSON=json.dumps([direct_entry(201, "alice", T), direct_entry(202, "alice", T)]),
            STUB_PR_201_JSON=json.dumps(pr_json(201, "alice", NEW)),
            STUB_PR_202_JSON=json.dumps(pr_json(202, "alice", NEW)),
            # 203 is listed by no search and no sweep repo, and its updated_at is older than `days`
            STUB_PR_203_JSON=json.dumps(pr_json(203, "bob", NEW, updated_at="2019-01-01T00:00:00Z", base=BASE)),
            STUB_REVIEWS_203_JSON=reviewed,
        )

    def test_only_the_named_prs_also_when_no_list_has_them(self):  # DW-1
        self.write_config()
        env = self.env(**self.stubs())
        full = self.run_scan(env)
        self.assertEqual(full.returncode, 0, full.stdout + full.stderr)
        self.assertEqual(sorted(self.rows(full)), [201, 202])
        self.log.write_text("")
        alone = self.run_scan(env, "--pr", key(203))   # one key: only that PR, though no search or sweep repo lists it
        self.assertEqual(alone.returncode, 0, alone.stdout + alone.stderr)
        self.assertEqual(sorted(self.rows(alone)), [203])
        self.assertEqual(self.rows(alone)[203]["src"], "sweep")
        self.assertEqual(self.rows(alone)[203]["kind"], "re_review")   # a stale, unlisted PR we reviewed on an older head
        one = self.run_scan(env, "--pr", key(201))
        self.assertEqual(one.returncode, 0, one.stdout + one.stderr)
        rows = self.rows(one)
        self.assertEqual(sorted(rows), [201])
        self.assertNotIn("pulls/202", self.log.read_text())  # no per-PR call for a PR the key list leaves out
        # the named listed row is the row a full sweep gives it, but for the two unattended gates
        f, o = self.rows(full)[201], rows[201]
        for k in ("src", "kind", "prio", "head"):
            self.assertEqual(f.get(k), o.get(k), k)
        # the label follows the C gate (auto|manual policy): closed here, so a row a full sweep labels `(auto)` reads `(manual)`
        self.assertEqual((f["state_label"], o["state_label"]), ("new (auto)", "new (manual)"))
        self.assertTrue(f["auto_comment"]["eligible"])
        self.assertFalse(o["auto_comment"]["eligible"])
        self.assertIn("--pr", o["auto_comment"]["reason"])
        # the watch run leaves `latest` on the full sweep
        self.assertEqual((self.tmp / "scanout" / "latest").resolve(), self.run_dir(full).resolve())

    def test_a_bad_key_is_a_usage_error(self):
        self.write_config()
        env = self.env(**self.stubs())
        for args in (("--pr",), ("--pr", "widgets#4"), ("--pr", f"{REPO}#0"), ("--pr", "other/widgets#4"), ("--pr", "acme/..#1"), ("--pr", f"{REPO}#12345678901"),
                     ("--pr", key(201), "--mark-only", "--run", str(self.tmp))):
            r = self.run_scan(env, *args)
            self.assertEqual(r.returncode, 2, (args, r.stdout, r.stderr))
        self.assertFalse(self.log.exists() and self.log.read_text().strip(), "a usage error makes no gh call")

    def monitor(self, env: dict, *pr):
        for st in self.state_dir.glob(".scan-monitor*.stamp"):
            st.unlink()
        args = [a for k in pr for a in ("--pr", k)]
        return subprocess.run(["bash", str(MONITOR), "--once", "--every", "60", *args],
                              env=env, capture_output=True, text=True, timeout=120)

    def test_watch_wakes_only_for_a_new_head(self):  # DW-2
        self.write_config(mode="off")
        reviewed = lambda head: json.dumps([{"user": {"login": ME}, "state": "COMMENTED", "body": "x", "commit_id": head}])
        env = self.env(
            STUB_PR_301_JSON=json.dumps(pr_json(301, "alice", NEW, base=BASE)), STUB_REVIEWS_301_JSON=reviewed(OLD),
            STUB_PR_302_JSON=json.dumps(pr_json(302, "alice", NEW, base=BASE)), STUB_REVIEWS_302_JSON=reviewed(NEW))
        first = self.monitor(env, key(301))
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        lines = first.stdout.splitlines()
        self.assertEqual(len(lines), 1, first.stdout)
        self.assertRegex(lines[0], r"^PR QUEUE: 1 new · pending_auto=0 · errors=0 — read the brief: cat '")
        again = self.monitor(env, key(301))   # announced and marked: the next tick is quiet
        self.assertEqual((again.returncode, again.stdout), (0, ""), again.stderr)
        quiet = self.monitor(env, key(302))   # our review stands on the head: nothing waits on us
        self.assertEqual((quiet.returncode, quiet.stdout), (0, ""), quiet.stderr)

    def test_other_cache_entries_stay(self):  # DW-3
        self.write_config()
        env = self.env(**self.stubs())
        full = self.run_scan(env)
        self.assertEqual(full.returncode, 0, full.stdout + full.stderr)
        cache = self.state_dir / "enrich-cache.json"
        before = json.loads(cache.read_text())["entries"]
        self.assertEqual(sorted(before), [key(201), key(202)])
        one = self.run_scan(env, "--pr", key(201), "--pr", key(203))
        self.assertEqual(one.returncode, 0, one.stdout + one.stderr)
        self.assertEqual(sorted(self.rows(one)), [201, 203])
        after = json.loads(cache.read_text())["entries"]
        self.assertEqual(after, before)   # 202 kept, nothing written for 203 (its `updatedAt` is unknown before the pull)

    def test_a_typed_key_in_another_case_reads_the_canonical_rows(self):  # the key comes from the pull
        self.write_config(mode="off")
        self.write_ledger([{"repo": REPO, "pr": 204, "head": NEW, "status": "skipped", "ts": T}])
        env = self.env(STUB_PR_204_JSON=json.dumps(pr_json(204, "alice", NEW, base=BASE)),
                       STUB_PR_205_JSON=json.dumps(pr_json(205, "alice", NEW, base=BASE)),
                       STUB_REVIEWS_205_JSON=json.dumps([{"user": {"login": ME}, "state": "COMMENTED", "body": "x", "commit_id": OLD}]))
        for k in (key(204), "ACME/Widgets#204"):
            r = self.run_scan(env, "--pr", k)
            self.assertEqual((r.returncode, sorted(self.rows(r))), (0, []), (k, r.stdout + r.stderr))   # a terminal head drops either way
        r = self.run_scan(env, "--pr", "ACME/Widgets#205")
        self.assertEqual(self.rows(r)[205]["repo"], REPO)   # the row carries the canonical repo, so a mark lands on it
        gone = self.run_scan(env, "--pr", f"{REPO}#9")   # the pull cannot be read: an error and a non-zero exit, not a row
        self.assertEqual((gone.returncode, sorted(self.rows(gone))), (1, []), gone.stdout + gone.stderr)

    def test_a_bot_typed_author_and_the_header_counters(self):
        self.write_config(mode="off")
        bot = pr_json(206, "renovate", NEW, base=BASE); bot["user"]["type"] = "Bot"
        env = self.env(STUB_PR_206_JSON=json.dumps(bot))
        r = self.run_scan(env, "--pr", key(206))
        self.assertEqual(sorted(self.rows(r)), [])
        self.assertIn("bots=1", r.stdout)

    def test_a_watch_tick_has_its_own_stamp_and_marks_what_it_announced(self):
        self.write_config(mode="off")
        reviewed = json.dumps([{"user": {"login": ME}, "state": "COMMENTED", "body": "x", "commit_id": OLD}])
        env = self.env(STUB_DIRECT_JSON=json.dumps([direct_entry(301, "alice", T)]),
                       STUB_PR_301_JSON=json.dumps(pr_json(301, "alice", NEW, base=BASE)), STUB_REVIEWS_301_JSON=reviewed)
        before = self.run_scan(env)
        self.assertIn(" new=1 ", before.stdout)
        watch = self.monitor(env, key(301))
        self.assertRegex(watch.stdout, r"^PR QUEUE: 1 new")
        self.assertTrue(any(self.state_dir.glob(".scan-monitor.pr-*.stamp")))
        self.assertFalse((self.state_dir / ".scan-monitor.stamp").exists())   # the full queue loop's stamp is untouched
        # a full queue loop armed right after the watch sweeps at once (the sheet's input), and counts the row as seen
        full = subprocess.run(["bash", str(MONITOR), "--once", "--every", "7200"], env=env, capture_output=True, text=True, timeout=120)
        self.assertNotIn("next in", full.stderr)
        self.assertIn(" new=0 ", full.stderr)   # the watch announced the row: it counts as seen in the queue
        ledger = (self.state_dir / "ledger.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(x)["status"] for x in ledger], ["surfaced"])
        quiet = self.monitor(env, key(301))   # nothing new: no line, and nothing more marked
        self.assertEqual(quiet.stdout, "")
        self.assertEqual((self.state_dir / "ledger.jsonl").read_text().splitlines(), ledger)


if __name__ == "__main__":
    unittest.main()
