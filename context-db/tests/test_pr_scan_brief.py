"""#782: `pr-scan.sh --brief` renders the brief in code (`skills/pr-scan/brief.py`) instead of a Haiku fork, and
`--brief --mark` marks exactly the rows it printed, so a Monitor can run it every 2 hours and wake the session
only on work (`pr-scan-monitor.sh`).

- DW-1: `brief.py` on a fixture `queue.json` prints, byte for byte, the worked example of
  `skills/pr-scan/reference/answer-format.md` (the documented template).
- DW-2: `--brief` prints the single word `NO-OP` when the summary says `new=0` and `pending_auto=0` — through
  `brief.py` and through a whole sweep against a stub `gh`.
- DW-3: `--brief --mark` appends `surfaced` ledger rows for the printed rows only: a row `max_rows` cut is not
  marked, a NO-OP marks nothing, and `--mark-only` on a brief run reads its `printed.json`.
- The Monitor loop prints nothing on a NO-OP tick and one `PR QUEUE:` line on a tick with work.

Against a stub `gh` (no network). Stdlib unittest. Run: make -C .claude/context-db test T=test_pr_scan_brief."""
from __future__ import annotations
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SCAN_DIR = KIT / "skills" / "pr-scan"
PR_SCAN = SCAN_DIR / "pr-scan.sh"
BRIEF = SCAN_DIR / "brief.py"
MONITOR = SCAN_DIR / "pr-scan-monitor.sh"
ANSWER_FORMAT = SCAN_DIR / "reference" / "answer-format.md"
OWNER = "acme"
REPO = "acme/widgets"
ME = "tester"
URL = "https://github.com/acme/{}/pull/{}"


def fixture_rows() -> list[dict]:
    """The worked example's five rows: one per kind of cell, the fifth cut by max_rows=4."""
    base = {"degraded": [], "deep": False, "requested": [], "auto": None, "mine": None, "surfaced": False}
    return [
        {**base, "repo": "acme/widgets", "pr": 12, "head": "a" * 40, "src": "direct", "kind": "follow_up",
         "author": "alice", "title": "Migrate the model descriptions to the new registry format",
         "updated": "2026-11-30T08:00:00Z", "lines": 592, "files": 2, "humans": [{"login": "bob", "state": "APPROVED"}],
         "threads": {"open": 1, "mine": 1}, "bot": "green", "url": URL.format("widgets", 12),
         "auto_comment": {"eligible": False, "reason": "follow-up"}, "prio": 2,
         "section": "Needs you", "state_label": "needs you (author replied)"},
        {**base, "repo": "acme/gadgets", "pr": 7, "head": "b" * 40, "src": "direct", "kind": "new",
         "author": "carol", "title": "Pin the toolchain | bump lockfile", "updated": "2026-12-01T09:30:00Z",
         "lines": 12, "files": 1, "humans": [], "threads": {"open": 0, "mine": 0}, "bot": "",
         "url": URL.format("gadgets", 7), "requested": [ME],
         "auto": {"eligible": True, "class": "patch-bump", "reasons": [], "packages": ["left-pad 1.0.0→1.0.1"]},
         "auto_comment": {"eligible": True, "reason": ""}, "prio": 1,
         "section": "New — not started", "state_label": "new (auto)"},
        {**base, "repo": "acme/widgets", "pr": 30, "head": "c" * 40, "src": "team", "kind": "new", "author": "dave",
         "title": "Add retries", "updated": "2026-11-28T10:00:00Z", "lines": 159, "files": 3, "humans": [],
         "threads": {"open": None, "mine": None}, "bot": "yellow", "surfaced": True, "degraded": ["threads"],
         "url": URL.format("widgets", 30), "requested": ["@platform"],
         "auto_comment": {"eligible": False, "reason": "prio 3 not in auto_comment.prios"}, "prio": 3,
         "section": "New — not started", "state_label": "new (manual)"},
        {**base, "repo": "acme/widgets", "pr": 44, "head": "d" * 40, "src": "sweep", "kind": "done", "author": "erin",
         "title": "Refactor the exporter", "updated": "2026-11-20T10:00:00Z", "lines": 901, "files": 14, "humans": [],
         "threads": {"open": 2, "mine": 0}, "bot": "red", "surfaced": True, "deep": True,
         "url": URL.format("widgets", 44), "auto_comment": {"eligible": False, "reason": "already reviewed"},
         "mine": {"state": "APPROVED", "review_id": 5}, "prio": 6,
         "section": "Watching", "state_label": "watching (you approved)"},
        {**base, "repo": "acme/widgets", "pr": 50, "head": "e" * 40, "src": "sweep", "kind": "new", "author": "frank",
         "title": "Cut by max_rows", "updated": "2026-11-27T10:00:00Z", "lines": 5, "files": 1, "humans": [],
         "threads": {"open": 0, "mine": 0}, "bot": "", "url": URL.format("widgets", 50),
         "auto_comment": {"eligible": False, "reason": "mode off"}, "prio": 4,
         "section": "New — not started", "state_label": "new (manual)"},
    ]


