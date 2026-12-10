"""session.py / kit_profile without an env store, with a broken one, and the registry doc round trip. Stdlib unittest.
Run: make -C .claude/context-db test."""
from __future__ import annotations
import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from tests import live_workspace

BIN = Path(__file__).resolve().parents[1] / "bin"


def run(script: str, *args: str, root: Path, env: dict | None = None, bin_dir: Path = BIN) -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items() if k not in ("WORKSPACE_TZ", "CLAUDE_CODE_SESSION_ID")}
    e.update({"CONTEXT_ROOT": str(root), **(env or {})})
    return subprocess.run([sys.executable, str(bin_dir / script), *args], env=e, cwd=bin_dir, capture_output=True, text=True)


class NoStore(unittest.TestCase):
    """the session scripts and kit_profile degrade to defaults with ONE warning when no env store exists."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".context"   # never created: the state env-init starts from

    def tearDown(self):
        self.tmp.cleanup()

    def test_kit_profile_defaults_and_one_warning(self):
        r = run("kit_profile.py", "tz", root=self.root)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "UTC"), r.stderr)
        self.assertEqual(r.stderr.count("no env store"), 1)
        r = run("kit_profile.py", "name", root=self.root)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "local"))
        r = run("kit_profile.py", "get", "tracker.key_regex", root=self.root)
        self.assertEqual(r.returncode, 1)  # unset → exit 1 as before, no traceback
        self.assertNotIn("Traceback", r.stderr)

    def test_session_register_touch_end_work_without_a_store(self):
        r = run("session.py", "register", "--name", "t-one", "--no-stats", "--epic", "E-1", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(r.stderr.count("no env store"), 1)
        self.assertTrue((self.root / "sessions" / "t-one.md").is_file())
        self.assertTrue((self.root / "SESSION_INDEX.md").is_file())
        r = run("session.py", "touch", "--name", "t-one", "--no-stats", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run("session.py", "end", "--name", "t-one", "--no-stats", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("status: ended", (self.root / "sessions" / "t-one.md").read_text(encoding="utf-8"))
        r = run("session_stats.py", "--session-id", "none", root=self.root)
        self.assertEqual(r.returncode, 3)  # no transcript = no stats, never an error
        self.assertNotIn("Traceback", r.stderr)


class BrokenStore(unittest.TestCase):
    def test_invalid_config_json_is_a_one_line_error(self):
        # invalid config.json was a raw traceback in every importer
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".context"
            (root / "reference" / "env").mkdir(parents=True)
            (root / "reference" / "env" / "config.json").write_text("{not json", encoding="utf-8")
            for script, args in (("kit_profile.py", ["name"]), ("session.py", ["register", "--name", "x", "--no-stats"]),
                                 ("kb.py", ["config"])):
                r = run(script, *args, root=root)
                # the exit-code contract: an I/O error is 2 in kb.py / kit_profile.py; session.py still says 1
                self.assertEqual(r.returncode, 1 if script == "session.py" else 2, (script, r.stderr))
                self.assertNotIn("Traceback", r.stderr, script)
                self.assertIn("config.json: invalid JSON", r.stderr, script)


class RegistryDoc(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".context"
        r = run("kb.py", "init", "--blank", root=self.root)
        assert r.returncode == 0, r.stderr

    def tearDown(self):
        self.tmp.cleanup()

    def test_unknown_frontmatter_keys_survive_a_touch(self):
        # write_doc emitted only FIELDS, so a key from a newer kit or a hand-added note vanished on the next touch
        r = run("session.py", "register", "--name", "t-two", "--no-stats", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        p = self.root / "sessions" / "t-two.md"
        text = p.read_text(encoding="utf-8")
        p.write_text(text.replace("updated:", "owner_note: keep me\nupdated:", 1), encoding="utf-8")
        r = run("session.py", "touch", "--name", "t-two", "--no-stats", "--working", "x", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = p.read_text(encoding="utf-8")
        self.assertIn("owner_note: keep me", text)
        self.assertIn("working_on: x", text)
        self.assertEqual(text.count("session: t-two"), 1)

    def test_registered_is_stamped_when_a_lane_starts_and_kept_by_touch_end_and_a_live_re_register(self):
        # gen_sessions counts a hand-off consumed only when its successor REGISTERED after the end: a lane that was
        # already live must keep its start stamp through every keep-alive, or its next touch would pass for a successor
        r = run("session.py", "register", "--name", "t-reg", "--no-stats", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        p = self.root / "sessions" / "t-reg.md"

        def field(k: str) -> str:
            return next(ln.split(":", 1)[1].strip() for ln in p.read_text(encoding="utf-8").splitlines()
                        if ln.startswith(k + ":"))

        self.assertEqual(field("registered"), field("heartbeat"))
        old = "2026-01-01T00:00:00Z"
        p.write_text(p.read_text(encoding="utf-8").replace(f"registered: {field('registered')}", f"registered: {old}", 1),
                     encoding="utf-8")
        for args in (("touch", "--working", "x"), ("register", "--working", "y"), ("end",)):
            with self.subTest(step=args[0]):
                r = run("session.py", args[0], "--name", "t-reg", "--no-stats", *args[1:], root=self.root)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(field("registered"), old)
        r = run("session.py", "register", "--name", "t-reg", "--no-stats", root=self.root)  # an ended lane restarts
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotEqual(field("registered"), old)
        self.assertEqual(field("registered"), field("heartbeat"))

    def _load_session_mod(self):
        # session.py computes CTX (and so the ledger path) from CONTEXT_ROOT at exec time — kit_profile is already
        # imported by earlier modules with the suite's store, which is fine: the ledger never goes through ENV_DIR.
        # The suite's CONTEXT_ROOT is restored afterwards, so later modules keep their throw-away store.
        with unittest.mock.patch.dict(os.environ, {"CONTEXT_ROOT": str(self.root)}):
            spec = importlib.util.spec_from_file_location("session_under_test", BIN / "session.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return mod

    def test_ledger_row_tolerates_a_partial_stats_dict(self):
        mod = self._load_session_mod()
        (self.root / "sessions").mkdir(exist_ok=True)
        mod._ledger_append({"session": "t3", "heartbeat": "2026-09-26T10:00:00Z"}, {"turns": 3, "tokens": {"cache_read": 10}})
        row = (self.root / "sessions" / "_ledger.md").read_text(encoding="utf-8").splitlines()[-1]
        self.assertTrue(row.startswith("| "), row)
        self.assertIn("| `t3` | - | 3 |", row)
        self.assertEqual(row.count("|"), 15)  # every column present, missing fields as zeros

    def test_a_new_ledger_starts_with_the_type_frontmatter(self):
        # types/ledger.json's doc needs the frontmatter every ctx-store doc needs; a brand new ledger gets it up front.
        mod = self._load_session_mod()
        (self.root / "sessions").mkdir(exist_ok=True)
        mod._ledger_append({"session": "new1", "heartbeat": "2026-09-26T10:00:00Z"}, {"turns": 1})
        text = (self.root / "sessions" / "_ledger.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\ntitle: Session ledger\ntype: ledger\ndomain: sessions\n---\n\n"), text[:200])
        self.assertIn("# Session ledger", text)
        self.assertIn("| `new1` |", text)

    def test_an_existing_ledger_without_frontmatter_gets_it_prepended_once(self):
        # A ledger written before this fix has no frontmatter; the next append gives it one, in place, once — not
        # on every subsequent append.
        mod = self._load_session_mod()
        (self.root / "sessions").mkdir(exist_ok=True)
        ledger = self.root / "sessions" / "_ledger.md"
        old_row = "| 2026-09-25 09:00 | `s0` | - | 1 | 0.0 | 0 | 0 | 0 | 0 (0+0) | 0 | 0 | 0 | 0 | 0 |\n"
        ledger.write_text(mod.LEDGER_HEADER + old_row, encoding="utf-8")
        mod._ledger_append({"session": "s1", "heartbeat": "2026-09-26T11:00:00Z"}, {"turns": 2})
        text = ledger.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(mod.LEDGER_FRONTMATTER), text[:200])
        self.assertIn("| `s0` |", text)
        self.assertIn("| `s1` |", text)
        self.assertEqual(text.count("title: Session ledger"), 1)  # prepended once
        mod._ledger_append({"session": "s2", "heartbeat": "2026-09-26T12:00:00Z"}, {"turns": 3})  # a second append: idempotent
        text2 = ledger.read_text(encoding="utf-8")
        self.assertEqual(text2.count("title: Session ledger"), 1)
        self.assertIn("| `s2` |", text2)

    def test_an_existing_ledger_with_frontmatter_is_left_alone(self):
        # The owner's live ledger already carries this frontmatter (added by hand): a session must not touch it,
        # only append its row.
        mod = self._load_session_mod()
        (self.root / "sessions").mkdir(exist_ok=True)
        ledger = self.root / "sessions" / "_ledger.md"
        old_row = "| 2026-09-25 09:00 | `s0` | - | 1 | 0.0 | 0 | 0 | 0 | 0 (0+0) | 0 | 0 | 0 | 0 | 0 |\n"
        original = mod.LEDGER_FRONTMATTER + mod.LEDGER_HEADER + old_row
        ledger.write_text(original, encoding="utf-8")
        mod._ledger_append({"session": "s1", "heartbeat": "2026-09-26T11:00:00Z"}, {"turns": 2})
        text = ledger.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(original), text[:200])  # the existing frontmatter+header+row untouched
        self.assertEqual(text.count("title: Session ledger"), 1)
        self.assertIn("| `s1` |", text)



class LivenessAndFailover(unittest.TestCase):
    """Liveness and failover: standby expiry and the sweep's retire step, `owns:` on a retired or superseded row, the resume
    re-confirm of `working_on`, a second process on one transcript, and the successor's live assignments."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".context"
        (self.root / "sessions").mkdir(parents=True)
        (self.root / "state" / "swarm").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _t(hours: float = 0, seconds: float = 0) -> str:
        from datetime import datetime, timedelta, timezone
        return (datetime.now(timezone.utc) + timedelta(hours=hours, seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _row(self, name: str, **f) -> Path:
        meta = {"session": name, "status": "active", "heartbeat": self._t(), **f}
        p = self.root / "sessions" / f"{name}.md"
        p.write_text("---\n" + "".join(f"{k}: {v}\n" for k, v in meta.items()) + "---\n\n## Open PRs\n\nnone\n", encoding="utf-8")
        return p

    def _ledger(self, session: str, tickets: dict, key: str = "E-1") -> None:
        (self.root / "state" / "swarm" / f"{key}.json").write_text(
            json.dumps({"schema": 1, "key": key, "repo": "o/r", "session": session, "tickets": tickets}), encoding="utf-8")

    def _reg(self, name: str, *args: str, env: dict | None = None):
        return run("session.py", "register", "--name", name, "--no-stats", *args, root=self.root, env=env)

    # -- standby expiry and the retire step
    def test_a_standby_registration_carries_an_expiry_standby_hours_ahead(self):
        r = self._reg("kit-w-1", "--role", "worker", "--state", "standby")
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = (self.root / "sessions" / "kit-w-1.md").read_text(encoding="utf-8")
        exp = [ln for ln in doc.splitlines() if ln.startswith("expires:")]
        self.assertEqual(len(exp), 1, doc)
        self.assertGreater(exp[0].split(": ", 1)[1], self._t(hours=23))
        self.assertLess(exp[0].split(": ", 1)[1], self._t(hours=25))
        self._reg("kit-w-1", "--state", "running")  # any other state has no expiry
        self.assertNotIn("expires: 2", (self.root / "sessions" / "kit-w-1.md").read_text(encoding="utf-8"))

    def test_retire_takes_a_standby_row_past_its_time_and_only_that(self):
        self._row("kit-w-late", state="standby", expires=self._t(hours=-1))
        self._row("kit-w-early", state="standby", expires=self._t(hours=3))
        self._row("kit-w-busy", state="running", expires=self._t(hours=-5))
        r = run("session.py", "retire", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("retired kit-w-late", r.stdout)
        self.assertNotIn("kit-w-early", r.stdout)
        self.assertNotIn("kit-w-busy", r.stdout)
        rd = lambda n: (self.root / "sessions" / f"{n}.md").read_text(encoding="utf-8")
        self.assertIn("state: retired", rd("kit-w-late"))
        self.assertIn("state: standby", rd("kit-w-early"))
        self.assertIn("state: running", rd("kit-w-busy"))

    def test_retire_dry_run_writes_nothing(self):
        p = self._row("kit-w-late", state="standby", expires=self._t(hours=-1))
        before = p.read_text(encoding="utf-8")
        r = run("session.py", "retire", "--dry-run", root=self.root)
        self.assertIn("would retire kit-w-late", r.stdout)
        self.assertEqual(p.read_text(encoding="utf-8"), before)

    def test_a_standby_row_without_an_expiry_gets_one_from_its_heartbeat(self):
        self._row("kit-w-old", state="standby", heartbeat=self._t(hours=-30))
        r = run("session.py", "retire", root=self.root)
        self.assertIn("retired kit-w-old", r.stdout)  # 30 h idle is past the 24 h default
        self._row("kit-w-new", state="standby", heartbeat=self._t(hours=-2))
        r = run("session.py", "retire", root=self.root)
        self.assertNotIn("kit-w-new", r.stdout)
        self.assertRegex((self.root / "sessions" / "kit-w-new.md").read_text(encoding="utf-8"), r"expires: \d{4}-")

    def test_a_retired_row_prints_what_it_owns(self):
        self._ledger("kit-orch", {
            "686": {"status": "assigned", "repo": "o/r", "pr": None, "pr_state": None, "worker": {"name": "kit-w-late"}},
            "687": {"status": "pr", "repo": "o/r", "pr": 12, "pr_state": "open", "worker": {"name": "kit-w-late"}},
            "688": {"status": "merged", "repo": "o/r", "pr": 9, "pr_state": "merged", "worker": {"name": "kit-w-late"}},
            "689": {"status": "assigned", "repo": "o/r", "pr": None, "pr_state": None, "worker": {"name": "someone-else"}}})
        self._row("kit-w-late", state="standby", expires=self._t(hours=-1))
        out = run("session.py", "retire", root=self.root).stdout
        self.assertIn("owns: ticket 686, ticket 687, PR o/r#12", out)
        self.assertNotIn("688", out)
        self.assertNotIn("689", out)

    def test_a_retired_row_that_owns_nothing_says_none(self):
        self._row("kit-w-late", state="standby", expires=self._t(hours=-1))
        self.assertIn("owns: none", run("session.py", "retire", root=self.root).stdout)

    # -- resume re-confirms working_on
    def test_a_resume_without_a_focus_marks_an_unconfirmed_working_on(self):
        self._reg("kit-r-1", "--working", "driving 686")
        p = self.root / "sessions" / "kit-r-1.md"
        doc = p.read_text(encoding="utf-8")
        self.assertRegex(doc, r"confirmed: \d{4}-")
        p.write_text(doc.replace([ln for ln in doc.splitlines() if ln.startswith("confirmed:")][0], f"confirmed: {self._t(hours=-20)}"),
                     encoding="utf-8")
        r = self._reg("kit-r-1")
        self.assertIn("unconfirmed: driving 686", p.read_text(encoding="utf-8"))
        self.assertIn("not confirmed", r.stderr)
        self.assertIn("WORKING=", r.stderr)
        self._reg("kit-r-1")  # a second silent resume does not stack the mark
        self.assertNotIn("unconfirmed: unconfirmed", p.read_text(encoding="utf-8"))
        self._reg("kit-r-1", "--working", "driving 686 to merge")  # naming the focus clears it
        self.assertNotIn("unconfirmed", p.read_text(encoding="utf-8"))

    def test_a_resume_within_the_stale_window_keeps_a_confirmed_working_on(self):
        self._reg("kit-r-2", "--working", "driving 686")
        r = self._reg("kit-r-2")
        doc = (self.root / "sessions" / "kit-r-2.md").read_text(encoding="utf-8")
        self.assertNotIn("unconfirmed", doc)
        self.assertNotIn("not confirmed", r.stderr)

    def test_a_touch_that_names_the_focus_confirms_it(self):
        self._row("kit-r-3", working_on="old", confirmed=self._t(hours=-30))
        run("session.py", "touch", "--name", "kit-r-3", "--no-stats", "--working", "new focus", root=self.root)
        doc = (self.root / "sessions" / "kit-r-3.md").read_text(encoding="utf-8")
        self.assertNotIn(self._t(hours=-30)[:13], doc)
        self.assertIn("working_on: new focus", doc)

    # -- a second process on one transcript
    def test_the_same_session_id_under_a_new_ref_inside_five_minutes_warns_with_both_refs(self):
        env = {"CLAUDE_CODE_SESSION_ID": "sid-dup"}
        self.assertEqual(self._reg("kit-d-1", "--ref", "ref-first", env=env).returncode, 0)
        r = self._reg("kit-d-1", "--ref", "ref-second", env=env)
        self.assertIn("DUPLICATE REGISTER", r.stderr)
        self.assertIn("ref-first", r.stderr)
        self.assertIn("ref-second", r.stderr)
        self.assertIn("stands down", r.stderr)
        self.assertEqual(r.returncode, 3)
        row = (self.root / "sessions" / "kit-d-1.md").read_text(encoding="utf-8")
        self.assertIn("ref: ref-first", row)   # no register: the first process keeps the row
        self.assertNotIn("ref-second", row)
        self.assertIn("`ListAgents`", r.stderr)    # the refusal says how to find out the old ref is gone
        self.assertIn("REF_GONE=1", r.stderr)
        r = self._reg("kit-d-1", "--ref", "ref-second", "--ref-gone", env=env)  # the old ref probed gone: a real resume
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("DUPLICATE", r.stderr)
        self.assertIn("ref: ref-second", (self.root / "sessions" / "kit-d-1.md").read_text(encoding="utf-8"))

    def test_the_same_ref_or_an_old_heartbeat_or_another_session_id_does_not_warn(self):
        env = {"CLAUDE_CODE_SESSION_ID": "sid-dup"}
        self._reg("kit-d-2", "--ref", "ref-first", env=env)
        self.assertNotIn("DUPLICATE", self._reg("kit-d-2", "--ref", "ref-first", env=env).stderr)
        self.assertNotIn("DUPLICATE", self._reg("kit-d-2", "--ref", "ref-other", env={"CLAUDE_CODE_SESSION_ID": "sid-else"}).stderr)
        p = self.root / "sessions" / "kit-d-2.md"
        doc = p.read_text(encoding="utf-8")
        hb = [ln for ln in doc.splitlines() if ln.startswith("heartbeat:")][0]
        p.write_text(doc.replace(hb, f"heartbeat: {self._t(seconds=-600)}").replace("sid-else", "sid-dup"), encoding="utf-8")
        self.assertNotIn("DUPLICATE", self._reg("kit-d-2", "--ref", "ref-third", env=env).stderr)

    # -- the successor orchestrator
    def test_a_successor_reads_prs_tsv_in_place_of_the_prose_list(self):
        self._row("kit-o-1", status="ended")
        (self.root / "sessions" / "kit-o-1").mkdir()
        (self.root / "sessions" / "kit-o-1" / "prs.tsv").write_text("repo\tpr\thead7\tstate\tticket\no/r\t12\tabc1234\tpr\t686\n", encoding="utf-8")
        out = self._reg("kit-o-2", "--successor-of", "kit-o-1").stdout
        self.assertIn("o/r\t12\tabc1234\tpr\t686", out)
        self.assertNotIn("none", out.split("live assignments")[0])  # the row's prose `none` is not what it read

    def test_a_successor_prints_the_live_assignments_and_one_rebrief_per_live_worker(self):
        self._row("kit-o-1", status="ended")
        self._row("kit-w-live", heartbeat=self._t(seconds=-30))
        self._row("kit-w-dead", heartbeat=self._t(hours=-3))
        self._row("kit-w-idle", state="standby", expires=self._t(hours=5))
        self._ledger("kit-o-1", {t: {"status": s, "repo": "o/r", "pr": None, "pr_state": None, "worker": {"name": w, "ref": "r-" + w}}
                                 for t, s, w in (("1", "assigned", "kit-w-live"), ("2", "claimed", "kit-w-dead"),
                                                 ("3", "assigned", "kit-w-idle"), ("4", "merged", "kit-w-live"),
                                                 ("5", "pr", "kit-w-nobody"))})
        out = self._reg("kit-o-2", "--successor-of", "kit-o-1").stdout
        self.assertIn("live assignments of predecessor kit-o-1:", out)
        self.assertEqual(out.count("ASSIGN 1 rebrief=1 to kit-w-live once"), 1)
        self.assertIn("ref=r-kit-w-dead", out)             # an old heartbeat is not a verdict: the ref is probed
        self.assertNotIn("no rebrief", out)
        self.assertNotIn("reassign 2", out)
        self.assertNotIn("kit-w-idle", out)                # standby is not a live run
        self.assertNotIn("ASSIGN 4 ", out)                 # merged is not an assignment
        self.assertIn("ASSIGN 5 rebrief=1 to kit-w-nobody once", out)  # no row: ListAgents decides
        self.assertIn("`ListAgents`", out)

    def test_a_ten_minute_old_heartbeat_is_probed_by_ref_never_called_ended(self):
        self._row("kit-o-1", status="ended")
        self._row("kit-w-slow", heartbeat=self._t(seconds=-600))
        self._ledger("kit-o-1", {"7": {"status": "assigned", "repo": "o/r", "pr": None, "pr_state": None,
                                       "worker": {"kind": "peer", "name": "kit-w-slow", "ref": "r-slow"}}})
        out = self._reg("kit-o-2", "--successor-of", "kit-o-1").stdout
        self.assertIn("ref=r-slow kind=peer (registry heartbeat 6", out)
        self.assertIn("probe ref r-slow with `ListAgents`: live -> ASSIGN 7 rebrief=1", out)
        self.assertIn("gone -> `swarm.py resume`", out)
        self.assertIn("older than 90 min", out)
        self.assertNotIn("ended with no return", out)

    def test_a_subagent_worker_of_a_dead_predecessor_goes_to_resume_without_a_probe(self):
        self._row("kit-o-1", status="ended")
        self._row("kit-w-sub", heartbeat=self._t(seconds=-30))
        self._ledger("kit-o-1", {"7": {"status": "assigned", "repo": "o/r", "pr": None, "pr_state": None,
                                       "worker": {"kind": "subagent", "name": "kit-w-sub", "ref": "r-sub"}}})
        out = self._reg("kit-o-2", "--successor-of", "kit-o-1").stdout
        self.assertIn("no probe", out)
        self.assertIn("`swarm.py resume` classifies 7", out)
        self.assertNotIn("ASSIGN 7", out)

    def test_an_archived_predecessor_reads_the_prs_table_of_its_newest_suffixed_lane(self):
        arch = self.root / "sessions" / "archive"
        for stem, hb, pr in (("kit-z", "2026-10-01T00:00:00Z", "1"), ("kit-z-20261104", "2026-11-04T00:00:00Z", "99")):
            (arch / stem).mkdir(parents=True)
            (arch / stem / "prs.tsv").write_text(f"repo\tpr\thead7\tstate\tticket\no/r\t{pr}\tabc1234\topen\t3\n", encoding="utf-8")
            (arch / f"{stem}.md").write_text(f"---\nsession: kit-z\nstatus: ended\nheartbeat: {hb}\n---\n", encoding="utf-8")
        out = self._reg("kit-o-2", "--successor-of", "kit-z").stdout
        self.assertIn("o/r\t99\tabc1234", out)
        self.assertNotIn("o/r\t1\t", out)

    def test_a_row_written_before_confirmed_existed_is_confirmed_not_marked(self):
        p = self._row("kit-r-9", working_on="legacy")
        r = self._reg("kit-r-9")
        doc = p.read_text(encoding="utf-8")
        self.assertNotIn("unconfirmed", doc)
        self.assertNotIn("not confirmed", r.stderr)
        self.assertRegex(doc, r"confirmed: \d{4}-")

    def test_a_reregister_without_state_keeps_standby_and_its_expiry(self):
        self._reg("kit-w-3", "--state", "standby")
        p = self.root / "sessions" / "kit-w-3.md"
        exp = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.startswith("expires:")][0]
        run("session.py", "touch", "--name", "kit-w-3", "--no-stats", root=self.root)
        self._reg("kit-w-3", "--working", "something new")
        doc = p.read_text(encoding="utf-8")
        self.assertIn("state: standby", doc)
        self.assertIn(exp, doc)

    def test_ref_gone_supersedes_a_predecessor_whose_heartbeat_is_still_young(self):
        self._row("kit-o-1", heartbeat=self._t(hours=-1))
        self.assertIn("left as is: still active", self._reg("kit-o-2", "--successor-of", "kit-o-1").stderr)
        r = self._reg("kit-o-3", "--successor-of", "kit-o-1", "--ref-gone")
        self.assertIn("ended predecessor kit-o-1 (its ref is not live", r.stdout)
        self.assertIn("owns:", r.stdout)

    def test_a_restored_row_brings_its_prs_table_back(self):
        (self.root / "sessions" / "archive" / "kit-p-arch").mkdir(parents=True)
        (self.root / "sessions" / "archive" / "kit-p-arch" / "prs.tsv").write_text("repo\tpr\thead7\tstate\tticket\n", encoding="utf-8")
        (self.root / "sessions" / "archive" / "kit-p-arch.md").write_text("---\nsession: kit-p-arch\nstatus: ended\n---\n", encoding="utf-8")
        run("session.py", "touch", "--name", "kit-p-arch", "--no-stats", root=self.root)
        self.assertTrue((self.root / "sessions" / "kit-p-arch" / "prs.tsv").is_file())
        self.assertFalse((self.root / "sessions" / "archive" / "kit-p-arch").exists())

    # -- rename carries prs.tsv
    def test_rename_carries_the_prs_table(self):
        self._row("kit-p-old")
        (self.root / "sessions" / "kit-p-old").mkdir()
        (self.root / "sessions" / "kit-p-old" / "prs.tsv").write_text("repo\tpr\thead7\tstate\tticket\n", encoding="utf-8")
        mod = _load_session_module(self.root)
        with unittest.mock.patch.object(mod, "_restart_heartbeat", return_value=True):
            mod.cmd_rename(argparse.Namespace(old="kit-p-old", new="kit-p-new"))
        self.assertTrue((self.root / "sessions" / "kit-p-new" / "prs.tsv").is_file())
        self.assertFalse((self.root / "sessions" / "kit-p-old").exists())

if __name__ == "__main__":
    unittest.main()


class RegistrySafety(unittest.TestCase):
    """#132: a name never leaves sessions/, free text reaches the doc verbatim, concurrent writers never tear it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".context"
        (self.root / "sessions").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_name_cannot_escape_sessions(self):
        (self.root / "INDEX.md").write_text("store index\n", encoding="utf-8")
        for bad in ("../INDEX", "a/b", "..", ".hidden", "", "x" * 65, "a b"):
            r = run("session.py", "register", "--name", bad, "--no-stats", root=self.root)
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertNotIn("Traceback", r.stderr)
        self.assertEqual((self.root / "INDEX.md").read_text(encoding="utf-8"), "store index\n")
        self.assertEqual(sorted(p.name for p in (self.root / "sessions").glob("*.md")), [])

    def test_a_hash_reference_is_quoted_not_truncated_by_a_real_yaml_reader(self):
        """`--working "fix PR #261 review"` contains ' #' — read bare, a real YAML parser treats everything
        from the '#' on as a comment and silently drops it. quoted_value (session.py) must quote it."""
        r = run("session.py", "register", "--name", "t-hash", "--no-stats", "--working", "fix PR #261 review", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = (self.root / "sessions" / "t-hash.md").read_text(encoding="utf-8")
        self.assertIn('working_on: "fix PR #261 review"\n', doc)
        # and a value that IS just a leading '#' comment marker
        r = run("session.py", "touch", "--name", "t-hash", "--no-stats", "--working", "#261 only", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = (self.root / "sessions" / "t-hash.md").read_text(encoding="utf-8")
        self.assertIn('working_on: "#261 only"\n', doc)

    def test_make_passes_free_text_verbatim(self):
        text = """it's "quoted" $(touch PWNED-a) `touch PWNED-b` $$HOME; $(shell touch PWNED-c) \\ end"""
        mk = ["make", "-s", "-C", str(BIN.parent), f"CONTEXT={self.root}", "NOSTATS=1 $(shell touch PWNED-n)", "NAME=t-mk",
              f"WORKING={text}", f"RESP={text}", "SESSION_ID=$(shell touch PWNED-s)"]
        env = {k: v for k, v in os.environ.items() if k not in ("WORKSPACE_TZ", "CLAUDE_CODE_SESSION_ID")}
        r = subprocess.run([*mk[:4], "session-register", *mk[4:]], cwd=self.tmp.name, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        doc = (self.root / "sessions" / "t-mk.md").read_text(encoding="utf-8")
        self.assertIn(f"working_on: {text}\n", doc)
        self.assertIn(f"responsibilities: {text}\n", doc)
        self.assertEqual([p.name for p in Path(self.tmp.name).rglob("PWNED*")] + [p.name for p in BIN.parent.rglob("PWNED*")], [])

    def test_a_newline_cannot_forge_a_field(self):
        r = run("session.py", "register", "--name", "t-nl", "--no-stats", "--working", "a\nstatus: ended", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = (self.root / "sessions" / "t-nl.md").read_text(encoding="utf-8")
        # the newline collapses to a space (one_line), and the result contains ': ' — quoted on write so the
        # block stays valid YAML, and so `status:` here reads as text inside the quotes, never a real field
        self.assertIn('working_on: "a status: ended"\n', doc)
        self.assertIn("status: active\n", doc)

    def test_a_body_rule_is_not_front_matter(self):
        r = run("session.py", "register", "--name", "t-rule", "--no-stats", "--epic", "E-9",
                "--note", "above\n\n---\n\nbelow: not a field", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        spec = importlib.util.spec_from_file_location("gen_sessions_rule", BIN / "gen_sessions.py")
        sys.path.insert(0, str(BIN))
        gs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gs)  # type: ignore[union-attr]
        meta = gs.parse(str(self.root / "sessions" / "t-rule.md"))
        self.assertEqual((meta["epic"], meta.get("below")), ("E-9", None))

    def test_concurrent_touches_leave_a_whole_doc(self):
        r = run("session.py", "register", "--name", "t-cc", "--no-stats", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        e = {k: v for k, v in os.environ.items() if k not in ("WORKSPACE_TZ", "CLAUDE_CODE_SESSION_ID")}
        e["CONTEXT_ROOT"] = str(self.root)
        procs = [subprocess.Popen([sys.executable, str(BIN / "session.py"), "touch", "--name", "t-cc", "--no-stats",
                                   "--working", f"w{i}"], env=e, cwd=BIN, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                 for i in range(8)]
        for p in procs:
            _, err = p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0, err)
        doc = (self.root / "sessions" / "t-cc.md").read_text(encoding="utf-8")
        self.assertEqual(doc.count("\nsession: t-cc\n"), 1)
        self.assertRegex(doc, r"\nworking_on: w\d\n")
        self.assertEqual([p.name for p in (self.root / "sessions").glob(".*.tmp")], [])


class NoSilentLoss(unittest.TestCase):
    """The registry never loses or overwrites state silently."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".context"
        (self.root / "sessions").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_note_fills_notes_and_keeps_the_body(self):
        run("session.py", "register", "--name", "t-n", "--no-stats", root=self.root)
        doc = self.root / "sessions" / "t-n.md"
        doc.write_text(doc.read_text(encoding="utf-8") + "\n## Open PRs\n- o/r#1 abc — waits\n", encoding="utf-8")
        r = run("session.py", "register", "--name", "t-n", "--no-stats", "--note", "first note", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        run("session.py", "register", "--name", "t-n", "--no-stats", "--note", "second note", root=self.root)
        text = doc.read_text(encoding="utf-8")
        self.assertIn("## Open PRs\n- o/r#1 abc — waits", text)
        self.assertIn("## Notes\n\nsecond note", text)
        self.assertNotIn("first note", text)

    def test_empty_working_keeps_the_focus(self):
        run("session.py", "register", "--name", "t-w", "--no-stats", "--working", "on #1", root=self.root)
        run("session.py", "touch", "--name", "t-w", "--no-stats", "--working", "", root=self.root)
        # "on #1" contains ' #' — YAML reads that as a comment unquoted, so it is written quoted; the point of
        # this test (an empty --working leaves the stored focus alone) is unaffected
        self.assertIn('working_on: "on #1"\n', (self.root / "sessions" / "t-w.md").read_text(encoding="utf-8"))

    def test_working_if_empty_never_overwrites_an_existing_focus(self):
        # heartbeat.sh's own first touch hands its short positional focus argument through this flag —
        # it must never clobber a detailed working_on someone already registered.
        run("session.py", "register", "--name", "t-wie", "--no-stats", "--working", "on something detailed",
            root=self.root)
        r = run("session.py", "touch", "--name", "t-wie", "--no-stats", "--working-if-empty", "short focus",
                root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (self.root / "sessions" / "t-wie.md").read_text(encoding="utf-8")
        self.assertIn("working_on: on something detailed\n", text)
        self.assertNotIn("short focus", text)

    def test_working_if_empty_fills_a_blank_focus(self):
        run("session.py", "register", "--name", "t-wie2", "--no-stats", root=self.root)
        run("session.py", "touch", "--name", "t-wie2", "--no-stats", "--working-if-empty", "short focus",
            root=self.root)
        text = (self.root / "sessions" / "t-wie2.md").read_text(encoding="utf-8")
        self.assertIn("working_on: short focus\n", text)

    def test_a_fenced_heading_is_not_a_section(self):
        spec = importlib.util.spec_from_file_location("session_fence", BIN / "session.py")
        sys.path.insert(0, str(BIN))
        with unittest.mock.patch.dict(os.environ, {"CONTEXT_ROOT": str(self.root)}):
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
        body = "## Next session\n\nold prompt\n```\n## Session stats\nquoted\n```\ntail of prompt\n\n## Open PRs\n- x\n"
        out = mod._replace_section(body, "## Session stats", "NEW")
        self.assertIn("```\n## Session stats\nquoted\n```", out)   # the fenced copy is untouched
        self.assertTrue(out.rstrip().endswith("## Session stats\n\nNEW"), out)
        out = mod._replace_section(body, "## Next session", "new prompt")
        self.assertNotIn("tail of prompt", out)                    # the fence belongs to the section being replaced
        self.assertIn("## Open PRs\n- x", out)

    def test_an_unbalanced_fence_does_not_duplicate_a_section(self):
        spec = importlib.util.spec_from_file_location("session_fence2", BIN / "session.py")
        sys.path.insert(0, str(BIN))
        with unittest.mock.patch.dict(os.environ, {"CONTEXT_ROOT": str(self.root)}):
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
        body = "## Next session\n\nprompt with a stray ```\n\n## Session stats\n\nold\n"
        out = mod._replace_section(body, "## Session stats", "new")
        self.assertEqual(out.count("## Session stats"), 1, out)
        self.assertIn("## Session stats\n\nnew", out)

    def test_empty_content_withdraws_a_stored_section(self):
        # A closing session with nothing to hand over must be able to withdraw a stale next-session
        # prompt, not just leave it un-updated — `_replace_section(..., content="")` drops the section
        # entirely rather than writing an empty one a reader would still trip over.
        spec = importlib.util.spec_from_file_location("session_withdraw", BIN / "session.py")
        sys.path.insert(0, str(BIN))
        with unittest.mock.patch.dict(os.environ, {"CONTEXT_ROOT": str(self.root)}):
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
        body = "## Next session\n\nold prompt, now stale\n\n## Open PRs\n- o/r#1 abc — waits\n"
        out = mod._replace_section(body, "## Next session", "")
        self.assertNotIn("## Next session", out)
        self.assertNotIn("old prompt, now stale", out)
        self.assertIn("## Open PRs\n- o/r#1 abc — waits", out)
        # withdrawing a section that was never there is a no-op, not an error
        untouched = "## Open PRs\n- o/r#1 abc — waits\n"
        self.assertEqual(mod._replace_section(untouched, "## Next session", ""), untouched)

    def test_next_none_withdraws_a_stored_prompt_end_to_end(self):
        # `--next none` (via `make session-end NEXT=none`) withdraws a stored next-session prompt
        # instead of being read as a literal filename `none`.
        run("session.py", "register", "--name", "t-next-none", "--no-stats", root=self.root)
        next_file = self.root / "next.txt"
        next_file.write_text("Register as t-next-none-2. Read the context doc first.\n", encoding="utf-8")
        r = run("session.py", "touch", "--name", "t-next-none", "--no-stats", "--next", str(next_file), root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc_path = self.root / "sessions" / "t-next-none.md"
        self.assertIn("## Next session\n\nRegister as t-next-none-2.", doc_path.read_text(encoding="utf-8"))
        r = run("session.py", "end", "--name", "t-next-none", "--no-stats", "--next", "none", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        doc = doc_path.read_text(encoding="utf-8")
        self.assertNotIn("## Next session", doc)
        self.assertNotIn("Register as t-next-none-2.", doc)
        self.assertIn("status: ended", doc)

    def test_end_adds_a_missing_open_prs_heading(self):
        # session-register step 4 (a successor's re-arm step) reads `## Open PRs` to know which watches
        # to re-arm; a session that ends without ever writing the section must still leave it behind, so
        # a missing heading is never mistaken for "nothing to re-arm".
        run("session.py", "register", "--name", "t-end-noprs", "--no-stats", root=self.root)
        doc_path = self.root / "sessions" / "t-end-noprs.md"
        self.assertNotIn("## Open PRs", doc_path.read_text(encoding="utf-8"))
        r = run("session.py", "end", "--name", "t-end-noprs", "--no-stats", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("## Open PRs\n\nnone", doc_path.read_text(encoding="utf-8"))

    def test_end_stamps_ended_at_and_a_touch_or_re_register_never_moves_it(self):
        # zombie-sweep's --min-ended-minutes reads `ended_at:`: a heartbeat touch on an ended row moves
        # `heartbeat`, so only this field says how long ago the session really ended (#726)
        import re
        run("session.py", "register", "--name", "t-end-at", "--no-stats", root=self.root)
        doc_path = self.root / "sessions" / "t-end-at.md"
        self.assertNotIn("ended_at", doc_path.read_text(encoding="utf-8"))
        r = run("session.py", "end", "--name", "t-end-at", "--no-stats", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        stamp = re.search(r"^ended_at: (\S+)$", doc_path.read_text(encoding="utf-8"), re.M)
        self.assertIsNotNone(stamp, doc_path.read_text(encoding="utf-8"))
        self.assertRegex(stamp.group(1).strip("'\""), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        doc_path.write_text(doc_path.read_text(encoding="utf-8").replace(stamp.group(1), "2026-01-01T00:00:00Z"),
                            encoding="utf-8")
        run("session.py", "touch", "--name", "t-end-at", "--no-stats", root=self.root)
        self.assertIn("ended_at: 2026-01-01T00:00:00Z", doc_path.read_text(encoding="utf-8").replace("'", "").replace('"', ""))
        run("session.py", "register", "--name", "t-end-at", "--no-stats", root=self.root)
        self.assertNotIn("ended_at", doc_path.read_text(encoding="utf-8"), "a lane back to life is not ended")

    def test_end_keeps_an_existing_open_prs_list(self):
        run("session.py", "register", "--name", "t-end-hasprs", "--no-stats", root=self.root)
        doc_path = self.root / "sessions" / "t-end-hasprs.md"
        doc_path.write_text(doc_path.read_text(encoding="utf-8") + "\n## Open PRs\n- o/r#1 abc — waits\n", encoding="utf-8")
        r = run("session.py", "end", "--name", "t-end-hasprs", "--no-stats", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = doc_path.read_text(encoding="utf-8")
        self.assertIn("## Open PRs\n- o/r#1 abc — waits", doc)
        self.assertEqual(doc.count("## Open PRs"), 1)

    def test_touch_adds_a_missing_open_prs_heading(self):
        run("session.py", "register", "--name", "t-touch-noprs", "--no-stats", root=self.root)
        doc_path = self.root / "sessions" / "t-touch-noprs.md"
        self.assertNotIn("## Open PRs", doc_path.read_text(encoding="utf-8"))
        r = run("session.py", "touch", "--name", "t-touch-noprs", "--no-stats", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("## Open PRs\n\nnone", doc_path.read_text(encoding="utf-8"))

    def _headings(self, doc: str, heading: str) -> int:
        return sum(1 for ln in doc.splitlines() if ln.strip() == heading)

    def test_a_second_open_prs_heading_is_merged_over_the_stub_through_a_full_cycle(self):
        # A session that writes its own `## Open PRs` list after the scaffolded `none` stub leaves two headings
        # (the store's validator flags a duplicate); every touch/end merges them, the filled-in list winning.
        name = "t-dup-prs"
        doc_path = self.root / "sessions" / f"{name}.md"
        run("session.py", "register", "--name", name, "--no-stats", root=self.root)
        r = run("session.py", "touch", "--name", name, "--no-stats", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self._headings(doc_path.read_text(encoding="utf-8"), "## Open PRs"), 1)  # the stub
        doc_path.write_text(doc_path.read_text(encoding="utf-8") + "\n## Open PRs\n- o/r#1 abc — waits\n", encoding="utf-8")
        self.assertEqual(self._headings(doc_path.read_text(encoding="utf-8"), "## Open PRs"), 2)
        for cmd in ("touch", "end"):
            r = run("session.py", cmd, "--name", name, "--no-stats", root=self.root)
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = doc_path.read_text(encoding="utf-8")
            self.assertEqual(self._headings(doc, "## Open PRs"), 1, doc)
            self.assertIn("- o/r#1 abc — waits", doc)
            self.assertNotIn("\nnone\n", doc)  # the stub lost
        self.assertEqual(self._headings(doc, "## Open PRs"), 1)

    def test_register_heals_a_duplicated_section_and_keeps_distinct_content(self):
        name = "t-dup-heal"
        doc_path = self.root / "sessions" / f"{name}.md"
        run("session.py", "register", "--name", name, "--no-stats", root=self.root)
        doc_path.write_text(doc_path.read_text(encoding="utf-8")
                            + "\n## Owns\n- a\n\n## Open decisions\nnone\n\n## Owns\n- b\n\n## Open decisions\nnone\n",
                            encoding="utf-8")
        r = run("session.py", "register", "--name", name, "--no-stats", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = doc_path.read_text(encoding="utf-8")
        self.assertEqual(self._headings(doc, "## Owns"), 1)
        self.assertIn("- a\n\n- b", doc)  # two real lists are joined, nothing dropped
        self.assertEqual(doc.count("## Open decisions\n\nnone"), 1)

    def test_a_fenced_duplicate_heading_is_left_alone_by_the_merge(self):
        sess = _load_session_module(self.root)
        body = "# S\n\n## Next session\n\n```\n## Open PRs\nquoted\n```\n\n## Open PRs\n- x\n"
        self.assertEqual(sess._merge_duplicate_sections(body), body)

    def test_latest_state_open_prs_none_beats_an_earlier_stale_list(self):
        sess = _load_session_module(self.root)
        body = "# S\n\n## Open PRs\n- o/r#1 abc — waits\n\n## Owns\n- a\n\n## Open PRs\nnone\n"
        out = sess._merge_duplicate_sections(body)
        self.assertEqual(self._headings(out, "## Open PRs"), 1)
        self.assertIn("## Open PRs\n\nnone", out)
        self.assertNotIn("o/r#1", out)

    def test_latest_state_next_session_last_prompt_wins_verbatim(self):
        sess = _load_session_module(self.root)
        body = "# S\n\n## Next session\n\nold prompt\n\n## Next session\n\nnew prompt\nsecond line\n"
        out = sess._merge_duplicate_sections(body)
        self.assertEqual(self._headings(out, "## Next session"), 1)
        self.assertIn("new prompt\nsecond line", out)
        self.assertNotIn("old prompt", out)

    def test_latest_state_blank_last_duplicate_falls_back_to_the_previous(self):
        sess = _load_session_module(self.root)
        out = sess._merge_duplicate_sections("## Next session\n\nkeep me\n\n## Next session\n\n")
        self.assertEqual(self._headings(out, "## Next session"), 1)
        self.assertIn("keep me", out)

    def test_an_indented_open_prs_duplicate_is_merged(self):
        sess = _load_session_module(self.root)
        body = "# S\n\n## Open PRs\n- o/r#1 abc — waits\n\n ## Open PRs\nnone\n"
        out = sess._merge_duplicate_sections(body)
        self.assertEqual(self._headings(out, "## Open PRs"), 1)
        self.assertIn("## Open PRs\n\nnone", out)

    def test_a_non_latest_state_heading_still_unions(self):
        sess = _load_session_module(self.root)
        out = sess._merge_duplicate_sections("# S\n\n## Owns\n- a\n\n## Owns\n- b\n")
        self.assertEqual(self._headings(out, "## Owns"), 1)
        self.assertIn("- a\n\n- b", out)

    def test_a_non_string_tracker_regex_does_not_break_the_registry(self):
        import json as _json
        subprocess.run([sys.executable, str(BIN / "kb.py"), "init", "--blank"], env={**os.environ, "CONTEXT_ROOT": str(self.root)},
                       check=True, capture_output=True)
        cfg = next(self.root.rglob("config.json"))
        data = _json.loads(cfg.read_text(encoding="utf-8"))
        data.setdefault("tracker", {})["key_regex"] = True
        cfg.write_text(_json.dumps(data), encoding="utf-8")
        spec = importlib.util.spec_from_file_location("session_stats_rx", BIN / "session_stats.py")
        with unittest.mock.patch.dict(os.environ, {"CONTEXT_ROOT": str(self.root)}):
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
            with unittest.mock.patch("sys.stderr"):
                rx = mod.ticket_re()
        self.assertIsNone(rx.search("ABC" + "-12 anything"))  # assembled: the leak gate scans added lines

    def test_a_bad_tracker_regex_does_not_break_the_registry(self):
        subprocess.run([sys.executable, str(BIN / "kb.py"), "init", "--blank"], env={**os.environ, "CONTEXT_ROOT": str(self.root)},
                       check=True, capture_output=True)
        subprocess.run([sys.executable, str(BIN / "kb.py"), "config-set", "tracker.key_regex", "([A-Z]+-"],
                       env={**os.environ, "CONTEXT_ROOT": str(self.root)}, capture_output=True)
        r = run("session.py", "register", "--name", "t-rx", root=self.root, env={"CLAUDE_CODE_SESSION_ID": "none"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class NameConventionAndFooter(unittest.TestCase):
    """New registrations follow `<lane>-<topic>[-n]`; the session's name reaches the PR footer."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".context"
        (self.root / "sessions").mkdir(parents=True)
        self.scratch = Path(self.tmp.name) / "scratch"
        self.env = {"KIT_SCRATCH": str(self.scratch)}

    def tearDown(self):
        self.tmp.cleanup()

    def test_new_names_must_follow_the_convention(self):
        for bad in ("t1", "Kit-Hardening", "kit_hardening", "kit--x", "kit-" + "x" * 30):
            r = run("session.py", "register", "--name", bad, "--no-stats", root=self.root, env=self.env)
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertIn("naming convention", r.stderr)
        for good in ("kit-hardening", "kit-216-changelog", "kit-weekly-2"):
            r = run("session.py", "register", "--name", good, "--no-stats", root=self.root, env=self.env)
            self.assertEqual(r.returncode, 0, (good, r.stderr))

    def test_an_existing_name_outside_the_convention_keeps_working(self):
        (self.root / "sessions" / "legacy1.md").write_text("---\nsession: legacy1\nstatus: active\n---\n\nbody\n",
                                                              encoding="utf-8")
        r = run("session.py", "register", "--name", "legacy1", "--no-stats", root=self.root, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        # a grandfathered name keeps working but never reaches the public footer
        self.assertEqual(run("kit_profile.py", "session-name", root=self.root, env=self.env).returncode, 1)
        self.assertNotIn("legacy1", run("kit_profile.py", "footer", root=self.root, env=self.env).stdout)

    def test_the_footer_names_the_registered_session(self):
        # no attribution anywhere (owner decision, 2026-09-28): without a registered session, the footer is bare
        bin_dir, live = live_workspace(self.tmp.name)  # a register only records the name against the live store
        kw = {"root": live, "env": self.env, "bin_dir": bin_dir}
        r = run("kit_profile.py", "footer", **kw)
        self.assertEqual(r.stdout.strip(), "")
        self.assertEqual(run("kit_profile.py", "session-name", **kw).returncode, 1)
        run("session.py", "register", "--name", "kit-footer-test", "--no-stats", **kw)
        self.assertEqual(run("kit_profile.py", "session-name", **kw).stdout.strip(), "kit-footer-test")
        self.assertEqual(run("kit_profile.py", "footer", **kw).stdout.strip(), "session `kit-footer-test`")

    def test_a_register_against_a_fixture_store_leaves_the_live_footer_name_alone(self):
        # #551: a worker walking the README against a throw-away store overwrote the main session's name
        self.scratch.mkdir()
        recorded = self.scratch / "session-name"
        recorded.write_text("kit-live\n", encoding="utf-8")
        bin_dir, live = live_workspace(self.tmp.name)
        fixture = Path(self.tmp.name) / "walkthrough" / ".context"  # CONTEXT_ROOT names another directory
        r = run("session.py", "register", "--name", "demo-first", "--no-stats", root=fixture, env=self.env, bin_dir=bin_dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(recorded.read_text(encoding="utf-8"), "kit-live\n")
        self.assertIn("not recording the footer name", r.stderr)
        self.assertIn("not the live store", r.stderr)
        self.assertTrue((fixture / "sessions" / "demo-first.md").is_file())  # the register itself still ran
        # the stock engine copy (its live store is this workspace's, CONTEXT_ROOT is the suite's blank one) agrees
        r = run("session.py", "register", "--name", "demo-second", "--no-stats", root=fixture, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(recorded.read_text(encoding="utf-8"), "kit-live\n")

    def test_a_register_against_the_live_store_records_the_name(self):
        bin_dir, live = live_workspace(self.tmp.name)
        recorded = self.scratch / "session-name"
        for root_env in (str(live), ""):   # CONTEXT_ROOT naming the live store, and CONTEXT_ROOT unset
            if recorded.exists():
                recorded.unlink()
            e = {**os.environ, "KIT_SCRATCH": str(self.scratch), "CONTEXT_ROOT": root_env}
            e.pop("CLAUDE_CODE_SESSION_ID", None)
            r = subprocess.run([sys.executable, str(bin_dir / "session.py"), "register", "--name", "kit-live-store",
                                "--no-stats"], env=e, cwd=bin_dir, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, (root_env, r.stderr))
            self.assertEqual(recorded.read_text(encoding="utf-8"), "kit-live-store\n", root_env)
            self.assertNotIn("not recording", r.stderr)
            (live / "sessions" / "kit-live-store.md").unlink()


class NoPrivateValueInName(unittest.TestCase):
    """`check_no_private_value` (#357, second-sweep note): a NEW session name is refused when it embeds this
    environment's own repo/project name or tracker key shape — the name reaches the public PR footer. Values
    here are assembled at run time, per the leak gate this file's own scan runs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".context"
        (self.root / "sessions").mkdir(parents=True)
        self.scratch = Path(self.tmp.name) / "scratch"
        self.env = {"KIT_SCRATCH": str(self.scratch)}
        env_dir = self.root / "reference" / "env"
        env_dir.mkdir(parents=True)
        (env_dir / "config.json").write_text(json.dumps({
            "environment": "t",
            "tracker": {"kind": "github", "repos": ["acme" + "corp/widgets" + "-app"], "key_regex": r"\bKEY-\d+\b"},
            "domains": ["zebra" + "fin", "on-call"],
        }), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_name_embedding_the_private_repos_bare_name_is_refused(self):
        r = run("session.py", "register", "--name", "widgets-app-hardening", "--no-stats", root=self.root, env=self.env)
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn("own repo/project name", r.stderr)
        self.assertFalse((self.root / "sessions" / "widgets-app-hardening.md").exists())

    def test_a_name_embedding_a_private_domain_is_refused(self):
        r = run("session.py", "register", "--name", "zebrafin-followers", "--no-stats", root=self.root, env=self.env)
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn("own repo/project name", r.stderr)

    def test_a_name_embedding_the_tracker_key_shape_lower_cased_is_refused(self):
        r = run("session.py", "register", "--name", "key-123-topic", "--no-stats", root=self.root, env=self.env)
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn("tracker key shape", r.stderr)

    def test_an_unrelated_name_is_accepted(self):
        r = run("session.py", "register", "--name", "kit-hardening", "--no-stats", root=self.root, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_name_embedding_a_core_domain_is_accepted(self):
        # #357 review: `on-call` is one of the engine's own CORE_DOMAINS (an ordinary word every environment
        # can list under `domains`), not this environment's own private project — unlike `configured_values`
        # (which already excludes `kit_profile.CORE_DOMAINS`), the domain loop here used to catch it too
        r = run("session.py", "register", "--name", "on-call-rotation", "--no-stats", root=self.root, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_an_existing_name_already_on_file_is_grandfathered(self):
        # re-registering an existing entry never re-checks the name it was already given
        (self.root / "sessions" / "widgets-app-legacy.md").write_text(
            "---\nsession: widgets-app-legacy\nstatus: active\n---\n\nbody\n", encoding="utf-8")
        r = run("session.py", "register", "--name", "widgets-app-legacy", "--no-stats", root=self.root, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_rename_target_is_checked_too(self):
        run("session.py", "register", "--name", "kit-clean-lane", "--no-stats", root=self.root, env=self.env)
        r = run("session.py", "rename", "--from", "kit-clean-lane", "--to", "zebrafin-rename", root=self.root, env=self.env)
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn("own repo/project name", r.stderr)

    def test_no_store_does_not_block_registration(self):
        empty_root = Path(self.tmp.name) / "no-store" / ".context"
        (empty_root / "sessions").mkdir(parents=True)
        r = run("session.py", "register", "--name", "zebrafin-nostore", "--no-stats", root=empty_root, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)


def _load_session_module(root: Path):
    """A fresh `session` module bound to `root` as CONTEXT_ROOT — same pattern the fence tests above use.
    Rename tests import the module directly (never `run()`/subprocess) so `_restart_heartbeat` can be
    monkeypatched: a real `session.py rename` subprocess would invoke the real heartbeat.sh, which — run
    from inside an actual Claude session, as these tests are — finds the real owning `claude` process and
    spawns a genuine background heartbeat that outlives the test. Never do that from a test."""
    spec = importlib.util.spec_from_file_location(f"session_mod_{id(root)}", BIN / "session.py")
    with unittest.mock.patch.dict(os.environ, {"CONTEXT_ROOT": str(root)}):
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


class RenameSubcommand(unittest.TestCase):
    """session.py rename --from <old> --to <new>: moves sessions/<old>.md, rewrites the `session:`
    frontmatter and the `# Session: <name>` title, and (best-effort) restarts the heartbeat under the
    new name. `_restart_heartbeat` is always monkeypatched here — see `_load_session_module`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".context"
        (self.root / "sessions").mkdir(parents=True)
        self.mod = _load_session_module(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def _register(self, name: str, working: str = "") -> None:
        a = argparse.Namespace(name=name, session_id="", no_stats=True, ref="", status="", epic="",
                                repos="", working=working, resp="", note="", next="")
        self.mod.cmd_register(a)

    def test_rename_hands_the_callers_session_id_to_the_heartbeat_restart_not_the_rows(self):
        # Two sessions registered under one name share the row, and the id on it is the id of whichever
        # registered last. The session that renames must stop and restart its own loop, not that one's.
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sess-registered-last"}):
            self._register("t-old-id", working="on something")
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sess-caller"}), \
             unittest.mock.patch.object(self.mod, "_restart_heartbeat", return_value=True) as rh:
            self.mod.cmd_rename(argparse.Namespace(old="t-old-id", new="kit-real-id"))
        rh.assert_called_once_with("t-old-id", "kit-real-id", "on something", "sess-caller")

    def test_rename_moves_the_file_and_rewrites_frontmatter_and_title(self):
        self._register("t-old-lane", working="on something")
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": ""}), \
             unittest.mock.patch.object(self.mod, "_restart_heartbeat", return_value=True) as rh:
            self.mod.cmd_rename(argparse.Namespace(old="t-old-lane", new="kit-real-topic"))
        rh.assert_called_once_with("t-old-lane", "kit-real-topic", "on something", "")
        self.assertFalse((self.root / "sessions" / "t-old-lane.md").exists())
        doc = (self.root / "sessions" / "kit-real-topic.md").read_text(encoding="utf-8")
        self.assertIn("session: kit-real-topic", doc)
        self.assertIn("# Session: kit-real-topic", doc)
        self.assertNotIn("t-old-lane", doc)

    def test_rename_refuses_when_the_target_already_has_an_entry(self):
        self._register("t-old-lane")
        self._register("kit-taken-name")
        with unittest.mock.patch.object(self.mod, "_restart_heartbeat", return_value=True):
            with self.assertRaises(SystemExit):
                self.mod.cmd_rename(argparse.Namespace(old="t-old-lane", new="kit-taken-name"))
        self.assertTrue((self.root / "sessions" / "t-old-lane.md").exists())  # untouched
        self.assertIn("session: kit-taken-name", (self.root / "sessions" / "kit-taken-name.md").read_text())

    def test_rename_rejects_a_new_name_outside_the_convention(self):
        self._register("t-old-lane")
        with self.assertRaises(SystemExit):
            self.mod.cmd_rename(argparse.Namespace(old="t-old-lane", new="NotKebabCase"))
        self.assertTrue((self.root / "sessions" / "t-old-lane.md").exists())  # untouched, nothing renamed

    def test_rename_reports_but_does_not_fail_when_the_heartbeat_restart_fails(self):
        self._register("t-old-lane")
        with unittest.mock.patch.object(self.mod, "_restart_heartbeat", return_value=False):
            self.mod.cmd_rename(argparse.Namespace(old="t-old-lane", new="kit-real-topic"))  # no raise
        self.assertTrue((self.root / "sessions" / "kit-real-topic.md").exists())  # the move still happened


class HeartbeatRestartHelpers(unittest.TestCase):
    """`_kill_heartbeat` / `_restart_heartbeat` in isolation. `_restart_heartbeat`'s subprocess call is
    always mocked — see `_load_session_module` above for why a real invocation must never happen in a test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mod = _load_session_module(Path(self.tmp.name) / ".context")  # content root unused by these helpers

    def tearDown(self):
        self.tmp.cleanup()

    def test_kill_heartbeat_stops_a_live_process_and_removes_the_pidfile(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            pidfile = Path(self.tmp.name) / f"heartbeat-t-live.pid"
            pidfile.write_text(str(proc.pid), encoding="utf-8")
            with unittest.mock.patch.object(self.mod, "_baton_tmp", return_value=self.tmp.name):
                self.assertTrue(self.mod._kill_heartbeat("t-live"))
            proc.wait(timeout=5)
            self.assertFalse(pidfile.exists())
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_kill_heartbeat_cleans_up_a_stale_pidfile(self):
        pidfile = Path(self.tmp.name) / "heartbeat-t-stale.pid"
        pidfile.write_text("999999999", encoding="utf-8")  # practically guaranteed not to exist
        with unittest.mock.patch.object(self.mod, "_baton_tmp", return_value=self.tmp.name):
            self.assertFalse(self.mod._kill_heartbeat("t-stale"))
        self.assertFalse(pidfile.exists())

    def test_kill_heartbeat_finds_a_pidfile_keyed_by_the_session_id(self):
        # heartbeat.sh keys its pidfile by the harness session id when it has one; a rename knows the
        # session by name and by the id on its row, and must stop that loop too.
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            pidfile = Path(self.tmp.name) / "heartbeat-sess-1234.pid"
            pidfile.write_text(str(proc.pid), encoding="utf-8")
            with unittest.mock.patch.object(self.mod, "_baton_tmp", return_value=self.tmp.name):
                self.assertFalse(self.mod._kill_heartbeat("t-by-id"), "the name alone has no pidfile")
                self.assertTrue(self.mod._kill_heartbeat("t-by-id", "sess-1234"))
            proc.wait(timeout=5)
            self.assertFalse(pidfile.exists())
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def _loop_under_the_name(self, name: str, started_by: str) -> tuple:
        """A live process with a pidfile under `name` and a log whose start line names `started_by`."""
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        pidfile = Path(self.tmp.name) / f"heartbeat-{name}.pid"
        pidfile.write_text(str(proc.pid), encoding="utf-8")
        pidfile.with_suffix(".log").write_text(
            f"2026-01-01 start name={name} owner=1 interval=21600 session={started_by}\n", encoding="utf-8")
        return proc, pidfile

    def test_kill_heartbeat_leaves_a_loop_under_the_name_that_another_session_started(self):
        proc, pidfile = self._loop_under_the_name("t-shared", "sess-other")
        with unittest.mock.patch.object(self.mod, "_baton_tmp", return_value=self.tmp.name):
            self.assertFalse(self.mod._kill_heartbeat("t-shared", "sess-mine"))
        self.assertIsNone(proc.poll(), "another session's loop must keep running")
        self.assertTrue(pidfile.exists())

    def test_kill_heartbeat_stops_a_loop_under_the_name_that_the_callers_session_started(self):
        proc, pidfile = self._loop_under_the_name("t-legacy", "sess-mine")
        with unittest.mock.patch.object(self.mod, "_baton_tmp", return_value=self.tmp.name):
            self.assertTrue(self.mod._kill_heartbeat("t-legacy", "sess-mine"))
        proc.wait(timeout=5)
        self.assertFalse(pidfile.exists())

    def test_restart_heartbeat_does_not_report_a_start_that_was_a_no_op(self):
        done = subprocess.CompletedProcess([], 0, "heartbeat for kit-x already running (pid 4242)", "")
        with unittest.mock.patch.object(self.mod, "_kill_heartbeat", return_value=True), \
             unittest.mock.patch.object(self.mod.subprocess, "run", return_value=done):
            self.assertFalse(self.mod._restart_heartbeat("old", "kit-x", "focus"))

    def test_kill_heartbeat_with_no_pidfile_is_a_noop(self):
        with unittest.mock.patch.object(self.mod, "_baton_tmp", return_value=self.tmp.name):
            self.assertFalse(self.mod._kill_heartbeat("t-never-started"))

    def test_restart_heartbeat_reports_success(self):
        with unittest.mock.patch.object(self.mod, "_kill_heartbeat", return_value=True), \
             unittest.mock.patch.object(self.mod.subprocess, "run",
                                         return_value=subprocess.CompletedProcess([], 0, "heartbeat for kit-x started", "")):
            self.assertTrue(self.mod._restart_heartbeat("old", "kit-x", "focus"))

    def test_restart_heartbeat_reports_failure_without_raising(self):
        with unittest.mock.patch.object(self.mod, "_kill_heartbeat", return_value=True), \
             unittest.mock.patch.object(self.mod.subprocess, "run",
                                         return_value=subprocess.CompletedProcess([], 1, "", "could not find the owning claude process")):
            self.assertFalse(self.mod._restart_heartbeat("old", "kit-x", "focus"))

    def test_restart_heartbeat_starts_nothing_when_none_was_running(self):
        """No heartbeat for the OLD name means the rename isn't of a live session of the caller's own — for
        an ended session, or someone else's, starting one anyway would attach heartbeat.sh to the caller's
        own `claude` process and stats (REVIEW.md § 2.3): it must not even try."""
        with unittest.mock.patch.object(self.mod, "_kill_heartbeat", return_value=False), \
             unittest.mock.patch.object(self.mod.subprocess, "run") as run:
            self.assertFalse(self.mod._restart_heartbeat("old", "kit-x", "focus"))
        run.assert_not_called()


class EndWritesWhatThisSessionDid(unittest.TestCase):
    """session.py end: the activity block session_stats.py's --activity reader derives from the
    transcript lands under `## What this session did`, right after `## Session stats` — never command
    arguments or tool output, and never written at all when there is no transcript (#53). `find_transcript`
    resolves `~/.claude/projects` through `HOME`, so a fake HOME isolates the transcript fully — no real
    workspace or env store is ever touched."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "store" / ".context"
        self.home = Path(self.tmp.name) / "home"
        self.proj = self.home / ".claude" / "projects" / "-home-x"
        self.proj.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _write_transcript(self, sid: str, secret: str) -> None:
        lines = [
            {"type": "user", "timestamp": "2026-09-28T09:00:00Z", "message": {"content": "go"}},
            {"type": "assistant", "requestId": "r1", "timestamp": "2026-09-28T09:00:01Z",
             "message": {"id": "msg_r1", "model": "claude-sonnet-x",
                         "usage": {"input_tokens": 10, "output_tokens": 5},
                         "content": [{"type": "tool_use", "name": "Bash",
                                       "input": {"command": f"git commit -m {secret}"}}]}},
        ]
        (self.proj / f"{sid}.jsonl").write_text(
            "\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")

    def test_end_writes_the_heading_right_after_session_stats(self):
        secret = "zzz-not-a-real-argument-should-never-appear-99887766"
        self._write_transcript("sess-end-activity", secret)
        env = {"HOME": str(self.home)}
        r = run("session.py", "register", "--name", "t-act", "--no-stats", root=self.root, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run("session.py", "end", "--name", "t-act", "--session-id", "sess-end-activity", root=self.root, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = (self.root / "sessions" / "t-act.md").read_text(encoding="utf-8")
        self.assertIn("## Session stats", doc)
        self.assertIn("## What this session did", doc)
        self.assertLess(doc.index("## Session stats"), doc.index("## What this session did"))
        self.assertIn("Commits & pushes (1)", doc)
        self.assertIn("- commit", doc)
        self.assertNotIn(secret, doc)  # identifiers only — never the command's own arguments

    def test_end_skips_the_heading_when_no_transcript_is_found(self):
        env = {"HOME": str(self.home)}
        r = run("session.py", "register", "--name", "t-noact", "--no-stats", root=self.root, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run("session.py", "end", "--name", "t-noact", "--session-id", "no-such-session", root=self.root, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = (self.root / "sessions" / "t-noact.md").read_text(encoding="utf-8")
        self.assertNotIn("## What this session did", doc)
        self.assertNotIn("## Session stats", doc)  # no transcript: neither block is written


class SuccessorSeesPredecessorOpenPRs(unittest.TestCase):
    """#351: registering with --successor-of prints the predecessor's `## Open PRs` lines, so session-register
    step 4 (re-arm, or drive to merge) is not skipped for want of a reminder."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".context"
        (self.root / "sessions").mkdir(parents=True)
        (self.root / "sessions" / "kit-01.md").write_text(
            "---\nsession: kit-01\nstatus: ended\n---\n\n## Open PRs\n\n"
            "- o/r#10 head abc123456 \u2014 driving to merge, no watcher\n- o/r#11 head def654321 \u2014 watcher armed\n\n"
            "## Next session\n\ncontinue\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_register_as_successor_prints_the_predecessors_open_prs(self):
        r = run("session.py", "register", "--name", "kit-01-2", "--no-stats", "--successor-of", "kit-01", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("predecessor kit-01 open PRs:\n- o/r#10 head abc123456 \u2014 driving to merge, no watcher\n"
                      "- o/r#11 head def654321 \u2014 watcher armed\n", r.stdout + "\n")
        self.assertNotIn("## Next session", r.stdout)  # only the Open PRs section
        r = run("session.py", "register", "--name", "kit-02", "--no-stats", root=self.root)
        self.assertNotIn("predecessor", r.stdout)  # a plain registration prints nothing extra

    def _asks(self, name: str) -> Path:
        f = self.root / "sessions" / name / "asks.tsv"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("id\taction\tlink\tsince\tstate\trecheck\tclosed\treason\n"
                     f"{name}:1\taccept build 12\thttps://ci.example/b/12\t2026-12-01T10:00:00Z\tnow\tcheck status\t\t\n"
                     f"{name}:2\tsend the draft\thttps://chat.example/d/7\t2026-12-02T10:00:00Z\toptional\tuser\t"
                     "2026-12-03T10:00:00Z\tmoot: answered in the thread\n", encoding="utf-8")
        return f

    def test_a_successor_gets_the_open_user_actions_and_no_item_drops(self):
        # #952 DW-4: the open item is copied with its id, the closed one stays in the predecessor's file only
        before = self._asks("kit-01").read_text(encoding="utf-8")
        r = run("session.py", "register", "--name", "kit-01-2", "--no-stats", "--successor-of", "kit-01", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("predecessor kit-01 open user actions (asks.tsv): 1 copied to sessions/kit-01-2/asks.tsv, ids kept", r.stdout)
        self.assertIn("| accept build 12 | https://ci.example/b/12 | 2026-12-01 10:00 UTC (", r.stdout)
        mine = (self.root / "sessions" / "kit-01-2" / "asks.tsv").read_text(encoding="utf-8").splitlines()
        self.assertEqual([ln.split("\t")[0] for ln in mine], ["id", "kit-01:1"])
        self.assertEqual(mine[1].split("\t")[3:6], ["2026-12-01T10:00:00Z", "now", "check status"])  # since and recheck kept
        # the predecessor's file is not rewritten, wherever the sweep moved it: both rows, the closed one with its reason
        kept = [f for f in (self.root / "sessions").rglob("asks.tsv") if "kit-01-2" not in f.parts]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), before)
        # a second register copies nothing twice
        r = run("session.py", "register", "--name", "kit-01-2", "--no-stats", "--successor-of", "kit-01", root=self.root)
        self.assertIn("0 copied", r.stdout)
        self.assertEqual(len((self.root / "sessions" / "kit-01-2" / "asks.tsv").read_text(encoding="utf-8").splitlines()), 2)

    def test_a_live_predecessor_keeps_its_user_actions(self):
        from datetime import datetime, timezone
        self._active("kit-09", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self._asks("kit-09")
        r = run("session.py", "register", "--name", "kit-09-2", "--no-stats", "--successor-of", "kit-09", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("predecessor kit-09 open user actions (asks.tsv): not copied: kit-09 is not ended", r.stdout)
        self.assertIn("https://ci.example/b/12", r.stdout)
        self.assertFalse((self.root / "sessions" / "kit-09-2" / "asks.tsv").exists())

    def test_a_predecessor_without_asks_tsv_has_no_user_action(self):
        r = run("session.py", "register", "--name", "kit-01-2", "--no-stats", "--successor-of", "kit-01", root=self.root)
        self.assertIn("predecessor kit-01 open user actions (asks.tsv):\nnone\n", r.stdout)

    def _active(self, name: str, heartbeat: str) -> None:
        (self.root / "sessions" / f"{name}.md").write_text(
            f"---\nsession: {name}\nstatus: active\nheartbeat: {heartbeat}\n---\n\n## Open PRs\n\nnone\n", encoding="utf-8")

    def test_a_stale_active_predecessor_is_ended_as_superseded(self):
        self._active("kit-07", "2020-01-01T00:00:00Z")
        r = run("session.py", "register", "--name", "kit-07-2", "--no-stats", "--successor-of", "kit-07", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ended predecessor kit-07", r.stdout)
        # the register's own index sweep archives an ended row whose successor has registered
        files = list((self.root / "sessions").rglob("kit-07.md")) + list((self.root / "sessions").rglob("kit-07-2026*.md"))
        self.assertEqual(len(files), 1)
        doc = files[0].read_text(encoding="utf-8")
        self.assertIn("status: ended", doc)
        self.assertIn("superseded by kit-07-2", doc)

    def test_a_fresh_active_predecessor_stays_active_with_a_warning(self):
        from datetime import datetime, timezone
        self._active("kit-08", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        r = run("session.py", "register", "--name", "kit-08-2", "--no-stats", "--successor-of", "kit-08", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("predecessor kit-08 left as is: still active", r.stderr)
        self.assertIn("status: active", (self.root / "sessions" / "kit-08.md").read_text(encoding="utf-8"))

    def _hb_ago(self, hours: float) -> str:
        from datetime import datetime, timedelta, timezone
        return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _register(self, pred: str, env: dict | None = None):
        return run("session.py", "register", "--name", f"{pred}-2", "--no-stats", "--successor-of", pred, root=self.root, env=env)

    def test_a_live_owner_keeps_a_stale_predecessor_active(self):
        # the owner process the heartbeat log names is still running (a claude-named stand-in): never ended, whatever the age
        self._active("kit-09", self._hb_ago(40))
        tmpdir = Path(self.tmp.name) / "tmp"
        logdir = tmpdir / f"ai-baton-{os.getuid()}"
        logdir.mkdir(parents=True)
        fake = Path(self.tmp.name) / "claude"
        fake.symlink_to(shutil.which("sleep"))
        proc = subprocess.Popen([str(fake), "60"])
        try:
            (logdir / "heartbeat-k.log").write_text(f"2026-01-01 start name=kit-09 owner={proc.pid} interval=60 session=none\n", encoding="utf-8")
            r = self._register("kit-09", env={"TMPDIR": str(tmpdir)})
        finally:
            proc.kill()
            proc.wait()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("owner process is still running", r.stderr)
        self.assertIn("status: active", (self.root / "sessions" / "kit-09.md").read_text(encoding="utf-8"))

    def test_a_dead_owner_does_not_keep_a_stale_predecessor(self):
        self._active("kit-10", self._hb_ago(40))
        tmpdir = Path(self.tmp.name) / "tmp"
        logdir = tmpdir / f"ai-baton-{os.getuid()}"
        logdir.mkdir(parents=True)
        (logdir / "heartbeat-k.log").write_text("2026-01-01 start name=kit-10 owner=999999999 interval=60 session=none\n", encoding="utf-8")
        r = self._register("kit-10", env={"TMPDIR": str(tmpdir)})
        self.assertIn("ended predecessor kit-10", r.stdout)

    def test_a_superseded_row_gets_its_stats_block_and_a_ledger_row(self):
        home = Path(self.tmp.name) / "home"
        proj = home / ".claude" / "projects" / "-x"
        proj.mkdir(parents=True)
        (proj / "sid-11.jsonl").write_text(json.dumps({"type": "assistant", "requestId": "r1", "timestamp": "2026-09-26T10:00:05Z",
            "message": {"id": "m1", "model": "claude-opus-x", "usage": {"input_tokens": 10, "output_tokens": 5},
                        "content": [{"type": "text", "text": "ok"}]}}) + "\n", encoding="utf-8")
        (self.root / "sessions" / "kit-11.md").write_text(
            f"---\nsession: kit-11\nstatus: active\nsession_id: sid-11\nheartbeat: {self._hb_ago(40)}\n---\n\n## Open PRs\n\nnone\n", encoding="utf-8")
        r = run("session.py", "register", "--name", "kit-11-2", "--successor-of", "kit-11", root=self.root, env={"HOME": str(home)})
        self.assertEqual(r.returncode, 0, r.stderr)
        files = list((self.root / "sessions").rglob("kit-11.md")) + list((self.root / "sessions").rglob("kit-11-2026*.md"))
        self.assertEqual(len(files), 1)
        self.assertIn("## Session stats", files[0].read_text(encoding="utf-8"))
        self.assertIn("kit-11", (self.root / "sessions" / "_ledger.md").read_text(encoding="utf-8"))

    def test_a_superseded_row_with_a_prompt_is_not_listed_as_a_starter(self):
        (self.root / "sessions" / "kit-12.md").write_text(
            f"---\nsession: kit-12\nstatus: active\nheartbeat: {self._hb_ago(20)}\n---\n\n## Open PRs\n\nnone\n\n"
            "## Next session\n\nPick the work up from the notes, then continue.\n", encoding="utf-8")
        r = self._register("kit-12")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ended predecessor kit-12", r.stdout)
        index = (self.root / "SESSION_INDEX.md").read_text(encoding="utf-8")
        self.assertNotIn("Register as the successor of kit-12;", index)
        self.assertFalse((self.root / "sessions" / "kit-12.md").exists())  # swept to the archive

    def test_a_stale_row_with_another_status_is_left_with_a_line(self):
        (self.root / "sessions" / "kit-13.md").write_text(
            f"---\nsession: kit-13\nstatus: blocked\nheartbeat: {self._hb_ago(40)}\n---\n\n## Open PRs\n\nnone\n", encoding="utf-8")
        r = self._register("kit-13")
        self.assertIn("predecessor kit-13 left as is: its status is `blocked`", r.stderr)
        self.assertIn("status: blocked", (self.root / "sessions" / "kit-13.md").read_text(encoding="utf-8"))

    def test_a_predecessor_without_a_heartbeat_is_left_alone(self):
        (self.root / "sessions" / "kit-14.md").write_text(
            "---\nsession: kit-14\nstatus: active\n---\n\n## Open PRs\n\nnone\n", encoding="utf-8")
        r = self._register("kit-14")
        self.assertIn("no readable heartbeat", r.stderr)
        self.assertIn("status: active", (self.root / "sessions" / "kit-14.md").read_text(encoding="utf-8"))

    def test_ended_reason_is_cleared_when_the_lane_registers_again(self):
        (self.root / "sessions" / "kit-15.md").write_text(
            "---\nsession: kit-15\nstatus: ended\nended_reason: superseded by kit-15-2\nheartbeat: 2026-01-01T00:00:00Z\n---\n\n## Open PRs\n\nnone\n", encoding="utf-8")
        r = run("session.py", "register", "--name", "kit-15", "--no-stats", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("ended_reason", (self.root / "sessions" / "kit-15.md").read_text(encoding="utf-8"))

    def _archived(self, fn: str, session: str, heartbeat: str, body: str) -> None:
        adir = self.root / "sessions" / "archive"
        adir.mkdir(parents=True, exist_ok=True)
        (adir / fn).write_text(f"---\nsession: {session}\nstatus: ended\nheartbeat: {heartbeat}\n---\n\n{body}", encoding="utf-8")

    def test_an_archived_predecessor_is_the_newest_heartbeat_of_its_own_lane(self):
        # the alphabetically-last file holds the OLDER heartbeat; a lane that merely starts with the name is ignored
        self._archived("kit-05-20260102.md", "kit-05", "2026-01-02T10:00:00Z", "## Open PRs\n\n- o/r#1 head old000000 \u2014 old\n")
        self._archived("kit-05-20260101.md", "kit-05", "2026-01-05T10:00:00Z", "## Open PRs\n\n- o/r#2 head new000000 \u2014 new\n")
        self._archived("kit-05-20260103.md", "kit-05-other", "2026-01-09T10:00:00Z", "## Open PRs\n\n- o/r#3 head oth000000 \u2014 other lane\n")
        r = run("session.py", "register", "--name", "kit-05-2", "--no-stats", "--successor-of", "kit-05", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("predecessor kit-05 open PRs:\n- o/r#2 head new000000 \u2014 new\n", r.stdout + "\n")
        self.assertNotIn("o/r#1", r.stdout)
        self.assertNotIn("o/r#3", r.stdout)
        self.assertTrue((self.root / "sessions" / "archive" / "kit-05-20260101.md").exists())  # read only, never restored

    def test_a_predecessor_without_the_heading_is_unknown_not_none(self):
        (self.root / "sessions" / "kit-06.md").write_text("---\nsession: kit-06\nstatus: ended\n---\n\n## Next session\n\nx\n", encoding="utf-8")
        r = run("session.py", "register", "--name", "kit-06-2", "--no-stats", "--successor-of", "kit-06", root=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("predecessor kit-06 open PRs:\nunknown (no ## Open PRs heading", r.stdout)
