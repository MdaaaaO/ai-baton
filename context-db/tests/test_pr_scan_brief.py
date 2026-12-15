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
import time
import unicodedata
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
         "url": URL.format("widgets", 30), "requested": ["@frontend", "@platform"],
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


def columns(line: str) -> int:
    """Terminal columns of a table row, link targets left out, wide characters as 2 (the rule of answer-format.md § Width)."""
    text = re.sub(r"\]\([^)]*\)", "]", line)
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def documented_example() -> str:
    text = ANSWER_FORMAT.read_text()
    tail = text[text.index("## Worked example"):]
    m = re.search(r"```markdown\n(.*?)\n```", tail, re.S)
    assert m, "no ```markdown block under ## Worked example in answer-format.md"
    return m.group(1)


class BriefRendersTheDocumentedTemplate(unittest.TestCase):
    def setUp(self):
        # resolved: macOS's temp dir is a symlink (/var -> /private/var), and the run paths the script prints
        # must equal the paths these tests build
        self.run_dir = Path(tempfile.mkdtemp(prefix="kit-prscan-brief-test.")).resolve()
        self.addCleanup(shutil.rmtree, self.run_dir, True)

    def render(self, rows, summary, *extra):
        (self.run_dir / "queue.json").write_text(json.dumps(rows))
        (self.run_dir / "summary.txt").write_text(summary + "\n")
        (self.run_dir / "errors.txt").write_text("")
        return subprocess.run([sys.executable, str(BRIEF), "--run", str(self.run_dir), "--max-rows", "4",
                               "--names", json.dumps({"alice": "Alice"}), "--teams", json.dumps(["acme/platform"]),
                               "--now", "2026-12-02 06:00", *extra],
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

    def test_hidden_new_prints_the_extra_line_and_is_not_noop(self):
        # DW-2 (#863): more unseen rows than max_rows -> the summary holds hidden_new and the brief says so.
        # Fails on origin/main, which neither reads hidden_new nor prints the line.
        summary = (FIXTURE_SUMMARY.replace(" new=2 ", " new=0 hidden_new=3 ")
                   .replace(" pending_auto=1 ", " pending_auto=0 "))
        r = self.render(fixture_rows(), summary)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotEqual(r.stdout, "NO-OP\n")
        self.assertIn("\n+3 more unseen, not shown: [widgets#50](", r.stdout)
        self.assertEqual([x["pr"] for x in json.loads((self.run_dir / "announced.json").read_text())], [50])
        self.assertNotIn("more unseen", self.render(fixture_rows(), FIXTURE_SUMMARY).stdout)

    def test_an_announced_hidden_row_is_not_named_again_and_a_noop_announces_nothing(self):
        rows = fixture_rows()
        rows[4]["announced"] = True
        summary = FIXTURE_SUMMARY.replace(" new=2 ", " new=2 hidden_new=0 ")
        r = self.render(rows, summary)
        self.assertNotIn("more unseen", r.stdout)
        self.assertEqual(json.loads((self.run_dir / "announced.json").read_text()), [])
        r = self.render(rows, summary.replace(" new=2 ", " new=0 ").replace(" pending_auto=1 ", " pending_auto=0 "))
        self.assertEqual(r.stdout, "NO-OP\n")
        self.assertEqual(json.loads((self.run_dir / "announced.json").read_text()), [])

    def test_every_row_of_the_worked_example_is_within_95_columns(self):
        # DW-4 (#867): link targets left out. Fails on origin/main, whose first row is 173 wide.
        rows = [ln for ln in documented_example().splitlines() if ln.startswith("| ")]
        self.assertGreaterEqual(len(rows), 7)   # 4 rows and 3 table heads
        for ln in rows:
            self.assertLessEqual(columns(ln), 95, f"{columns(ln)} wide: {ln}")

    def test_a_long_title_is_cut_to_keep_the_row_within_95(self):
        rows = fixture_rows()
        rows[0]["title"] = "Z" * 200
        r = self.render(rows, FIXTURE_SUMMARY)
        line = next(ln for ln in r.stdout.splitlines() if ln.startswith("| 1 |"))
        self.assertLessEqual(columns(line), 95, line)
        self.assertIn("…", line)

    def test_a_cjk_title_and_a_long_login_stay_within_95_terminal_columns(self):
        # N1/N2 of the review: wide characters count 2; a long name gives way before the row overflows
        rows = fixture_rows()
        rows[0]["title"] = "中文标题" * 20
        rows[1].update(repo="acme/widgets", url=URL.format("widgets", 12345), author="some-very-long-login-name", lines=1234, files=12, pr=12345,
                       humans=[{"login": "a", "state": "APPROVED"}, {"login": "b", "state": "COMMENTED"}])
        r = self.render(rows, FIXTURE_SUMMARY)
        data = [ln for ln in r.stdout.splitlines() if re.match(r"\| \d \|", ln)]
        self.assertEqual(len(data), 4)
        for ln in data:
            self.assertLessEqual(columns(ln), 95, f"{columns(ln)}: {ln}")

    def test_no_two_states_share_a_short_form_and_the_doc_lists_each(self):
        # W2 of the review: every label row-state.py makes, in the section it puts it in
        states = [("needs you (author replied)", "Needs you"), ("needs you (body refused)", "Needs you"),
                  ("needs you (STOP)", "Needs you"), ("needs you (post uncertain)", "Needs you"),
                  ("needs you (datalake reauth)", "Needs you"),
                  ("needs you (post failed)", "Needs you"), ("needs you (runner died)", "Needs you"),
                  ("new (auto)", "New — not started"), ("new (manual)", "New — not started"),
                  ("follow-up (auto)", "New — not started"), ("follow-up (manual)", "Follow-up — manual"),
                  ("approve pending checks (retry gate)", "New — not started"),
                  ("handled (review #7)", "Handled this tick"), ("handled", "Handled this tick"),
                  ("watching (you approved)", "Watching"), ("watching (you requested changes)", "Watching")]
        sys.path.insert(0, str(SCAN_DIR))
        import brief
        forms = [brief.state_cell({"state_label": lb, "section": sec}) for lb, sec in states]
        self.assertEqual(len(set(forms)), len(forms), forms)
        doc = ANSWER_FORMAT.read_text()
        for (lb, _), form in zip(states, forms):
            if "#7" in lb:
                continue   # the doc writes the id as <id>
            self.assertIn(f"| `{lb}` |", doc)
            self.assertIn(f"| `{form}` |", doc)

    def test_a_claimed_row_shows_its_lane_and_stays_within_the_width_rule(self):
        # #784: `lane: <session>` joins the Why now cell; a long name is cut and the row still fits 95 columns
        rows = fixture_rows()
        rows[0]["claimed_by"] = "lane-x"
        rows[1]["claimed_by"] = "a-very-long-session-name-of-32-chars, lane-y"
        r = self.render(rows, FIXTURE_SUMMARY)
        data = [ln for ln in r.stdout.splitlines() if re.match(r"\| \d \|", ln)]
        # a crowded row drops the `lane: ` word rather than cut the name under 8 characters (NIT-1 of the pre-ready review)
        self.assertIn("; lane-x |", next(ln for ln in data if ln.startswith("| 1 |")))
        self.assertRegex(next(ln for ln in data if ln.startswith("| 2 |")), r"; (lane: )?a-very-…")
        for ln in data:
            self.assertLessEqual(columns(ln), 95, ln)
        self.assertNotIn("lane:", "".join(ln for ln in data if ln.startswith(("| 3 |", "| 4 |"))))

    def test_a_follow_up_auto_row_in_new_keeps_its_meaning(self):
        rows = fixture_rows()
        rows[1]["state_label"] = "follow-up (auto)"
        r = self.render(rows, FIXTURE_SUMMARY)
        line = next(ln for ln in r.stdout.splitlines() if ln.startswith("| 2 |"))
        self.assertTrue(line.endswith("| follow-up auto |"), line)

    def test_hidden_needs_prints_its_line_and_alone_is_not_a_wake(self):
        summary = FIXTURE_SUMMARY.replace(" new=2 ", " new=0 hidden_needs=2 ").replace(" pending_auto=1 ", " pending_auto=0 ")
        self.assertEqual(self.render(fixture_rows(), summary).stdout, "NO-OP\n")
        r = self.render(fixture_rows(), FIXTURE_SUMMARY.replace(" new=2 ", " new=2 hidden_needs=2 "))
        self.assertIn("\n+2 more rows that need you beyond max_rows\n", r.stdout)

    def test_answer_format_states_the_width_rule(self):
        # DW-5 (#867): the rule is in the doc; the example equal to the output is the test above
        text = ANSWER_FORMAT.read_text()
        self.assertIn("## Width", text)
        self.assertIn("at most 95 terminal columns wide", text)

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

    def one_row(self, **over) -> list[dict]:
        return [{**fixture_rows()[2], **over}]

    def why_now(self, rows, *extra) -> str:
        r = self.render(rows, FIXTURE_SUMMARY, *extra)
        line = next(ln for ln in r.stdout.splitlines() if ln.startswith("| 1 |"))
        return line.split(" | ")[3]

    def test_team_why_now_names_only_an_owner_team(self):
        # render() passes owner_teams ["acme/platform"]: @frontend is requested first but is not the user's team
        self.assertEqual(self.why_now(self.one_row()), "via @platform")
        self.assertEqual(self.why_now(self.one_row(requested=["@frontend"])), "team request")

    def test_team_why_now_without_owner_teams_takes_the_first_requested_team(self):
        (self.run_dir / "queue.json").write_text(json.dumps(self.one_row()))
        (self.run_dir / "summary.txt").write_text(FIXTURE_SUMMARY + "\n")
        r = subprocess.run([sys.executable, str(BRIEF), "--run", str(self.run_dir), "--max-rows", "4",
                            "--now", "2026-12-02 06:00"], capture_output=True, text=True, timeout=30)
        line = next(ln for ln in r.stdout.splitlines() if ln.startswith("| 1 |"))
        self.assertEqual(line.split(" | ")[3], "via @frontend")

    def test_follow_up_with_unreadable_threads_says_question_mark(self):
        row = {**fixture_rows()[0], "threads": {"open": None, "mine": None}}
        self.assertEqual(self.why_now([row]), "replied in ?")

    def test_auto_comment_line_counts_pending_rows_none_of_which_is_shown(self):
        rows = [{**r, "auto_comment": {"eligible": False, "reason": "max_per_tick reached"}} for r in fixture_rows()]
        r = self.render(rows, FIXTURE_SUMMARY.replace(" pending_auto=1 ", " pending_auto=2 "))
        self.assertIn("**AUTO-COMMENT** (shadow) · none shown · 2 pending", r.stdout)
        r = self.render(rows, FIXTURE_SUMMARY.replace(" pending_auto=1 ", " pending_auto=0 "))
        self.assertIn("**AUTO-COMMENT** (shadow) · none\n", r.stdout)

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


PY_SHIM_BRIEF_FAILS = r"""#!/usr/bin/env bash
for a in "$@"; do case "$a" in *brief.py) echo "brief: boom" >&2; exit 1 ;; esac; done
exec "__REAL__" "$@"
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
        # resolved: macOS's temp dir is a symlink (/var -> /private/var), and the run paths the script prints
        # must equal the paths these tests build
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prscan-brief-sweep.")).resolve()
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

    def env(self, fail_brief: bool = False) -> dict:
        e = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME", "PR_SCAN_OUT")}
        path = f"{self.bin}{os.pathsep}{os.environ['PATH']}"
        if fail_brief:   # a python3 shim that fails brief.py only, the way a crash would
            shim = self.tmp / "pyshim"; shim.mkdir(exist_ok=True)
            (shim / "python3").write_text(PY_SHIM_BRIEF_FAILS.replace("__REAL__", sys.executable))
            (shim / "python3").chmod(0o755)
            path = f"{shim}{os.pathsep}{path}"
        e.update(PATH=path, CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                 PR_SCAN_OUT=str(self.out), WORKSPACE_GITHUB_LOGIN=ME,
                 STUB_DIRECT_JSON=json.dumps([direct_entry(n) for n in self.PRS]))
        e.update({f"STUB_PR_{n}_JSON": json.dumps(pr_json(n)) for n in self.PRS})
        return e

    def scan(self, *args, fail_brief: bool = False):
        return subprocess.run(["bash", str(PR_SCAN), *args], env=self.env(fail_brief), capture_output=True, text=True,
                              timeout=90)

    def ledger(self, status: str = "") -> list[dict]:
        p = self.state / "ledger.jsonl"
        rows = [json.loads(ln) for ln in p.read_text().splitlines() if ln.strip()] if p.exists() else []
        return [x for x in rows if x["status"] == status] if status else rows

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
        shown_in_text = sorted(int(n) for n in re.findall(r"\[(?:widgets)?#(\d+)\]", r.stdout.split("more unseen")[0]))
        marked = sorted(x["pr"] for x in self.ledger("surfaced"))
        self.assertEqual([x["pr"] for x in self.ledger("announced")], [101])   # the cut row: named, not seen
        self.assertEqual(marked, sorted(x["pr"] for x in printed))
        self.assertEqual(marked, shown_in_text)
        self.assertEqual(len(set(self.PRS) - set(marked)), 1)
        self.assertEqual(sorted(x["status"] for x in self.ledger()), ["announced", "surfaced", "surfaced"])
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
        self.assertEqual(len(self.ledger("surfaced")), 1)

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

    def test_brief_render_failure_exits_6(self):
        r = self.scan("--brief", fail_brief=True)
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)
        self.assertIn("pr-scan --brief: brief.py failed", r.stderr)

    def test_mark_failure_after_the_brief_exits_7_and_names_the_retry(self):
        ledger = self.state / "ledger.jsonl"; ledger.write_text(""); ledger.chmod(0o444)
        self.addCleanup(ledger.chmod, 0o644)
        r = self.scan("--brief", "--mark")
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("**PR QUEUE**"), r.stdout)   # the brief printed before the mark failed
        self.assertIn(f"--mark-only --run '{self.latest()}'", r.stderr)

    # --- the Monitor loop ---

    def monitor(self, *args, fail_brief: bool = False, every: str = "60", due: bool = True):
        """One tick. `due` backdates the last-tick stamp, the way a tick a full interval later finds it."""
        if due:
            (self.state / ".scan-monitor.stamp").write_text("0\n")
        argv = list(args) or ["--once"]
        return subprocess.run(["bash", str(MONITOR), "--every", every, *argv], env=self.env(fail_brief),
                              capture_output=True, text=True, timeout=90)

    def start_waiting_loop(self, *args) -> subprocess.Popen:
        p = subprocess.Popen(["bash", str(MONITOR), *args], env=self.env(),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.terminate(), p.communicate(timeout=10)))
        return p

    def runs(self) -> list[Path]:
        return sorted(self.out.glob("run.*")) if self.out.exists() else []

    def test_monitor_prints_one_line_on_work_then_nothing_on_noop(self):
        r = self.monitor()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = r.stdout.splitlines()
        self.assertEqual(len(lines), 1, r.stdout)
        self.assertRegex(lines[0], r"^PR QUEUE: 2 new · pending_auto=0 · errors=0 — read the brief: cat '.+/brief\.md'$")
        brief = Path(re.search(r"cat '(.+)'", lines[0]).group(1))
        self.assertTrue(brief.read_text().startswith("**PR QUEUE**"))
        self.assertEqual(len(self.ledger("surfaced")), 2)   # the loop marked the run after announcing it
        self.assertEqual(len(self.ledger("announced")), 1)   # the cut row, named once
        r = self.monitor()   # #863: the cut row was never seen, so it is shown first next tick, not hidden for good
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"^PR QUEUE: 1 new · ")
        self.assertEqual(len(self.ledger("surfaced")), 3)
        r = self.monitor()   # every row is marked now: NO-OP, silence
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "")

    def test_monitor_is_silent_while_another_sweep_holds_the_lock(self):
        lock = self.state / ".scan.lock"
        holder = subprocess.Popen(["bash", "-c", f'. "{KIT}/skills/_lib/portable.sh"; with_lock "{lock}" && sleep 20'])
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        for _ in range(50):
            if lock.exists():
                break
            subprocess.run(["sleep", "0.1"])
        r = self.monitor()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.ledger(), [])

    def test_monitor_reports_a_failed_scan_once_per_distinct_text(self):
        self.state.joinpath("ledger.jsonl").write_text("{not json\n")
        # three ticks, each in a fresh process as after a Monitor re-arm: the line is printed once
        out = "".join(self.monitor().stdout for _ in range(3))
        lines = out.splitlines()
        self.assertEqual(len(lines), 1, out)
        self.assertRegex(lines[0], r"^PR SCAN FAILED rc=4: FAIL ledger parse")
        self.state.joinpath("ledger.jsonl").write_text("")
        self.assertTrue(self.monitor().stdout.startswith("PR QUEUE: "))   # a clean tick clears the memory
        self.state.joinpath("ledger.jsonl").write_text("{not json\n")
        self.assertRegex(self.monitor().stdout, r"^PR SCAN FAILED rc=4: ")   # so the same failure is new again

    def test_monitor_flag_without_value_exits_2_at_once(self):
        for flag in ("--every", "--ticks"):
            r = subprocess.run(["bash", str(MONITOR), flag], env=self.env(), capture_output=True, text=True, timeout=10)
            self.assertEqual(r.returncode, 2, flag + r.stderr)
            self.assertIn(f"{flag} needs a value", r.stderr)

    def test_monitor_refuses_an_interval_under_60_seconds(self):
        r = subprocess.run(["bash", str(MONITOR), "--every", "5", "--once"], env=self.env(), capture_output=True,
                           text=True, timeout=10)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("at least 60 seconds", r.stderr)

    def test_monitor_unwritable_state_dir_is_a_failure_not_a_second_loop(self):
        self.state.chmod(0o555)
        self.addCleanup(self.state.chmod, 0o755)
        r = self.monitor(due=False)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"^PR SCAN FAILED rc=2: the pr-review state dir is not writable")

    def test_a_stamp_from_the_future_never_waits_past_the_interval(self):
        (self.state / ".scan-monitor.stamp").write_text(f"{int(time.time()) + 100000}\n")
        p = self.start_waiting_loop("--every", "60", "--once")
        time.sleep(1.5)
        p.terminate()
        _, err = p.communicate(timeout=10)
        waits = [int(n) for n in re.findall(r"next in (\d+)s", err)]
        self.assertTrue(waits and waits[0] <= 60, err)

    def test_monitor_render_failure_names_brief_py(self):
        r = self.monitor(fail_brief=True)
        self.assertRegex(r.stdout, r"^PR SCAN FAILED rc=6: pr-scan --brief: brief\.py failed")

    def test_monitor_announces_before_marking_and_reports_a_failed_mark(self):
        ledger = self.state / "ledger.jsonl"; ledger.write_text(""); ledger.chmod(0o444)
        self.addCleanup(ledger.chmod, 0o644)
        r = self.monitor()
        lines = r.stdout.splitlines()
        self.assertEqual(len(lines), 2, r.stdout + r.stderr)
        self.assertTrue(lines[0].startswith("PR QUEUE: 2 new"), lines)
        run = re.search(r"cat '(.+)/brief\.md'", lines[0]).group(1)
        self.assertRegex(lines[1], r"^PR SCAN MARK FAILED rc=[1-9]\d*: .* --mark-only --run '" + re.escape(run) + "'$")
        self.assertFalse((Path(run) / ".marked").exists())   # a retry is still allowed

    def test_a_restarted_monitor_inside_the_interval_does_not_sweep(self):
        first = self.monitor()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertTrue((self.state / ".scan-monitor.stamp").exists())
        before = self.runs()
        p = subprocess.Popen(["bash", str(MONITOR), "--every", "3600", "--once"], env=self.env(),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            out, err = p.communicate(timeout=3)
            self.fail(f"the re-armed loop did not wait: rc={p.returncode} out={out!r} err={err!r}")
        except subprocess.TimeoutExpired:
            pass
        p.terminate()
        out, err = p.communicate(timeout=10)   # TERM ends it at once (the trap kills the sleeping child)
        self.assertEqual(p.returncode, 143, err)
        self.assertEqual(out, "")
        self.assertIn("next in", err)
        self.assertEqual(self.runs(), before)   # no sweep ran

    def test_a_second_monitor_loop_refuses_to_start(self):
        self.monitor()   # leaves a fresh stamp, so the first loop below sleeps instead of sweeping
        p = self.start_waiting_loop("--every", "3600")
        subprocess.run(["sleep", "1.5"])   # it takes the loop lock, reads the stamp, sleeps
        self.assertIsNone(p.poll(), "the first loop should still be sleeping")
        r = self.monitor()
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"^PR SCAN MONITOR: another pr-scan-monitor\.sh already watches this queue")

if __name__ == "__main__":
    unittest.main()
