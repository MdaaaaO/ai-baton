"""#901: a row handed to a runner in N consecutive ticks with no ledger status on its head takes no
`max_per_tick` slot on tick N+1 and is reported once. `--mark` (here `--mark-only` on the run dir) appends one
`handed` ledger row per C-eligible row; the sweep counts them since the head's last real status. A stub `gh`
(the auto-comment harness) drives the real pr-scan.sh. Stdlib unittest."""
from __future__ import annotations
import json
import shutil
import unittest

from tests.test_pr_scan_auto_comment import REPO, ScanHarness, direct_entry, pr_json

HEAD_A, HEAD_B, HEAD_NEW = "e" * 40, "f" * 40, "d" * 40
BOUND = 2


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class DeadRunner(ScanHarness, unittest.TestCase):
    def env_for(self, *prs):
        """prs: (number, author, updated, head); the stub lists each as a direct request."""
        kw = {"STUB_DIRECT_JSON": json.dumps([direct_entry(n, a, u) for n, a, u, _ in prs])}
        for n, a, _, h in prs:
            kw[f"STUB_PR_{n}_JSON"] = json.dumps(pr_json(n, a, h)); kw[f"STUB_REVIEWS_{n}_JSON"] = "[]"
        return self.env(**kw)

    def tick(self, env, expect_rc=0):
        r = self.run_scan(env)
        self.assertEqual(r.returncode, expect_rc, r.stdout + r.stderr)
        m = self.mark_only(env)
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        return r

    def ledger(self):
        p = self.state_dir / "ledger.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines() if x.strip()] if p.exists() else []

    def statuses(self, pr, head):
        return [e["status"] for e in self.ledger() if e["pr"] == pr and e["head"] == head]

    def stuck(self, extra_ledger=()):
        self.write_config(prios=[1], max_per_tick=1, dead_runner_ticks=BOUND)
        env = self.env_for((301, "alice", "2026-01-02T00:00:00Z", HEAD_A))
        for _ in range(BOUND):
            self.tick(env)
            self.assertTrue(self.row(301)["auto_comment"]["eligible"])
        return env

    # DW-1
    def test_n_ticks_without_a_status_take_no_slot_on_tick_n_plus_1_and_report_once(self):
        env = self.stuck()
        self.assertEqual(self.statuses(301, HEAD_A).count("handed"), BOUND)
        r = self.tick(env)   # tick N+1
        row = self.row(301)
        self.assertFalse(row["auto_comment"]["eligible"])
        self.assertEqual(row["auto_comment"]["reason"], "runner died")
        self.assertEqual(row["state_label"], "needs you (runner died)")
        self.assertIn(" pending_auto=0 ", r.stdout)
        self.assertEqual(self.statuses(301, HEAD_A).count("runner_dead"), 1)
        self.tick(env); self.tick(env)   # later ticks: still no slot, no second report, no more handed rows
        self.assertEqual(self.statuses(301, HEAD_A).count("runner_dead"), 1)
        self.assertEqual(self.statuses(301, HEAD_A).count("handed"), BOUND)
        self.assertEqual(self.row(301)["auto_comment"]["reason"], "runner died")

    def test_below_the_bound_the_row_keeps_its_slot(self):
        self.write_config(prios=[1], max_per_tick=1, dead_runner_ticks=BOUND)
        env = self.env_for((301, "alice", "2026-01-02T00:00:00Z", HEAD_A))
        self.tick(env)
        self.run_scan(env)
        self.assertTrue(self.row(301)["auto_comment"]["eligible"])

    # DW-2
    def test_a_ledger_status_on_the_head_clears_the_count(self):
        env = self.stuck()
        with (self.state_dir / "ledger.jsonl").open("a") as f:
            f.write(json.dumps({"repo": REPO, "pr": 301, "head": HEAD_A, "status": "shadow_fallback",
                                "ts": "2026-01-09T00:00:00Z"}) + "\n")
        self.run_scan(env)
        row = self.row(301)
        self.assertTrue(row["auto_comment"]["eligible"], row["auto_comment"])
        self.assertIsNone(row["runner_dead"])

    def test_a_new_head_clears_the_count(self):
        self.stuck()
        env = self.env_for((301, "alice", "2026-01-05T00:00:00Z", HEAD_NEW))
        self.run_scan(env)
        row = self.row(301)
        self.assertTrue(row["auto_comment"]["eligible"], row["auto_comment"])

    # DW-3
    def test_stuck_rows_past_the_bound_leave_the_slot_to_a_newer_direct_request(self):
        self.write_config(prios=[1], max_per_tick=1, dead_runner_ticks=BOUND)
        old = (301, "alice", "2026-01-01T00:00:00Z", HEAD_A)
        env = self.env_for(old)
        for _ in range(BOUND):
            self.tick(env)
        env = self.env_for(old, (302, "bob", "2026-01-09T00:00:00Z", HEAD_B))
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.row(301)["auto_comment"]["reason"], "runner died")
        self.assertTrue(self.row(302)["auto_comment"]["eligible"], self.row(302)["auto_comment"])

    def test_without_the_bound_the_older_stuck_row_keeps_starving_the_newer_one(self):
        self.write_config(prios=[1], max_per_tick=1, dead_runner_ticks=99)
        old = (301, "alice", "2026-01-01T00:00:00Z", HEAD_A)
        for _ in range(BOUND + 1):
            self.tick(self.env_for(old))
        self.run_scan(self.env_for(old, (302, "bob", "2026-01-09T00:00:00Z", HEAD_B)))
        self.assertTrue(self.row(301)["auto_comment"]["eligible"])
        self.assertEqual(self.row(302)["auto_comment"]["reason"], "max_per_tick reached")

    # config validation
    def test_a_bad_bound_exits_2_naming_the_key(self):
        for bad in (0, -1, "3", 1.5, True, None):
            with self.subTest(bad=bad):
                self.write_config(prios=[1], dead_runner_ticks=bad)
                r = self.run_scan(self.env_for((301, "alice", "2026-01-02T00:00:00Z", HEAD_A)))
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("dead_runner_ticks", r.stderr)

    def test_the_default_bound_is_3(self):
        self.write_config(prios=[1], max_per_tick=1)
        env = self.env_for((301, "alice", "2026-01-02T00:00:00Z", HEAD_A))
        for _ in range(3):
            self.tick(env)
        self.run_scan(env)
        self.assertEqual(self.row(301)["auto_comment"]["reason"], "runner died")


if __name__ == "__main__":
    unittest.main()
