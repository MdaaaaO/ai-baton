"""session_claims.py: who holds a PR, read from `sessions/<name>/prs.tsv`. A live claimant is returned, a STALE or ended
one is ignored, and anything unreadable reads as no claim. Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))
import session_claims  # noqa: E402

ORG = "acme"


def stamp(hours_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Claims(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sess = os.path.join(self.tmp.name, "sessions")
        os.makedirs(self.sess)

    def session(self, name, rows, hours=0.1, status="active", session_id="", state=""):
        """A registry doc plus its prs.tsv (`rows` are raw lines)."""
        fm = [f"session: {name}", f"status: {status}", f"heartbeat: {stamp(hours)}"]
        if session_id:
            fm.append(f"session_id: {session_id}")
        if state:
            fm.append(f"state: {state}")
        Path(self.sess, f"{name}.md").write_text("---\n" + "\n".join(fm) + "\n---\n\n# Session\n")
        d = Path(self.sess, name); d.mkdir(exist_ok=True)
        d.joinpath("prs.tsv").write_text("repo\tpr\thead7\tstate\tticket\trole\n" + "".join(r + "\n" for r in rows))

    def who(self, key, self_id=""):
        return session_claims.read_claims(self.sess, ORG, self_id).get(key, [])

    def test_the_live_claimant_is_returned_and_a_stale_one_is_ignored(self):
        self.session("lane-live", ["acme/widgets\t7\t\tclaimed\t\treview"], hours=1)
        self.session("lane-stale", ["acme/widgets\t7\t\tclaimed\t\treview"], hours=session_claims_stale() + 1)
        self.assertEqual(self.who("acme/widgets#7"), ["lane-live"])

    def test_an_ended_or_retired_session_or_an_unreadable_heartbeat_holds_nothing(self):
        self.session("lane-ended", ["acme/widgets\t7\t\tclaimed\t\treview"], status="ended")
        self.session("lane-retired", ["acme/widgets\t8\t\tclaimed\t\treview"], state="retired")
        self.session("lane-nohb", ["acme/widgets\t9\t\tclaimed\t\treview"])
        Path(self.sess, "lane-nohb.md").write_text("---\nsession: lane-nohb\nstatus: active\n---\n")
        self.assertEqual(session_claims.read_claims(self.sess, ORG), {})

    def test_a_five_column_row_reads_as_author_and_a_watch_row_claims_nothing(self):
        self.session("lane-a", ["acme/widgets\t5\tabc1234\topen\tK-1", "acme/widgets\t6\t\tclaimed\t\twatch"])
        self.assertEqual(self.who("acme/widgets#5"), ["lane-a"])
        self.assertEqual(self.who("acme/widgets#6"), [])

    def test_a_bare_repo_takes_the_org_and_case_does_not_matter(self):
        self.session("lane-a", ["Widgets\t5\t\tclaimed\t\treview"])
        self.assertEqual(self.who("acme/widgets#5"), ["lane-a"])
        self.assertEqual(session_claims.read_claims(self.sess, ""), {})   # no github.org: unreadable, so no claim

    def test_unknown_role_short_rows_and_a_missing_dir_read_as_no_claim(self):
        self.session("lane-a", ["acme/widgets\t5\t\tclaimed\t\towner", "acme/widgets", "acme/widgets\tx\t\t\t\treview"])
        self.assertEqual(session_claims.read_claims(self.sess, ORG), {})
        self.assertEqual(session_claims.read_claims(os.path.join(self.tmp.name, "none"), ORG), {})

    def test_the_callers_own_claim_is_left_out_and_review_comes_before_author(self):
        self.session("lane-me", ["acme/widgets\t5\t\tclaimed\t\treview"], session_id="sid-me")
        self.session("lane-b", ["acme/widgets\t5\tabc\topen\tK-2"])
        self.session("lane-a", ["acme/widgets\t5\t\tclaimed\t\treview"])
        self.assertEqual(self.who("acme/widgets#5"), ["lane-a", "lane-me", "lane-b"])
        self.assertEqual(self.who("acme/widgets#5", "sid-me"), ["lane-a", "lane-b"])

    def test_the_12_hour_boundary_and_a_heartbeat_in_the_future(self):
        stale = session_claims_stale()
        self.session("lane-in", ["acme/widgets\t7\t\tclaimed\t\treview"], hours=stale - 0.1)
        self.session("lane-out", ["acme/widgets\t8\t\tclaimed\t\treview"], hours=stale + 0.1)
        self.session("lane-future", ["acme/widgets\t9\t\tclaimed\t\treview"], hours=-24 * 365)
        self.assertEqual(session_claims.read_claims(self.sess, ORG), {"acme/widgets#7": ["lane-in"]})

    def test_an_unreadable_session_doc_holds_nothing_with_one_note_and_a_symlinked_dir_is_skipped(self):
        import contextlib
        import io
        self.session("lane-bad", ["acme/widgets\t7\t\tclaimed\t\treview"])
        Path(self.sess, "lane-bad.md").write_bytes(b"---\nsession: lane-bad\nstatus: active\n\xff\xfe\x80---\n")
        self.session("lane-ok", ["acme/widgets\t8\t\tclaimed\t\treview"])
        outside = Path(self.tmp.name, "outside"); outside.mkdir()
        outside.joinpath("prs.tsv").write_text("acme/widgets\t9\t\tclaimed\t\treview\n")
        Path(self.sess, "lane-ln").symlink_to(outside, target_is_directory=True)
        Path(self.sess, "lane-ln.md").write_text(Path(self.sess, "lane-ok.md").read_text().replace("lane-ok", "lane-ln"))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            got = session_claims.read_claims(self.sess, ORG)
        self.assertEqual(got, {"acme/widgets#8": ["lane-ok"]})
        self.assertEqual(err.getvalue().count("lane-bad"), 1, err.getvalue())


def session_claims_stale() -> float:
    import gen_sessions
    return gen_sessions.STALE_HOURS


class Cli(unittest.TestCase):

    def run_cli(self, root, *args, env=None):
        e = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
        e["CONTEXT_ROOT"] = str(root)
        e.update(env or {})
        return subprocess.run([sys.executable, str(BIN / "session_claims.py"), *args], env=e, cwd=BIN, capture_output=True, text=True)

    def test_who_and_list_over_a_registered_claim_and_a_bad_key(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / ".context"
            env_dir = root / "reference" / "env"; env_dir.mkdir(parents=True)
            env_dir.joinpath("config.json").write_text(json.dumps({"github": {"org": ORG}}))
            reg = subprocess.run([sys.executable, str(BIN / "session.py"), "register", "--name", "lane-cli", "--no-stats",
                                  "--claim", "widgets#12:review"],
                                 env={**os.environ, "CONTEXT_ROOT": str(root)}, cwd=BIN, capture_output=True, text=True)
            self.assertEqual(reg.returncode, 0, reg.stderr)
            r = self.run_cli(root, "who", "Acme/Widgets#12")
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "lane-cli"), r.stderr)
            r = self.run_cli(root, "who", "acme/widgets#13")
            self.assertEqual((r.returncode, r.stdout), (0, ""))
            self.assertEqual(json.loads(self.run_cli(root, "list").stdout), {"acme/widgets#12": ["lane-cli"]})
            self.assertEqual(self.run_cli(root, "who", "widgets#12").returncode, 2)
            end = subprocess.run([sys.executable, str(BIN / "session.py"), "end", "--name", "lane-cli", "--no-stats"],
                                 env={**os.environ, "CONTEXT_ROOT": str(root)}, cwd=BIN, capture_output=True, text=True)
            self.assertEqual(end.returncode, 0, end.stderr)
            self.assertEqual(self.run_cli(root, "who", "acme/widgets#12").stdout, "")   # an ended session holds nothing


class Register(unittest.TestCase):
    """DW-3 and DW-4: what `session.py register --claim` says and writes over a row that is already there."""

    def register(self, root, *claim):
        return subprocess.run([sys.executable, str(BIN / "session.py"), "register", "--name", "lane-k", "--no-stats", *claim],
                              env={**os.environ, "CONTEXT_ROOT": str(root)}, cwd=BIN, capture_output=True, text=True)

    def root(self, rows):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root = Path(t.name) / ".context"
        env_dir = root / "reference" / "env"; env_dir.mkdir(parents=True)
        env_dir.joinpath("config.json").write_text(json.dumps({"github": {"org": ORG}}))
        d = root / "sessions" / "lane-k"; d.mkdir(parents=True)
        d.joinpath("prs.tsv").write_text("repo\tpr\thead7\tstate\tticket\trole\n" + "".join(r + "\n" for r in rows))
        return root, d / "prs.tsv"

    def test_a_kept_row_is_reported_as_kept_and_not_as_written(self):
        root, tsv = self.root(["acme/widgets\t5\tabc1234\tpr\t7\t"])
        r = self.register(root, "--claim", "acme/widgets#5:review")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("claims acme/widgets#5 not written: the existing row (no role) was kept", r.stdout)
        self.assertNotRegex(r.stdout, r"claims [^\n]*written \(")
        self.assertEqual(len(tsv.read_text().splitlines()), 2)

    def test_a_bare_repo_row_and_an_owner_repo_claim_are_one_row(self):
        root, tsv = self.root(["widgets\t5\tabc1234\tpr\t7\t", "Widgets\t12\t\tclaimed\t\treview"])
        r = self.register(root, "--claim", "acme/widgets#5:review,acme/widgets#12:watch")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = [ln.split("\t") for ln in tsv.read_text().splitlines()[1:]]
        self.assertEqual([(c[1], c[5]) for c in rows], [("5", ""), ("12", "watch")])   # the kept row stays, the claim row is replaced
        self.assertIn("claims acme/widgets#5 not written", r.stdout)


class PrsTsvLock(unittest.TestCase):
    """DW-7: every writer of `prs.tsv` in session.py holds the lock `swarm.py render` takes."""

    def setUp(self):
        import session
        import fsutil
        self.session, self.fsutil = session, fsutil
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.sess = os.path.join(t.name, "sessions")
        os.makedirs(os.path.join(self.sess, "lane-k"))
        self.tsv = os.path.join(self.sess, "lane-k", "prs.tsv")
        with open(self.tsv, "w", encoding="utf-8") as fh:
            fh.write("repo\tpr\thead7\tstate\tticket\trole\nacme/old\t9\t\tclaimed\t\treview\nacme/mine\t5\tabc1234\tpr\t7\t\n")
        p = mock.patch.object(session, "SESS_DIR", self.sess)
        p.start()
        self.addCleanup(p.stop)

    def held_during(self, call):
        """Whether `call` wrote prs.tsv while holding `fsutil.locked` on it."""
        seen = {"held": False, "wrote": False}
        real_locked, real_write = self.session.locked, self.session.atomic_write

        @contextlib.contextmanager
        def locked(path):
            with real_locked(path):
                seen["held"] = True
                try:
                    yield
                finally:
                    seen["held"] = False

        def write(path, text):
            seen["wrote"] = seen["wrote"] or seen["held"]
            seen.setdefault("outside", []).extend([] if seen["held"] else [path])
            return real_write(path, text)

        with mock.patch.object(self.session, "locked", locked), mock.patch.object(self.session, "atomic_write", write):
            call()
        return seen

    def test_a_claim_write_holds_the_lock_and_keeps_every_claim_behaviour(self):
        seen = self.held_during(lambda: self.session.write_claims("lane-k", [("acme/new", 3, "watch"), ("acme/old", 9, "none"),
                                                                              ("acme/mine", 5, "review")]))
        self.assertTrue(seen["wrote"])
        self.assertEqual(seen.get("outside", []), [])
        rows = Path(self.tsv).read_text().splitlines()
        self.assertEqual(rows[1:], ["acme/mine\t5\tabc1234\tpr\t7\t", "acme/new\t3\t\tclaimed\t\twatch"])  # old removed, own row kept, 5 skipped

    def test_dropping_review_claims_holds_the_lock(self):
        seen = self.held_during(lambda: self.session._drop_review_claims("lane-k"))
        self.assertTrue(seen["wrote"])
        self.assertEqual(seen.get("outside", []), [])
        self.assertEqual(Path(self.tsv).read_text().splitlines()[1:], ["acme/mine\t5\tabc1234\tpr\t7\t"])

    def test_every_atomic_write_of_prs_tsv_in_session_py_sits_in_a_lock(self):
        src = (BIN / "session.py").read_text(encoding="utf-8")
        for fn in ("write_claims", "_drop_review_claims"):
            body = src[src.index(f"def {fn}("):]
            body = body[:body.index("\ndef ", 1)]
            self.assertIn("with locked(f):", body, fn)

    def test_a_claim_waits_for_a_holder_of_the_lock_and_is_not_lost(self):
        import threading
        done = threading.Event()
        with self.fsutil.locked(self.tsv):
            t = threading.Thread(target=lambda: (self.session.write_claims("lane-k", [("acme/new", 3, "watch")]), done.set()))
            t.start()
            self.assertFalse(done.wait(0.3))  # blocked while another writer (a render) holds the file
        t.join(timeout=10)
        self.assertTrue(done.is_set())
        self.assertIn("acme/new\t3\t\tclaimed\t\twatch", Path(self.tsv).read_text())


if __name__ == "__main__":
    unittest.main()
