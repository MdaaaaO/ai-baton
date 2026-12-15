"""#901: a runner that died without a ledger status stops taking a `max_per_tick` slot.

`--mark` appends one `handed` ledger row per printed C-eligible row. A row is DEAD when `dead_runner_ticks` of them stand on
its head since the head's last real status AND the first is `dead_runner_minutes` old by its `ts`. The clock is the
`--now EPOCH` flag, so no test sleeps. The tests drive the real pr-scan.sh (and the monitor) over a stub `gh`. Stdlib unittest."""
from __future__ import annotations
import calendar
import json
import re
import shutil
import subprocess
import time
import unittest
from pathlib import Path

from tests.test_pr_scan_auto_comment import KIT, REPO, ScanHarness, direct_entry, pr_json

MONITOR = KIT / "skills" / "pr-scan" / "pr-scan-monitor.sh"
HEAD_A, HEAD_B, HEAD_NEW = "e" * 40, "f" * 40, "d" * 40
BOUND, MINUTES = 2, 30
T0 = calendar.timegm(time.strptime("2026-01-02T00:00:00", "%Y-%m-%dT%H:%M:%S"))
MIN = 60
OLD = (301, "alice", "2026-01-01T00:00:00Z", HEAD_A)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class DeadRunner(ScanHarness, unittest.TestCase):
    def cfg(self, **kw):
        base = dict(prios=[1], max_per_tick=1, dead_runner_ticks=BOUND, dead_runner_minutes=MINUTES)
        base.update(kw)
        self.write_config(**base)

    def env_for(self, *prs, now=T0):
        kw = {"STUB_DIRECT_JSON": json.dumps([direct_entry(n, a, u) for n, a, u, _ in prs]), "PR_SCAN_NOW": str(now)}
        for n, a, _, h in prs:
            kw[f"STUB_PR_{n}_JSON"] = json.dumps(pr_json(n, a, h)); kw[f"STUB_REVIEWS_{n}_JSON"] = "[]"
        return self.env(**kw)

    def run_scan(self, env, *args):
        """The clock goes in as `--now` (the test's own epoch), never a sleep."""
        extra = ["--now", env["PR_SCAN_NOW"]] if "PR_SCAN_NOW" in env and "--mark-only" not in args else []
        return super().run_scan(env, *extra, *args)

    def brief(self, env):
        """One `--brief --mark` tick, the way the loop runs it."""
        r = self.run_scan(env, "--brief", "--mark")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def hand_over(self, prs=(OLD,), ticks=BOUND, start=T0, step=MIN):
        """`ticks` ticks `step` seconds apart; the first hand-over is at `start`."""
        for i in range(ticks):
            r = self.brief(self.env_for(*prs, now=start + i * step))
            self.assertTrue(self.row(prs[0][0])["auto_comment"]["eligible"], r.stdout)

    def ledger(self):
        p = self.state_dir / "ledger.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines() if x.strip()] if p.exists() else []

    def count(self, status, pr=301, head=HEAD_A):
        return [e["status"] for e in self.ledger() if e["pr"] == pr and e["head"] == head].count(status)

    def late(self, extra=0):
        return T0 + (MINUTES + 1 + extra) * MIN + BOUND * MIN

    # DW-1: count and age both reached -> no slot, reported once
    def test_count_and_age_reached_take_no_slot_and_report_once(self):
        self.cfg()
        self.hand_over()
        self.assertEqual(self.count("handed"), BOUND)
        r = self.brief(self.env_for(OLD, now=self.late()))   # tick N+1
        row = self.row(301)
        self.assertFalse(row["auto_comment"]["eligible"])
        self.assertEqual(row["auto_comment"]["reason"], "runner died")
        self.assertEqual(row["state_label"], "needs you (runner died)")
        self.assertIn(" pending_auto=0 ", r.stderr)
        self.assertEqual(self.count("runner_dead"), 1)
        self.brief(self.env_for(OLD, now=self.late(5)))
        self.assertEqual(self.count("runner_dead"), 1)
        self.assertEqual(self.count("handed"), BOUND)

    def test_count_reached_but_too_young_is_not_dead(self):
        self.cfg()
        self.hand_over()
        self.run_scan(self.env_for(OLD, now=T0 + (MINUTES - 1) * MIN))
        self.assertTrue(self.row(301)["auto_comment"]["eligible"], self.row(301)["auto_comment"])

    def test_old_enough_but_count_not_reached_is_not_dead(self):
        self.cfg()
        self.hand_over(ticks=BOUND - 1)
        self.run_scan(self.env_for(OLD, now=self.late()))
        self.assertTrue(self.row(301)["auto_comment"]["eligible"], self.row(301)["auto_comment"])

    def test_a_missing_or_unreadable_ts_is_never_dead(self):
        self.cfg()
        for bad in ({}, {"ts": "yesterday"}, {"ts": 12}):
            with self.subTest(bad=bad):
                self.write_ledger([{"repo": REPO, "pr": 301, "head": HEAD_A, "status": "handed", **bad}] * BOUND)
                self.run_scan(self.env_for(OLD, now=self.late(1000)))
                self.assertTrue(self.row(301)["auto_comment"]["eligible"], self.row(301)["auto_comment"])
                self.assertIsNone(self.row(301)["runner_dead"])

    def test_the_defaults_are_3_ticks_and_60_minutes(self):
        self.write_config(prios=[1], max_per_tick=1)
        self.hand_over(ticks=3)
        self.run_scan(self.env_for(OLD, now=T0 + 59 * MIN))
        self.assertTrue(self.row(301)["auto_comment"]["eligible"])
        self.run_scan(self.env_for(OLD, now=T0 + 61 * MIN))
        self.assertEqual(self.row(301)["auto_comment"]["reason"], "runner died")

    # DW-2: a status or a new head clears the count
    def test_a_ledger_status_on_the_head_clears_the_count(self):
        self.cfg()
        self.hand_over()
        self.run_scan(self.env_for(OLD, now=self.late()))
        self.assertEqual(self.row(301)["auto_comment"]["reason"], "runner died")   # dead first
        with (self.state_dir / "ledger.jsonl").open("a") as f:
            f.write(json.dumps({"repo": REPO, "pr": 301, "head": HEAD_A, "status": "shadow_fallback", "ts": "2026-01-09T00:00:00Z"}) + "\n")
        self.run_scan(self.env_for(OLD, now=self.late()))
        row = self.row(301)
        self.assertTrue(row["auto_comment"]["eligible"], row["auto_comment"])
        self.assertIsNone(row["runner_dead"])

    def test_a_new_head_clears_the_count(self):
        self.cfg()
        self.hand_over()
        self.run_scan(self.env_for(OLD, now=self.late()))
        self.assertEqual(self.row(301)["auto_comment"]["reason"], "runner died")   # the old head is dead first
        self.run_scan(self.env_for((301, "alice", "2026-01-05T00:00:00Z", HEAD_NEW), now=self.late()))
        self.assertTrue(self.row(301)["auto_comment"]["eligible"], self.row(301)["auto_comment"])

    # DW-3: a dead row leaves the slot to a newer direct request
    def test_dead_rows_leave_the_slot_to_a_newer_direct_request(self):
        self.cfg()
        self.hand_over()
        newer = (302, "bob", "2026-01-09T00:00:00Z", HEAD_B)
        r = self.run_scan(self.env_for(OLD, newer, now=self.late()))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.row(301)["auto_comment"]["reason"], "runner died")
        self.assertTrue(self.row(302)["auto_comment"]["eligible"], self.row(302)["auto_comment"])

    def test_without_the_bound_the_older_stuck_row_keeps_the_slot(self):
        self.cfg(dead_runner_ticks=100)
        self.hand_over(ticks=BOUND + 1)
        self.run_scan(self.env_for(OLD, (302, "bob", "2026-01-09T00:00:00Z", HEAD_B), now=self.late()))
        self.assertTrue(self.row(301)["auto_comment"]["eligible"])
        self.assertEqual(self.row(302)["auto_comment"]["reason"], "max_per_tick reached")

    # a row the cut hid gets no runner, so no `handed` row and never `runner died`
    def test_a_row_the_cut_hid_is_never_marked_handed(self):
        self.cfg(max_per_tick=2)
        conf = self.state_dir / "config.json"
        conf.write_text(json.dumps({**json.loads(conf.read_text()), "max_rows": 1}))
        prs = (OLD, (302, "bob", "2026-01-09T00:00:00Z", HEAD_B))
        for i in range(BOUND + 1):
            self.brief(self.env_for(*prs, now=T0 + i * MIN))
        self.assertEqual(self.count("handed", pr=302, head=HEAD_B), 0, self.ledger())
        self.run_scan(self.env_for(*prs, now=self.late()))
        self.assertNotEqual(self.row(302)["auto_comment"].get("reason"), "runner died")
        self.assertIsNone(self.row(302)["runner_dead"])

    # "reported once" reaches the user
    def test_the_brief_shows_the_row_once_when_it_turns_dead_and_is_then_quiet(self):
        self.cfg()
        self.hand_over()
        self.brief(self.env_for(OLD, now=T0 + 3 * MIN))   # a surfaced row, nothing new
        r = self.brief(self.env_for(OLD, now=self.late()))
        self.assertIn(" dead_new=1 ", r.stderr)
        self.assertNotEqual(r.stdout.strip(), "NO-OP")
        self.assertIn("runner died", r.stdout)
        r2 = self.brief(self.env_for(OLD, now=self.late(5)))
        self.assertEqual(r2.stdout.strip(), "NO-OP", r2.stdout)

    def test_a_row_that_turns_dead_below_the_cut_is_still_reported_once(self):
        # the probe of round 2: max_rows 1, ticks 3, minutes 45; a newer C-eligible request joins as the row turns dead
        self.cfg(dead_runner_ticks=3, dead_runner_minutes=45)
        conf = self.state_dir / "config.json"
        conf.write_text(json.dumps({**json.loads(conf.read_text()), "max_rows": 1}))
        old = (401, "alice", "2026-01-01T00:00:00Z", HEAD_A)
        self.hand_over(prs=(old,), ticks=3)
        newer = (402, "bob", "2026-01-09T00:00:00Z", HEAD_B)
        r = self.brief(self.env_for(old, newer, now=T0 + 50 * MIN))
        self.assertIn(" dead_new=1 ", r.stderr)
        self.assertEqual(r.stdout.count("[#401](")+r.stdout.count("widgets#401"), 1, r.stdout)
        self.assertIn("runner died", r.stdout)
        self.assertEqual(self.count("runner_dead", pr=401), 1)
        self.assertEqual(self.count("handed", pr=402, head=HEAD_B), 0)   # never printed, so never handed
        r2 = self.brief(self.env_for(old, newer, now=T0 + 51 * MIN))
        self.assertIn(" dead_new=0 ", r2.stderr)
        self.assertEqual(self.count("runner_dead", pr=401), 1)

    def test_the_monitor_path_prints_and_records_it(self):
        self.cfg()
        self.hand_over()
        self.brief(self.env_for(OLD, now=T0 + 3 * MIN))
        env = self.env_for(OLD, now=self.late())
        env["PR_REVIEW_HOME"] = str(self.state_dir)
        r = subprocess.run(["bash", str(MONITOR), "--once", "--every", "60", "--now", env["PR_SCAN_NOW"]], env=env, capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"^PR QUEUE: 0 new · pending_auto=0 · runner_died=1 · errors=0 ")
        self.assertEqual(self.count("runner_dead"), 1)

    def two_sweeps(self):
        """Two sweeps before either is marked (a --fork and a --monitor tick); returns env and both run dirs."""
        self.cfg()
        self.hand_over()
        env = self.env_for(OLD, now=self.late())
        dirs = []
        for _ in range(2):
            r = self.run_scan(env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            dirs.append(re.search(r" out=(\S+)", r.stdout).group(1)); time.sleep(1.1)   # run dirs are named by the second
        self.assertNotEqual(dirs[0], dirs[1])
        return env, dirs

    def mark(self, env, d):
        return subprocess.run(["bash", str(KIT / "skills/pr-scan/pr-scan.sh"), "--mark-only", "--run", d, "--quiet"], env=env, capture_output=True, text=True, timeout=60)

    def test_two_marks_run_out_of_order_write_one_report(self):
        env, dirs = self.two_sweeps()
        for d in reversed(dirs):
            m = self.mark(env, d)
            self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        self.assertEqual(self.count("runner_dead"), 1)

    def test_two_marks_write_one_report_on_a_host_without_flock(self):
        from tests.test_portable_lib import path_without
        env, dirs = self.two_sweeps()
        env = {**env, "PATH": path_without("flock")}   # with_lock falls back to its lock dir
        for d in reversed(dirs):
            m = self.mark(env, d)
            self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        self.assertEqual(self.count("runner_dead"), 1)

    def test_a_ledger_past_128_kib_still_writes_the_report(self):
        env, dirs = self.two_sweeps()
        led = self.state_dir / "ledger.jsonl"
        pad = "".join(json.dumps({"repo": REPO, "pr": 900 + i % 50, "head": "f" * 40, "status": "reviewed", "ts": "2026-01-01T00:00:00Z", "note": "x" * 40}) + "\n" for i in range(1500))
        led.write_text(led.read_text() + pad)
        self.assertGreater(led.stat().st_size, 128 * 1024)
        m = self.mark(env, dirs[0])
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        self.assertEqual(self.count("runner_dead"), 1)

    def test_an_unparseable_ledger_fails_the_mark_and_writes_no_report(self):
        env, dirs = self.two_sweeps()
        led = self.state_dir / "ledger.jsonl"
        led.write_text(led.read_text() + "{not json\n")
        m = self.mark(env, dirs[0])
        self.assertEqual(m.returncode, 5, m.stdout + m.stderr)
        self.assertIn("not valid JSONL", m.stderr)
        self.assertEqual(led.read_text().count('"runner_dead"'), 0)
        self.assertFalse((Path(dirs[0]) / ".marked").exists())   # a retry may try again

    # config and clock validation
    def test_a_bad_bound_exits_2_naming_the_key(self):
        for key, bad in [("dead_runner_ticks", v) for v in (0, -1, "3", 1.5, True, None, 101)] + \
                        [("dead_runner_minutes", v) for v in (0, "60", 2.5, False, 10081)]:
            with self.subTest(key=key, bad=bad):
                self.cfg(**{key: bad})
                r = self.run_scan(self.env_for(OLD))
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(key, r.stderr)

    def test_an_empty_clock_value_exits_2(self):
        self.cfg()
        for args in (("--now", ""), ("--now",)):
            r = subprocess.run(["bash", str(KIT / "skills/pr-scan/pr-scan.sh"), "--quiet", *args], env=self.env_for(OLD), capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("--now", r.stderr)

    def test_a_bad_clock_exits_2(self):
        self.cfg()
        r = self.run_scan(self.env_for(OLD, now="yesterday"))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("--now", r.stderr)


if __name__ == "__main__":
    unittest.main()
