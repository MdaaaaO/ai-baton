"""swarm-status's script: the digest from a fixture ledger (six sections, the operator's four lines), when one is due, and the
record the swarm panel reads. A brand-new script, so there is no main copy to run these against.
Stdlib unittest. Run: make -C .claude/context-db test T=test_swarm_status."""
from __future__ import annotations
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent / "bin"))
from tests import hermetic_env  # noqa: E402

KIT = HERE.parents[1]
LEASE = KIT / "context-db" / "bin" / "lease.py"
DIGEST = KIT / "skills" / "swarm-status" / "scripts" / "digest.py"
SWARM = KIT / "context-db" / "bin" / "swarm.py"
BRIEF = KIT / "skills" / "pr-open" / "operator_brief.py"
KEY = "epic-1"
NOW = "2026-11-05T12:00:00Z"
SECTIONS = ("Shipped", "Blocked", "Decisions open", "Spend", "Stalls", "Next")


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.env = hermetic_env(Path(self._tmp.name).resolve())
        self.root = Path(self.env["CONTEXT_ROOT"])
        self.root.mkdir()

    def run_py(self, script: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, env=self.env,
                              input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL)

    def ok(self, script: Path, *args: str, stdin: str | None = None) -> str:
        p = self.run_py(script, *args, stdin=stdin)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    def ledger_file(self) -> Path:
        return self.root / "state" / "swarm" / f"{KEY}.json"

    def patch(self, ticket: str, **fields) -> None:
        led = json.loads(self.ledger_file().read_text(encoding="utf-8"))
        led["tickets"][ticket].update(fields)
        self.ledger_file().write_text(json.dumps(led), encoding="utf-8")

    def fixture(self) -> None:
        """Ticket 1 merged, 2 blocked on a FAIL, 3 claimed and stalled, 4 ready; one open decision; the plan approved."""
        self.ok(SWARM, "init", KEY, "--repo", "owner/repo", "--session", "orch-1", "--epic-usd", "10")
        for t in "1234":
            self.ok(SWARM, "add", KEY, t)
        self.ok(SWARM, "approve", KEY, "--decision", "go on the plan")
        self.ok(SWARM, "decision", KEY, "--question", "keep the old flag name?", "--for-ticket", "4")
        self.ok(SWARM, "assign", KEY, "3", "--kind", "subagent", "--name", "lane-3", "--branch", "feat/3-x")
        self.patch("1", status="done", pr=101, title="the first piece", spent=1.5)
        self.patch("2", status="blocked", blocked={"reason": "FAIL on the merged commit", "who": "owner"}, spent=2.0)
        self.patch("3", status="claimed", last_progress="2026-11-05T08:00:00Z", spent=0.75)

    def render(self, *extra: str) -> str:
        return self.ok(DIGEST, "render", KEY, "--now", NOW, *extra)

    def tracker(self, kind: str, template: str) -> None:
        d = self.root / "reference" / "env"
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.json").write_text(json.dumps({"environment": "ci", "tracker": {"kind": kind, "url_template": template}}),
                                       encoding="utf-8")

    def post(self, at: str, *, facts: bool = True) -> None:
        """Record a posted digest: through `digest.py posted` (with its facts), or the bare record an older run wrote."""
        if facts:
            self.ok(DIGEST, "posted", KEY, "--now", at, stdin="text\n")
            return
        path = self.root / "state" / "swarm" / KEY / "digest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"at": at, "text": "text\n"}), encoding="utf-8")


