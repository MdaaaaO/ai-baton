"""#908: a `re_review` row (our kit review sits on an older head) with a `skipped` ledger status on the LIVE head reads as
skipped: the sweep drops it and counts it under `skipped=`, as it does for a PR we never reviewed. Against a stub `gh`;
no network. Stdlib unittest."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_pr_scan_brief import OWNER, REPO, ME, PR_SCAN, direct_entry, pr_json
from tests.test_pr_scan_rows import STUB

KIT = Path(__file__).resolve().parents[2]
MONITOR = KIT / "skills" / "pr-scan" / "pr-scan-monitor.sh"

PR = 109


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class ReReviewReadsSkipped(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prscan-followups.")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"; self.bin.mkdir()
        gh = self.bin / "gh"; gh.write_text(STUB); gh.chmod(0o755)
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"; env_dir.mkdir(parents=True)
        env_dir.joinpath("config.json").write_text(json.dumps(
            {"github": {"org": OWNER, "bots": [], "review_bot": "", "sandbox_token_prefix": ""}}))
        self.state = self.tmp / "ws" / ".context" / "state" / "pr-review"; self.state.mkdir(parents=True)
        self.state.joinpath("config.json").write_text(json.dumps({
            "sweep_repos": [], "days": 14, "max_rows": 8, "enrich_cap": 40, "deep_lines": 600,
            "auto_approve": {"mode": "off", "bot_authors": []},
            "auto_comment": {"mode": "off", "prios": [1], "max_per_tick": 3}}))
        self.out = self.tmp / "scanout"

    def ledger(self, *statuses):
        lines = [json.dumps({"repo": REPO, "pr": PR, "head": f"{PR:040d}", "status": s, "ts": "2026-01-01T00:00:00Z"})
                 for s in statuses]
        self.state.joinpath("ledger.jsonl").write_text("".join(ln + "\n" for ln in lines))

    def sweep(self):
        env = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME", "PR_SCAN_OUT")}
        env.update(PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                   PR_SCAN_OUT=str(self.out), WORKSPACE_GITHUB_LOGIN=ME, STUB_DIRECT_JSON=json.dumps([direct_entry(PR)]),
                   **{f"STUB_PR_{PR}_JSON": json.dumps(pr_json(PR)),
                      f"STUB_REVIEWS_{PR}": json.dumps([{"user": {"login": ME}, "state": "COMMENTED", "body": "",
                                                          "commit_id": "f" * 40, "id": 1}])})
        r = subprocess.run(["bash", str(PR_SCAN), "--quiet"], env=env, capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        run = (self.out / "latest").resolve()
        return json.loads((run / "queue.json").read_text()), (run / "summary.txt").read_text()

    def test_a_re_review_row_stays_a_row_without_a_skipped_status(self):
        queue, _ = self.sweep()
        self.assertEqual([(r["pr"], r["kind"]) for r in queue], [(PR, "re_review")])

    def test_a_skipped_status_on_the_live_head_drops_a_re_review_row(self):
        # fails on origin/main, where the row stays as a re_review
        self.ledger("skipped")
        queue, summary = self.sweep()
        self.assertEqual(queue, [])
        self.assertIn(" skipped=1 ", summary)

    def test_a_watch_writes_the_timer_stamp_skill_md_names(self):
        # DW-3: the watch's stamp is `.scan-monitor.pr-<cksum>.stamp` (cksum of its sorted --pr keys), never `pr-<n>`
        key = f"{REPO}#{PR}"
        env = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_SCAN_OUT")}
        env.update(PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                   PR_REVIEW_HOME=str(self.state), PR_SCAN_OUT=str(self.out), WORKSPACE_GITHUB_LOGIN=ME,
                   STUB_DIRECT_JSON=json.dumps([direct_entry(PR)]), **{f"STUB_PR_{PR}_JSON": json.dumps(pr_json(PR))})
        r = subprocess.run(["bash", str(MONITOR), "--once", "--every", "60", "--pr", key], env=env,
                           capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        want = subprocess.run(["cksum"], input=key + "\n", capture_output=True, text=True).stdout.split()[0]
        stamps = sorted(p.name for p in self.state.glob(".scan-monitor*.stamp"))
        self.assertEqual(stamps, [f".scan-monitor.pr-{want}.stamp"], stamps)
        self.assertIn(".scan-monitor.pr-<cksum>.stamp", (KIT / "skills/pr-scan/SKILL.md").read_text())
        self.assertNotIn(".scan-monitor.pr-<n>.stamp", (KIT / "skills/pr-scan/SKILL.md").read_text())


if __name__ == "__main__":
    unittest.main()
