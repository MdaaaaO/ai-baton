"""`skills/pr-scan/row-state.py`: derives one `state` (+ `section`, `state_label`) per pr-scan
candidate row from the row's own `kind` / `mine` and the pr-review ledger's entries for that PR.
No `gh` call — the brief (`pr-scan/SKILL.md` § Answer) renders by `.section` straight off `queue.json`
instead of re-deriving the grouping itself.

A fixture candidate set (`queue.json` shape, one row per rendered section, plus one extra row showing
an auto-policy follow-up landing in "New — not started" rather than "Follow-up — manual") and a ledger
fixture drive the script directly — no `gh` stub needed, this is a pure function of its two input
files. Every fixture row has a shape `pr-scan.sh` produces: a head we already reviewed arrives as
`kind=done` (or `follow_up` once the author replied) with our review in `mine`, never as `kind=new`;
`test_pr_scan_auto_comment.py` § ReviewedHeadRows proves that end to end against a stub `gh`.
Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_pr_scan_auto_comment import ME, ScanHarness, direct_entry, marker, my_review, pr_json

ROW_STATE = Path(__file__).resolve().parents[2] / "skills" / "pr-scan" / "row-state.py"
REPO = "acme/widgets"

# one made-up 40-char head sha per row, for readability keyed by row number
HEADS = {
    601: "a" * 40, 602: "b" * 40, 603: "c" * 40, 604: "d" * 40,
    605: "e" * 40, 606: "f" * 40, 607: "1" * 40, 608: "2" * 40,
    609: "3" * 40, 610: "4" * 40, 611: "5" * 40, 612: "6" * 40, 613: "7" * 40,
    614: "8" * 40, 615: "c" * 39 + "d", 616: "9" * 39 + "a", 617: "9" * 39 + "b", 618: "9" * 39 + "c",
}
OLD_HEAD_607 = "0" * 40  # the head our prior review on #607 was posted against
OLD_HEAD_608 = "9" * 40  # ditto for #608


def row(pr: int, kind: str = "new", eligible: bool = False, mine: dict | None = None) -> dict:
    return {"repo": REPO, "pr": pr, "head": HEADS[pr], "kind": kind,
            "auto_comment": {"eligible": eligible}, "mine": mine}


QUEUE = [
    row(601),                                   # no ledger entry at all
    row(602),                                   # held on this head
    row(603, kind="follow_up"),                 # author replied in a thread we opened
    row(604, kind="done", mine={"state": "CHANGES_REQUESTED", "review_id": 400004}),  # our REQUEST_CHANGES stands
    row(605, kind="done", mine={"state": "APPROVED", "review_id": 500005}),           # our APPROVE stands
    row(606, kind="done", mine={"state": "COMMENTED", "review_id": 600006}),          # a COMMENT the kit posted
    row(607, kind="re_review", eligible=False),  # review on an older head, manual policy
    row(608, kind="re_review", eligible=True),   # review on an older head, auto policy
    row(609, kind="done"),                       # reviews fetch degraded: the ledger's APPROVE stands in
    row(610, kind="follow_up", mine={"state": "CHANGES_REQUESTED", "review_id": 100010}),  # verdict + a reply
    row(611, kind="done", mine={"state": "COMMENTED", "review_id": 110011}),  # held, then reviewed on that head
    row(612, eligible=True),                     # approve_on_clean gate refused: checks still running (#776)
    row(614),                                   # held on this head only because the body was refused
    row(615),                                   # held for a STOP and for a refused body
    row(613, kind="done", mine={"state": "APPROVED", "review_id": 130013}),  # clean_pending, then the retry approved
    row(616),                                   # a submit ended in exit 7 (uncertain); reviews fetch degraded, none listed
    row(617, kind="done", mine={"state": "COMMENTED", "review_id": 170017}),  # uncertain, but our review is listed
    row(618),                                   # uncertain on an OLDER head only: the new head is an ordinary row
]

LEDGER = [
    {"repo": REPO, "pr": 614, "head": HEADS[614], "status": "held", "reason": "body_refused", "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 615, "head": HEADS[615], "status": "held", "reason": "body_refused", "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 615, "head": HEADS[615], "status": "held", "ts": "2026-09-01T00:01:00Z"},
    {"repo": REPO, "pr": 602, "head": HEADS[602], "status": "held", "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 604, "head": HEADS[604], "status": "reviewed", "event": "REQUEST_CHANGES",
     "review_id": 400004, "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 605, "head": HEADS[605], "status": "reviewed", "event": "APPROVE",
     "review_id": 500005, "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 606, "head": HEADS[606], "status": "reviewed", "event": "COMMENT",
     "review_id": 600006, "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 607, "head": OLD_HEAD_607, "status": "reviewed", "event": "COMMENT",
     "review_id": 700007, "ts": "2026-08-01T00:00:00Z"},
    {"repo": REPO, "pr": 608, "head": OLD_HEAD_608, "status": "reviewed", "event": "COMMENT",
     "review_id": 800008, "ts": "2026-08-01T00:00:00Z"},
    {"repo": REPO, "pr": 609, "head": HEADS[609], "status": "reviewed", "event": "APPROVE",
     "review_id": 900009, "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 610, "head": HEADS[610], "status": "reviewed", "event": "REQUEST_CHANGES",
     "review_id": 100010, "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 611, "head": HEADS[611], "status": "held", "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 611, "head": HEADS[611], "status": "auto_commented", "event": "COMMENT",
     "review_id": 110011, "ts": "2026-09-02T00:00:00Z"},
    {"repo": REPO, "pr": 612, "head": HEADS[612], "status": "clean_pending", "event": "APPROVE", "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 613, "head": HEADS[613], "status": "clean_pending", "event": "APPROVE", "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 613, "head": HEADS[613], "status": "auto_approved_clean", "event": "APPROVE",
     "review_id": 130013, "ts": "2026-09-01T00:05:00Z"},
    {"repo": REPO, "pr": 616, "head": HEADS[616], "status": "uncertain", "event": "COMMENT", "review_id": 160016, "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 617, "head": HEADS[617], "status": "uncertain", "event": "COMMENT", "review_id": 170017, "ts": "2026-09-01T00:00:00Z"},
    {"repo": REPO, "pr": 618, "head": "9" * 40, "status": "uncertain", "event": "COMMENT", "review_id": 180018, "ts": "2026-09-01T00:00:00Z"},
]

EXPECTED = {
    601: ("new", "New — not started"),
    602: ("needs_you", "Needs you"),
    603: ("needs_you", "Needs you"),
    604: ("watching", "Watching"),            # the ball is with the author until they push or reply
    605: ("watching", "Watching"),
    606: ("handled", "Handled this tick"),
    607: ("follow_up", "Follow-up — manual"),
    608: ("follow_up", "New — not started"),
    609: ("watching", "Watching"),
    610: ("needs_you", "Needs you"),          # a reply needs an answer whatever verdict we left
    611: ("handled", "Handled this tick"),    # the review resolved the hold
    612: ("clean_pending", "New — not started"),  # the next tick runs the gate again on this head
    613: ("watching", "Watching"),            # the retry approved: clean_pending is history
    614: ("needs_you", "Needs you"),
    615: ("needs_you", "Needs you"),
    616: ("uncertain", "Needs you"),          # not new (auto): nothing posts again until the walk checks GitHub
    617: ("handled", "Handled this tick"),    # our review is listed: the existing rule wins
    618: ("new", "New — not started"),        # an uncertain row on an older head does not block this head
}


class RowStateSections(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prscan-rowstate-test."))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.queue_path = self.tmp / "queue.json"
        self.ledger_path = self.tmp / "ledger.jsonl"
        self.queue_path.write_text(json.dumps(QUEUE))
        self.ledger_path.write_text("".join(json.dumps(r) + "\n" for r in LEDGER))

    def run_row_state(self) -> list[dict]:
        r = subprocess.run(
            [sys.executable, str(ROW_STATE), "--queue", str(self.queue_path), "--ledger", str(self.ledger_path)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def test_each_row_lands_in_the_expected_section(self):
        out = self.run_row_state()
        by_pr = {r["pr"]: r for r in out}
        self.assertEqual(set(by_pr), set(EXPECTED))
        for pr, (state, section) in EXPECTED.items():
            got = by_pr[pr]
            self.assertEqual(got["state"], state, f"pr {pr}: {got}")
            self.assertEqual(got["section"], section, f"pr {pr}: {got}")

    def test_handled_row_links_the_review_id_in_its_label(self):
        out = self.run_row_state()
        row606 = next(r for r in out if r["pr"] == 606)
        self.assertIn("600006", row606["state_label"])

    def test_watching_label_names_the_verdict_that_stands(self):
        by_pr = {r["pr"]: r for r in self.run_row_state()}
        self.assertEqual(by_pr[604]["state_label"], "watching (you requested changes)")
        self.assertEqual(by_pr[605]["state_label"], "watching (you approved)")
        self.assertEqual(by_pr[610]["state_label"], "needs you (author replied)")

    def test_held_label_tells_a_refused_body_from_a_stop(self):
        by_pr = {r["pr"]: r for r in self.run_row_state()}
        self.assertEqual(by_pr[602]["state_label"], "needs you (STOP)")
        self.assertEqual(by_pr[614]["state_label"], "needs you (body refused)")
        self.assertEqual(by_pr[615]["state_label"], "needs you (STOP)")  # a STOP hold beside the refused body wins

    def test_clean_pending_row_says_it_retries_the_gate(self):
        by_pr = {r["pr"]: r for r in self.run_row_state()}
        self.assertEqual(by_pr[612]["state_label"], "approve pending checks (retry gate)")

    def test_uncertain_row_needs_you_and_a_listed_review_wins(self):
        by_pr = {r["pr"]: r for r in self.run_row_state()}
        self.assertEqual(by_pr[616]["state_label"], "needs you (post uncertain)")
        self.assertNotEqual(by_pr[617]["state"], "uncertain")

    def test_missing_ledger_file_leaves_only_what_the_rows_carry(self):
        missing = self.tmp / "no-such-ledger.jsonl"
        r = subprocess.run(
            [sys.executable, str(ROW_STATE), "--queue", str(self.queue_path), "--ledger", str(missing)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = json.loads(r.stdout)
        by_pr = {row["pr"]: row for row in out}
        # #603 is still "needs_you" on an empty ledger — `kind=follow_up` alone drives that state
        self.assertEqual(by_pr[603]["section"], "Needs you")
        self.assertEqual(by_pr[601]["section"], "New — not started")
        self.assertEqual(by_pr[602]["section"], "New — not started")  # no ledger entry -> no hold to find
        self.assertEqual(by_pr[605]["section"], "Watching")           # the row's own review carries the APPROVE
        self.assertEqual(by_pr[609]["section"], "Handled this tick")  # no ledger event to stand in for it
        self.assertIn("600006", by_pr[606]["state_label"])            # review id off the row when the ledger has none

    HELD = '{"repo":"a/b","pr":2,"head":"h","status":"held"}'

    def test_each_unusable_ledger_line_is_reported_with_number_and_reason_then_the_run_fails_closed(self):
        self.ledger_path.write_text('7\n' + self.HELD + '\n{"repo":"a/b","pr":3,"status":"held"}\nnot json\n')
        r = self.run_raw()
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "")
        lines = [ln for ln in r.stderr.splitlines() if "skipped ledger line" in ln]
        self.assertEqual(len(lines), 3, r.stderr)
        self.assertIn("line 1 ", lines[0])
        self.assertIn("line 3 ", lines[1])
        self.assertIn("without head", lines[1])
        self.assertIn("line 4 ", lines[2])

    def test_an_array_line_holding_a_held_row_never_lets_the_head_read_as_new(self):
        self.queue_path.write_text(json.dumps([{"repo": "a/b", "pr": 1, "head": "abc", "kind": "new"}]))
        self.ledger_path.write_text('[{"repo":"a/b","pr":1,"head":"abc","status":"held"}]\n')
        r = self.run_raw()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        self.assertIn("line 1", r.stderr)

    def test_a_scalar_line_fails_closed(self):
        self.ledger_path.write_text("7\n")
        r = self.run_raw()
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "")

    def test_an_object_without_head_fails_closed(self):
        self.ledger_path.write_text('{"repo":"a/b","pr":1,"status":"held"}\n')
        r = self.run_raw()
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("without head", r.stderr)

    def test_a_clean_ledger_is_unchanged_and_silent(self):
        r = self.run_raw()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stderr, "")
        self.assertEqual(len(json.loads(r.stdout)), len(QUEUE))

    def test_a_glued_line_is_read_whole_with_one_note_and_keeps_its_head_from_looking_new(self):
        self.queue_path.write_text(json.dumps([{"repo": "a/b", "pr": 5, "head": "h5", "kind": "new"}]))
        self.ledger_path.write_text('{"repo":"a/b","pr":5,"head":"h5","status":"held"}{"repo":"x/y","pr":9,"head":"z"}\n')
        r = self.run_raw()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len([ln for ln in r.stderr.splitlines() if ln.strip()]), 1, r.stderr)
        self.assertEqual(json.loads(r.stdout)[0]["state"], "needs_you")

    def test_invalid_utf8_in_the_ledger_does_not_crash(self):
        self.ledger_path.write_bytes(b'{"repo":"a/b","pr":1,"head":"h","note":"\xff"}\n')
        r = self.run_raw()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def run_raw(self):
        return subprocess.run(
            [sys.executable, str(ROW_STATE), "--queue", str(self.queue_path), "--ledger", str(self.ledger_path)],
            capture_output=True, text=True, timeout=30,
        )


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class UnreviewedHeadRow(ScanHarness, unittest.TestCase):
    """#848: only our review with the `pr-review:v1` marker anchors `my_head`. An empty-body review of ours on the
    live head (a thread reply) beside a marker review on an old head is a re_review row, not a done one."""

    def test_a_marker_review_on_an_old_head_and_an_empty_body_one_on_the_live_head_is_re_review(self):
        self.write_config(prios=[1])
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["sweep_repos"] = [REPO]
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        old, head = "a" * 40, "b" * 40
        marker = my_review("COMMENTED", old, 8001)
        marker["body"] = f"fine\n<!-- pr-review:v1 head={old} base={'c' * 40} by={ME} -->"
        sweep = [{"number": 801, "updatedAt": "2099-01-01T00:00:00Z", "isDraft": False,
                  "author": {"login": "alice", "is_bot": False}, "headRefOid": head}]
        pr = {"user": {"login": "alice"}, "draft": False, "updated_at": "2099-01-01T00:00:00Z", "state": "open",
              "head": {"sha": head}, "base": {"ref": "main"}, "additions": 3, "deletions": 1, "changed_files": 1,
              "html_url": f"https://example.test/{REPO}/pull/801", "title": "pr 801",
              "requested_reviewers": [], "requested_teams": []}
        env = self.env(STUB_SWEEP_JSON=json.dumps(sweep), STUB_PR_801_JSON=json.dumps(pr),
                       STUB_REVIEWS_801_JSON=json.dumps([marker, my_review("COMMENTED", head, 8002)]))
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.row(801)["kind"], "re_review", self.queue())
        self.assertIn("done=0 ", r.stdout)

    def test_every_review_shape_of_ours_gets_its_row_and_no_unattended_gain(self):
        """One sweep over the review shapes of ours (live head H, older head O): kind and both unattended gates (A auto-approve, C auto-comment).
        Against origin/main the rows below were: bodiless_H, dismissed_*_H dropped; bodiless_O and dismissed_marker_O re_review. None gains a gate."""
        self.write_config(prios=[1])
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["auto_approve"] = {"mode": "live", "bot_authors": [], "max_files": 10, "max_lines": 200}
        cfg["auto_comment"]["max_per_tick"] = 50
        cfg["max_rows"] = 50
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        H, O = "a" * 40, "b" * 40
        cases = {   # name: (reviews, kind or None when dropped, A eligible, C eligible)
            "none": ([], "new", True, True),
            "bodiless_H": ([my_review("COMMENTED", H, 1)], "new", False, False),
            "bodiless_O": ([my_review("COMMENTED", O, 1)], "new", False, False),
            "dismissed_marker_H": ([my_review("DISMISSED", H, 1, marker(H))], "new", False, False),
            "dismissed_marker_O": ([my_review("DISMISSED", O, 1, marker(O))], "new", False, False),
            "marker_O": ([my_review("COMMENTED", O, 1, marker(O))], "re_review", True, False),
            "marker_O_bodiless_H": ([my_review("COMMENTED", O, 1, marker(O)), my_review("COMMENTED", H, 2)], "re_review", True, False),
            "approved_O": ([my_review("APPROVED", O, 1)], "re_review", True, False),
            "body_O": ([my_review("COMMENTED", O, 1, "hand summary")], "re_review", True, False),
            "dismissed_then_marker_O": ([my_review("DISMISSED", O, 1, marker(O)), my_review("COMMENTED", O, 2, marker(O))], "re_review", True, False),
            "marker_H": ([my_review("COMMENTED", H, 1, marker(H))], None, None, None),
            "body_H": ([my_review("COMMENTED", H, 1, "hand summary")], None, None, None),
        }
        names = list(cases)
        stub = {"STUB_DIRECT_JSON": json.dumps([direct_entry(900 + i, "alice", "2026-01-03T00:00:00Z") for i in range(len(names))])}
        for i, n in enumerate(names):
            stub[f"STUB_PR_{900 + i}_JSON"] = json.dumps(pr_json(900 + i, "alice", H))
            stub[f"STUB_REVIEWS_{900 + i}_JSON"] = json.dumps(cases[n][0])
        r = self.run_scan(self.env(use_py_shim=True, **stub))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        queue = {q["pr"]: q for q in self.queue()}
        for i, n in enumerate(names):
            _, kind, a, c = cases[n]
            if kind is None:
                self.assertNotIn(900 + i, queue, n)
                continue
            row = queue[900 + i]
            self.assertEqual((n, row["kind"], row["auto"]["eligible"], row["auto_comment"]["eligible"]), (n, kind, a, c), row)
        self.assertEqual(queue[901]["auto_comment"]["reason"], "own review activity on this PR, none that counts")


if __name__ == "__main__":
    unittest.main()