FIXTURE_SUMMARY = ("summary: union=40 candidates=5 shown=4 new=2 auto=1 auto_mode=shadow auto_comment=1 "
                   "auto_comment_mode=shadow pending_auto=1 dropped(bots=33 draft=1 stale>14d=0 done=9 skipped=0 "
                   "approved=2 cap=0 failed=0) degraded=1 errors=0 retries=0 out=/x")


def documented_example() -> str:
    text = ANSWER_FORMAT.read_text()
    tail = text[text.index("## Worked example"):]
    m = re.search(r"```markdown\n(.*?)\n```", tail, re.S)
    assert m, "no ```markdown block under ## Worked example in answer-format.md"
    return m.group(1)


class BriefRendersTheDocumentedTemplate(unittest.TestCase):
    def setUp(self):
        self.run_dir = Path(tempfile.mkdtemp(prefix="kit-prscan-brief-test."))
        self.addCleanup(shutil.rmtree, self.run_dir, True)

    def render(self, rows, summary, *extra):
        (self.run_dir / "queue.json").write_text(json.dumps(rows))
        (self.run_dir / "summary.txt").write_text(summary + "\n")
        (self.run_dir / "errors.txt").write_text("")
        return subprocess.run([sys.executable, str(BRIEF), "--run", str(self.run_dir), "--max-rows", "4",
                               "--names", json.dumps({"alice": "Alice"}), "--now", "2026-12-02 06:00", *extra],
                              capture_output=True, text=True, timeout=30)

    def test_fixture_output_equals_the_worked_example(self):
        # DW-1: fails on origin/main, where brief.py and the worked example do not exist
        r = self.render(fixture_rows(), FIXTURE_SUMMARY)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = r.stdout.rstrip("\n").replace(str(self.run_dir), "<out dir>")
        self.assertEqual(got, documented_example())
        self.assertEqual((self.run_dir / "brief.md").read_text(), r.stdout)

    def test_printed_json_holds_the_printed_rows_in_print_order(self):
        r = self.render(fixture_rows(), FIXTURE_SUMMARY)
        self.assertEqual(r.returncode, 0, r.stderr)
        printed = json.loads((self.run_dir / "printed.json").read_text())
        self.assertEqual([x["pr"] for x in printed], [12, 7, 30, 44])   # #50 is past max_rows: never printed

    def test_no_trailer_drops_the_mark_line(self):
        r = self.render(fixture_rows(), FIXTURE_SUMMARY, "--no-trailer")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("MARK —", r.stdout)
        self.assertTrue(r.stdout.rstrip().endswith("errors 0"), r.stdout)

    def test_noop_when_new_and_pending_auto_are_zero(self):
        # DW-2: fails on origin/main (no brief.py)
        summary = FIXTURE_SUMMARY.replace(" new=2 ", " new=0 ").replace(" pending_auto=1 ", " pending_auto=0 ")
        r = self.render(fixture_rows(), summary)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "NO-OP\n")
        self.assertEqual(json.loads((self.run_dir / "printed.json").read_text()), [])

    def test_pending_auto_alone_is_not_noop(self):
        summary = FIXTURE_SUMMARY.replace(" new=2 ", " new=0 ")
        r = self.render(fixture_rows(), summary)
        self.assertTrue(r.stdout.startswith("**PR QUEUE**"), r.stdout)

    def test_errors_txt_lines_print_before_next(self):
        self.render(fixture_rows(), FIXTURE_SUMMARY.replace(" errors=0 ", " errors=1 "))
        (self.run_dir / "errors.txt").write_text("FAIL pull acme/widgets#9 (rc=1): boom\n")
        r = subprocess.run([sys.executable, str(BRIEF), "--run", str(self.run_dir), "--max-rows", "4",
                            "--now", "2026-12-02 06:00"], capture_output=True, text=True, timeout=30)
        lines = r.stdout.splitlines()
        err = next(i for i, ln in enumerate(lines) if ln.startswith("**Errors** · FAIL pull acme/widgets#9"))
        self.assertTrue(lines[err + 1].startswith("**Next** ·"), lines)

    def test_missing_queue_exits_2(self):
        r = subprocess.run([sys.executable, str(BRIEF), "--run", str(self.run_dir), "--max-rows", "4"],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn("cannot read the run", r.stderr)


GH_STUB = r"""#!/usr/bin/env bash
if [ "$1" = search ]; then
  for a in "$@"; do case "$a" in --review-requested=*) printf '[]\n'; exit 0 ;; esac; done
  printf '%s\n' "${STUB_DIRECT_JSON:-[]}"; exit 0
fi
if [ "$1" = pr ] && [ "$2" = list ]; then printf '[]\n'; exit 0; fi
[ "$1" = api ] || { echo "stub gh: unexpected call: $*" >&2; exit 9; }
shift; path=""
while [ $# -gt 0 ]; do
  case "$1" in --paginate) shift ;; -F|-f|-H|-X) shift 2 ;; *) [ -z "$path" ] && path=$1; shift ;; esac
done
case "$path" in
  graphql) printf '%s\n' '{"data":{"repository":{"pullRequest":{"reviewThreads":{"nodes":[]}}}}}' ;;
  */reviews\?per_page=100) printf '[]\n' ;;
  */pulls/*) num=${path##*/}; var="STUB_PR_${num}_JSON"; printf '%s\n' "${!var}" ;;
  *) echo "stub gh: unhandled api path: $path" >&2; exit 9 ;;
esac
"""


def pr_json(num: int) -> dict:
    return {"user": {"login": "alice"}, "draft": False, "updated_at": f"2026-01-0{num % 9 + 1}T00:00:00Z",
            "state": "open", "head": {"sha": f"{num:040d}"}, "base": {"ref": "main"}, "additions": 3,
            "deletions": 1, "changed_files": 1, "html_url": URL.format("widgets", num), "title": f"pr {num}",
            "requested_reviewers": [], "requested_teams": []}


def direct_entry(num: int) -> dict:
    return {"repository": {"nameWithOwner": REPO}, "number": num, "updatedAt": f"2026-01-0{num % 9 + 1}T00:00:00Z",
            "isDraft": False, "author": {"login": "alice", "is_bot": False}}


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class BriefAndMarkThroughASweep(unittest.TestCase):
    PRS = (101, 102, 103)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prscan-brief-sweep."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"; self.bin.mkdir()
        gh = self.bin / "gh"; gh.write_text(GH_STUB); gh.chmod(0o755)
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"; env_dir.mkdir(parents=True)
        env_dir.joinpath("config.json").write_text(json.dumps(
            {"github": {"org": OWNER, "bots": [], "review_bot": "", "sandbox_token_prefix": ""}}))
        self.state = self.tmp / "ws" / ".context" / "state" / "pr-review"; self.state.mkdir(parents=True)
        self.state.joinpath("config.json").write_text(json.dumps({
            "sweep_repos": [], "days": 14, "max_rows": 2, "enrich_cap": 40, "deep_lines": 600,
            "auto_approve": {"mode": "off", "bot_authors": []},
            "auto_comment": {"mode": "off", "prios": [1], "max_per_tick": 3}}))
        self.out = self.tmp / "scanout"

    def env(self) -> dict:
        e = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME", "PR_SCAN_OUT")}
        e.update(PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                 PR_SCAN_OUT=str(self.out), WORKSPACE_GITHUB_LOGIN=ME,
                 STUB_DIRECT_JSON=json.dumps([direct_entry(n) for n in self.PRS]))
        e.update({f"STUB_PR_{n}_JSON": json.dumps(pr_json(n)) for n in self.PRS})
        return e

    def scan(self, *args):
        return subprocess.run(["bash", str(PR_SCAN), *args], env=self.env(), capture_output=True, text=True, timeout=90)

    def ledger(self) -> list[dict]:
        p = self.state / "ledger.jsonl"
        return [json.loads(ln) for ln in p.read_text().splitlines() if ln.strip()] if p.exists() else []

    def latest(self) -> Path:
        return (self.out / "latest").resolve()

    def test_brief_prints_the_template_and_the_summary_goes_to_stderr(self):
        r = self.scan("--brief")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("**PR QUEUE** · "), r.stdout)
        self.assertNotIn("summary:", r.stdout)
        self.assertIn("summary: ", r.stderr)
        self.assertIn(f"MARK — run: bash $BATON/skills/pr-scan/pr-scan.sh --mark-only --run '{self.latest()}'", r.stdout)
        self.assertEqual(self.ledger(), [])   # without --mark the sweep stays read-only

    def test_mark_marks_only_the_printed_rows(self):
        # DW-3: max_rows=2 of 3 direct requests — the third is never printed, so it is never marked.
        # Fails on origin/main, where --brief / --mark are usage errors.
        r = self.scan("--brief", "--mark")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        printed = json.loads((self.latest() / "printed.json").read_text())
        self.assertEqual(len(printed), 2)
        shown_in_text = sorted(int(n) for n in re.findall(r"\[widgets#(\d+)\]", r.stdout.split("**Auto**")[0]))
        marked = sorted(x["pr"] for x in self.ledger())
        self.assertEqual(marked, sorted(x["pr"] for x in printed))
        self.assertEqual(marked, shown_in_text)
        self.assertEqual(len(set(self.PRS) - set(marked)), 1)
        self.assertTrue(all(x["status"] == "surfaced" for x in self.ledger()), self.ledger())
        self.assertNotIn("MARK —", r.stdout)   # marked already: no trailer to run

    def test_noop_after_the_printed_rows_were_marked_and_noop_marks_nothing(self):
        # DW-2 through a whole sweep: with every row printed and marked, the next tick has new=0 and
        # pending_auto=0, prints NO-OP, and its --mark appends nothing. Fails on origin/main (no --brief).
        self.state.joinpath("config.json").write_text(
            self.state.joinpath("config.json").read_text().replace('"max_rows": 2', '"max_rows": 8'))
        first = self.scan("--brief", "--mark")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        before = self.ledger()
        self.assertEqual(len(before), 3)
        r = self.scan("--brief", "--mark")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "NO-OP\n")
        self.assertRegex(r.stderr, r" new=0 .* pending_auto=0 ")
        self.assertEqual(self.ledger(), before)
        self.assertEqual(json.loads((self.latest() / "printed.json").read_text()), [])

    def test_mark_only_on_a_brief_run_reads_printed_json(self):
        r = self.scan("--brief")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        run = self.latest()
        (run / "printed.json").write_text(json.dumps(json.loads((run / "printed.json").read_text())[:1]))
        m = self.scan("--mark-only", "--run", str(run), "--quiet")
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        self.assertEqual(len(self.ledger()), 1)

    def test_mark_without_brief_is_a_usage_error(self):
        r = self.scan("--mark")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--mark only goes with --brief", r.stderr)

    def test_held_lock_prints_noop_and_exits_3(self):
        lock = self.state / ".scan.lock"
        holder = subprocess.Popen(["bash", "-c", f'. "{KIT}/skills/_lib/portable.sh"; with_lock "{lock}" && sleep 20'])
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        for _ in range(50):
            if lock.exists():
                break
            subprocess.run(["sleep", "0.1"])
        r = self.scan("--brief")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "NO-OP\n")

    # --- the Monitor loop: one line on work, silence on NO-OP ---

    def monitor(self):
        return subprocess.run(["bash", str(MONITOR), "--once"], env=self.env(), capture_output=True, text=True, timeout=90)

    def test_monitor_prints_one_line_on_work_then_nothing_on_noop(self):
        r = self.monitor()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = r.stdout.splitlines()
        self.assertEqual(len(lines), 1, r.stdout)
        self.assertRegex(lines[0], r"^PR QUEUE: 2 new · pending_auto=0 · errors=0 — read the brief: cat '.+/brief\.md'$")
        brief = Path(re.search(r"cat '(.+)'", lines[0]).group(1))
        self.assertTrue(brief.read_text().startswith("**PR QUEUE**"))
        self.assertEqual(len(self.ledger()), 2)   # the loop ran --mark: the printed rows are marked
        r = self.monitor()   # the two shown rows are marked, the cut one is not shown: NO-OP, silence
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "")

    def test_monitor_reports_a_failed_scan(self):
        self.state.joinpath("ledger.jsonl").write_text("{not json\n")
        r = self.monitor()
        self.assertRegex(r.stdout, r"^PR SCAN FAILED rc=4: FAIL ledger parse")


if __name__ == "__main__":
    unittest.main()