class Render(Case):
    def test_six_sections_in_order_then_the_operator_lines(self):
        """DW-4: the digest from a fixture ledger."""
        self.fixture()
        out = self.render()
        heads = [line.strip("*") for line in out.splitlines() if line.startswith("**")]
        self.assertEqual(heads, [*(x for x in SECTIONS if x != "Stalls"), "For the operator"])  # an empty section is left out
        for label in ("Can now", "Do differently", "Check with", "Not covered"):
            self.assertIn(f"- {label}: ", out)

    def test_the_sections_carry_the_ledger(self):
        self.fixture()
        out = self.render()
        self.assertIn("#1 the first piece (PR #101, done)", out)
        self.assertIn("#2: FAIL on the merged commit; owner must act", out)
        self.assertIn("keep the old flag name? (#4)", out)
        self.assertIn("Budget: $4.25 of $10.00", out)
        self.assertIn("#3 lane-3: $0.75 / no cap", out)
        self.assertIn("assign #4", out)

    def test_the_first_line_is_marked_and_the_text_is_stable(self):
        self.fixture()
        a, b = self.render(), self.render()
        self.assertEqual(a, b)
        self.assertIn("<!-- swarm-digest -->", a.splitlines()[0])

    def test_the_operator_lines_pass_the_brief_check(self):
        self.fixture()
        out = self.render()
        block = "## For the operator\n" + out.split("**For the operator**\n", 1)[1]
        p = self.run_py(BRIEF, "check", "-", stdin=block + "\nsession `x`\n")
        self.assertEqual((p.returncode, p.stderr.strip()), (0, ""), p.stderr)

    def test_an_empty_epic_says_nothing_in_every_section(self):
        self.ok(SWARM, "init", KEY, "--repo", "owner/repo", "--session", "orch-1")
        out = self.render()
        self.assertNotIn("- Nothing.", out)
        for name in ("Shipped", "Decisions open", "Stalls"):
            self.assertNotIn(f"**{name}**", out)
        self.assertIn("Approve the plan", out)

    def test_json_has_the_six_sections_and_four_lines(self):
        self.fixture()
        d = json.loads(self.render("--json"))
        for name in SECTIONS:
            self.assertIn(name, d)
        self.assertEqual(len(d["operator"]), 4)

    def test_the_orchestrator_is_not_a_worker_in_not_covered(self):
        """One worker and the orchestrator both unread: the line says 1 worker, not 2."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("digest_under_test", DIGEST)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rep = {"plan_approved": True, "no_assign": [], "wave": None}
        budget = {"unread": [{"who": "1"}, {"who": "orchestrator"}]}
        lines = mod.operator_lines({"key": KEY}, {"_rep": rep, "_budget": budget, "Shipped": [], "Decisions open": []})
        self.assertEqual(lines[3], "- Not covered: Spend of 1 worker with no reading.")

    def test_the_owners_asks_of_the_integrate_step_are_in_decisions_open(self):
        """Step 7 files `needs owner of <path>` and `needs the owner's merge` as decisions; render shows them as they are."""
        self.fixture()
        self.ok(SWARM, "decision", KEY, "--question", "needs owner of infra/deploy.yaml: only the author can review it",
                "--for-ticket", "3")
        self.ok(SWARM, "decision", KEY, "--question", "needs the owner's merge of PR 12: hooks/x.sh", "--for-ticket", "4")
        out = self.render()
        self.assertIn("needs owner of infra/deploy.yaml", out)
        self.assertIn("needs the owner's merge of PR 12", out)

    def test_a_dropped_row_is_not_in_blocked(self):
        self.fixture()
        self.ok(SWARM, "status", KEY, "4", "parked", "--reason", "scope cut")
        self.assertIn("#4: parked, scope cut", self.render())
        self.ok(SWARM, "add", KEY, "4", "--update", "--drop", "--reason", "delta: not needed")
        self.assertNotIn("#4: parked", self.render())

    def test_a_verified_row_is_shipped(self):
        self.fixture()
        self.patch("4", status="verified", title="the fourth")
        self.assertIn("#4 the fourth (verified)", self.render())

    def test_no_ledger_is_exit_1(self):
        self.assertEqual(self.run_py(DIGEST, "render", "nope").returncode, 1)

    def test_render_writes_nothing(self):
        self.fixture()
        before = self.ledger_file().read_bytes()
        self.render()
        self.assertEqual(self.ledger_file().read_bytes(), before)
        self.assertFalse((self.root / "state" / "swarm" / KEY / "digest.json").exists())


def bare_keys(text: str) -> list[str]:
    """What is left of the text outside links and code spans that looks like a key or a PR."""
    rest = re.sub(r"`[^`]*`", "", re.sub(r"\[[^\]]*\]\([^)]*\)", "", text))
    return re.findall(r"#\d+|epic-1|(?:HOLD|STOP|budget:|waits on|assign|integrate)\s+(?:on\s+)?\d+\b", rest)


class Changed(Case):
    def test_an_unchanged_section_and_an_old_line_are_left_out_and_open_asks_stay(self):
        """DW-2: after a posted digest only what is new prints; a line shipped two digests ago is in neither."""
        self.fixture()
        self.post(NOW)
        out = self.render()
        self.assertNotIn("the first piece", out)
        self.assertNotIn("**Shipped**", out)
        self.assertNotIn("**Stalls**", out)
        self.assertIn("#2: FAIL on the merged commit; owner must act", out)  # Blocked prints in full
        self.assertIn("keep the old flag name? (#4)", out)  # so does Decisions open
        self.patch("4", status="done", title="the fourth")
        self.assertIn("#4 the fourth (done)", self.render())
        self.post("2026-11-05T13:00:00Z")
        later = self.ok(DIGEST, "render", KEY, "--now", "2026-11-05T17:00:00Z")
        self.assertNotIn("the first piece", later)
        self.assertNotIn("the fourth", later)
        self.assertIn("#2: FAIL", later)

    def test_the_first_digest_prints_every_line_and_a_clear_one_has_no_marker_of_trouble(self):
        self.fixture()
        self.assertIn("the first piece", self.render())
        self.assertTrue(self.render().startswith("🔴"))
        self.ok(SWARM, "init", "epic-2", "--repo", "owner/repo", "--session", "orch-1")
        self.ok(SWARM, "approve", "epic-2", "--decision", "go on the plan")
        out = self.ok(DIGEST, "render", "epic-2", "--now", NOW)
        self.assertTrue(out.startswith("🟢"))

    def test_the_chat_form_is_short_and_every_key_and_pr_is_a_link(self):
        """DW-3: no marker, 8 lines at most with `+<n> more`, every key and PR a link."""
        self.tracker("github", "https://tracker.example/{repo}/issues/{key}")
        self.fixture()
        small = self.render("--chat")
        self.assertNotIn("<!--", small)
        self.assertIn("[#2](https://tracker.example/owner/repo/issues/2)", small)
        self.assertEqual(bare_keys(small), [])
        for n in range(8):
            self.ok(SWARM, "decision", KEY, "--question", f"question {n}?", "--for-ticket", "4")
        out = self.render("--chat")
        lines = out.strip().splitlines()
        self.assertLessEqual(len(lines), 8)
        self.assertRegex(lines[-1], r"^\+\d+ more")
        self.assertNotIn("<!--", out)
        self.assertEqual(bare_keys(out), [])
        self.assertIn("(https://tracker.example/owner/repo/issues/epic-1)", lines[-1])

    def lively(self) -> None:
        """The fixture plus a HOLD on a ticket, a worker over its spend cap and a STOP on the epic."""
        self.fixture()
        self.ok(SWARM, "hold", KEY, "3", "--releaser", "owner", "--reason", "waiting on the owner")
        self.patch("3", budget_cap=0.5)
        self.ok(LEASE, "stop", KEY, "--reason", "owner paused")
        self.ok(SWARM, "hold", KEY, KEY, "--releaser", "owner", "--reason", "paused")

    def test_a_hold_a_breach_and_a_stop_are_linked_too(self):
        """Every key goes through the one link helper: HOLD, a `Signal:` line and `STOP` included, in both forms."""
        self.tracker("jira", "https://jira.example/browse/{key}")
        self.lively()
        for extra in ((), ("--chat",)):
            out = self.render(*extra)
            self.assertEqual(bare_keys(out), [], out)
        full = self.render()
        self.assertIn("HOLD [#3](https://jira.example/browse/3):", full)
        self.assertIn("Signal: [#3](https://jira.example/browse/3) spent $0.75 of $0.50; recommended: a STOP or HOLD that `assign` obeys stands", full)

    def test_a_breach_is_compared_by_who_and_which_cap_not_by_its_figures(self):
        """While a breach lives, spend moving alone is no change: no digest goes out every window."""
        self.lively()
        out = self.render()
        self.assertIn("Signal:", out)
        self.post(NOW)
        self.patch("3", spent=0.9)
        self.assertEqual(self.ok(DIGEST, "due", KEY, "--now", "2026-11-05T17:00:00Z").strip(), "not due: unchanged")
        self.ok(SWARM, "hold", KEY, "4", "--releaser", "owner", "--reason", "new")
        self.assertEqual(self.ok(DIGEST, "due", KEY, "--now", "2026-11-05T17:00:00Z").strip(), "due")

    def test_an_orchestrator_breach_renders_as_a_hand_off_signal(self):
        """An orchestrator's breach has no ticket: the digest renders it, and `due` reads its facts (both raised
        AttributeError on main), and the pool stays open."""
        self.fixture()
        led = json.loads(self.ledger_file().read_text(encoding="utf-8"))
        led["spend"] = {"orchestrators": {"orch-sid": {"total": 1.0, "split_streak": 12}}, "current": "orch-sid"}
        self.ledger_file().write_text(json.dumps(led), encoding="utf-8")
        for extra in ((), ("--chat",)):
            p = self.run_py(DIGEST, "render", KEY, "--now", NOW, *extra)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertNotIn("Traceback", p.stderr)
        self.assertIn("Signal: the orchestrator carried the split hint for 12 turns, cap 10; recommended: hand off the "
                      "orchestrator", self.render())
        self.post(NOW)
        p = self.run_py(DIGEST, "due", KEY, "--now", "2026-11-05T17:00:00Z")
        self.assertNotIn("facts unavailable", p.stderr)
        self.assertEqual(p.stdout.strip(), "not due: unchanged")

    def test_what_landed_after_the_render_is_not_stored_as_reported(self):
        """The facts of the rendered text are stored, not those of the ledger at `posted`."""
        self.fixture()
        text = self.render()
        self.patch("4", status="blocked", blocked={"reason": "FAIL late", "who": "owner"})
        self.ok(DIGEST, "posted", KEY, "--now", NOW, stdin=text)
        self.assertEqual(self.ok(DIGEST, "due", KEY, "--now", "2026-11-05T17:00:00Z").strip(), "due")
        self.assertIn("#4: FAIL late; owner must act", self.ok(DIGEST, "render", KEY, "--now", "2026-11-05T17:00:00Z"))

    def test_the_chat_form_cuts_the_section_lines_and_keeps_do_differently(self):
        self.tracker("github", "https://tracker.example/{repo}/issues/{key}")
        self.fixture()
        for n in range(9):
            self.ok(SWARM, "decision", KEY, "--question", f"question {n}?", "--for-ticket", "4")
        lines = self.render("--chat").strip().splitlines()
        self.assertEqual(len(lines), 8)
        self.assertTrue(lines[0].startswith(("🔴", "🟢")))
        self.assertTrue(any(x.startswith("Do differently:") for x in lines))
        self.assertRegex(lines[-1], r"^\+\d+ more")

    def test_a_facts_failure_makes_the_digest_due_and_breaks_nothing(self):
        import io
        import contextlib
        import swarm
        from datetime import datetime, timezone
        from unittest import mock
        self.fixture()
        self.post(NOW)
        led = json.loads(self.ledger_file().read_text(encoding="utf-8"))
        later = datetime(2026, 11, 5, 17, tzinfo=timezone.utc)
        err = io.StringIO()
        with mock.patch.dict("os.environ", self.env), mock.patch.object(swarm, "current_facts", side_effect=RuntimeError("x")), \
                contextlib.redirect_stderr(err):
            st = swarm.digest_state(led, later)
        self.assertEqual((st["due"], st["why"]), (True, "window"))
        self.assertEqual(err.getvalue().count("\n"), 1)

    def test_a_shipped_pr_is_a_link_in_chat_and_off_github(self):
        self.tracker("jira", "https://jira.example/browse/{key}")
        self.fixture()
        out = self.render()
        self.assertIn("[PR #101](https://github.com/owner/repo/pull/101)", out)

    def test_off_github_the_tracker_text_holds_no_key_outside_a_link_spend_included(self):
        """DW-4: a tracker that is not GitHub, the first digest prints every Spend line."""
        self.tracker("jira", "https://jira.example/browse/{key}")
        self.fixture()
        out = self.render()
        self.assertIn("**Spend**", out)
        self.assertIn("[#3](https://jira.example/browse/3) lane-3: $0.75", out)
        self.assertEqual(bare_keys(out), [])


class Due(Case):
    def due(self, now: str, *extra: str) -> str:
        return self.ok(DIGEST, "due", KEY, "--now", now, *extra).strip()

    def test_due_before_the_first_post_then_after_the_window(self):
        self.fixture()
        self.assertEqual(self.due(NOW), "due")
        self.post(NOW, facts=False)
        self.assertEqual(self.due("2026-11-05T15:59:00Z"), "not due: next 2026-11-05T16:00:00Z")
        self.assertEqual(self.due("2026-11-05T16:00:00Z"), "due")

    def test_an_unchanged_ledger_is_not_due_after_the_window_on_both_paths(self):
        """DW-1: window case, same facts as the last digest: `due` and the tick both say not due, `unchanged`; a change is due."""
        self.fixture()
        self.post(NOW)
        later = "2026-11-05T16:00:00Z"
        self.assertEqual(self.due(later), "not due: unchanged")
        tick = json.loads(self.ok(SWARM, "tick", KEY, "--json", "--now", later))["digest"]
        self.assertEqual((tick["due"], tick["why"]), (False, "unchanged"))
        self.patch("4", status="done", title="the fourth")
        self.assertEqual(self.due(later), "due")
        tick = json.loads(self.ok(SWARM, "tick", KEY, "--json", "--now", later))["digest"]
        self.assertEqual((tick["due"], tick["why"]), (True, "window"))

    def test_the_tick_and_due_give_the_same_answer(self):
        """#743 DW-2: one rule behind `digest.py due` and the tick's `digest` field."""
        self.fixture()
        cases = [(NOW, None, ()), ("2026-11-05T15:59:00Z", NOW, ()), ("2026-11-05T16:00:00Z", NOW, ()),
                 ("2026-11-05T12:30:00Z", NOW, ("--wave-end",))]
        for now, posted, extra in cases:
            with self.subTest(now=now, posted=posted, extra=extra):
                if posted:
                    self.post(posted, facts=False)
                said = self.due(now, *extra)
                tick = json.loads(self.ok(SWARM, "tick", KEY, "--json", "--now", now))["digest"]
                if not extra:
                    self.assertEqual(said, "due" if tick["due"] else f"not due: next {tick['next']}")
                else:
                    self.assertEqual(said, "due")

    def test_a_wave_end_is_due_inside_the_window(self):
        self.fixture()
        self.ok(DIGEST, "posted", KEY, "--now", NOW, stdin="text\n")
        self.assertEqual(self.due("2026-11-05T12:30:00Z", "--wave-end"), "due")

    def test_digest_hours_is_read_from_the_store(self):
        self.fixture()
        d = self.root / "reference" / "env"
        d.mkdir(parents=True)
        (d / "config.json").write_text(json.dumps({"environment": "ci", "swarm": {"digest_hours": 1}}), encoding="utf-8")
        self.post(NOW, facts=False)
        self.assertEqual(self.due("2026-11-05T13:00:00Z"), "due")

    def test_posted_records_time_and_text_and_refuses_empty(self):
        self.fixture()
        self.ok(DIGEST, "posted", KEY, "--now", NOW, stdin="the digest\n")
        rec = json.loads((self.root / "state" / "swarm" / KEY / "digest.json").read_text(encoding="utf-8"))
        self.assertEqual((rec["at"], rec["text"]), (NOW, "the digest\n"))
        self.assertEqual(sorted(rec["facts"]), sorted(SECTIONS))
        self.assertIn("#2: FAIL on the merged commit; owner must act", rec["facts"]["Blocked"])
        self.assertFalse([x for x in rec["facts"]["Spend"] if x.startswith(("Budget:", "- "))])
        self.assertEqual(self.run_py(DIGEST, "posted", KEY, stdin="  \n").returncode, 2)


if __name__ == "__main__":
    unittest.main()
