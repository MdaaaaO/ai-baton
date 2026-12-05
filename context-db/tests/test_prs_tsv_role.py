"""The `role` column of `sessions/<name>/prs.tsv` (#784): `session-register CLAIM=` writes six-column rows with an
`owner/repo` and a role, and every reader of the file takes a six-column row as it takes a five-column one. Stdlib
unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "bin"
KIT = BIN.parents[1]
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(KIT / "skills" / "cost-report"))
import gen_sessions  # noqa: E402
import mission  # noqa: E402
import session  # noqa: E402
import session_claims  # noqa: E402
import swarm  # noqa: E402

SIX = "acme/widgets\t12\t\tclaimed\t\treview"
FIVE = "acme/widgets\t5\tabc1234\topen\tK-1"


class Writer(unittest.TestCase):
    """DW-3: the rows a CLAIM= writes."""

    def register(self, root, *claim):
        env = {**os.environ, "CONTEXT_ROOT": str(root)}
        return subprocess.run([sys.executable, str(BIN / "session.py"), "register", "--name", "lane-w", "--no-stats", *claim],
                              env=env, cwd=BIN, capture_output=True, text=True)

    def test_claim_rows_use_owner_repo_and_a_role_and_replace_the_same_pr(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / ".context"
            env_dir = root / "reference" / "env"; env_dir.mkdir(parents=True)
            env_dir.joinpath("config.json").write_text(json.dumps({"github": {"org": "acme"}}))
            r = self.register(root, "--claim", "widgets#12:review,acme/gadgets#3:watch")
            self.assertEqual(r.returncode, 0, r.stderr)
            tsv = root / "sessions" / "lane-w" / "prs.tsv"
            rows = [ln.split("\t") for ln in tsv.read_text().splitlines()]
            self.assertEqual(rows[0][-1], "role")
            self.assertEqual([(c[0], c[1], c[5]) for c in rows[1:]], [("acme/widgets", "12", "review"), ("acme/gadgets", "3", "watch")])
            self.assertTrue(all(len(c) == 6 for c in rows))
            self.assertEqual(self.register(root, "--claim", "acme/widgets#12:author").returncode, 0)   # same PR: replaced
            rows = [ln.split("\t") for ln in tsv.read_text().splitlines()[1:]]
            self.assertEqual(sorted((c[0], c[1], c[5]) for c in rows), [("acme/gadgets", "3", "watch"), ("acme/widgets", "12", "author")])

    def test_register_says_when_the_existing_row_was_kept(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / ".context"
            d = root / "sessions" / "lane-w"; d.mkdir(parents=True)
            d.joinpath("prs.tsv").write_text("repo\tpr\thead7\tstate\tticket\n" + FIVE + "\n")
            r = self.register(root, "--claim", "acme/widgets#5:review,acme/widgets#9:review")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("claims acme/widgets#9:review written", r.stdout)
            self.assertIn("claims acme/widgets#5 not written: the existing row (no role) was kept", r.stdout)
            self.assertNotIn("#5:review written", r.stdout)

    def test_a_bad_claim_exits_non_zero_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / ".context"
            env_dir = root / "reference" / "env"; env_dir.mkdir(parents=True)
            env_dir.joinpath("config.json").write_text(json.dumps({"github": {"org": "acme"}}))
            for bad in ("widgets#12:owner", "widgets#x:review", "widgets:review", "a/b/c#1:review"):
                r = self.register(root, "--claim", bad)
                self.assertNotEqual(r.returncode, 0, bad)
            self.assertFalse((root / "sessions" / "lane-w.md").exists())
            env_dir.joinpath("config.json").write_text("{}")   # a bare repo and no github.org
            self.assertNotEqual(self.register(root, "--claim", "widgets#12:review").returncode, 0)


class WriterRules(unittest.TestCase):
    """The claim rows CLAIM= writes, in process: lower-case, no `.`/`..`, `none` releases, a non-claim row is kept."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sess = Path(self.tmp.name, "sessions"); (self.sess / "lane-w").mkdir(parents=True)
        self.tsv = self.sess / "lane-w" / "prs.tsv"
        p = unittest.mock.patch.object(session, "SESS_DIR", str(self.sess)); p.start(); self.addCleanup(p.stop)
        q = contextlib.redirect_stderr(io.StringIO()); q.__enter__(); self.addCleanup(q.__exit__, None, None, None)

    def test_case_dot_segments_release_and_a_kept_non_claim_row(self):
        self.assertEqual(session.parse_claims("ACME/Widgets#0007:review"), [("acme/widgets", 7, "review")])
        for bad in ("a/..#1:review", "./b#1:review", "a/.#1:review"):
            with self.assertRaises(SystemExit, msg=bad):
                session.parse_claims(bad)
        self.tsv.write_text("repo\tpr\thead7\tstate\tticket\n" + FIVE + "\n")   # what swarm.py render writes
        session.write_claims("lane-w", session.parse_claims("acme/widgets#5:review,acme/widgets#7:review"))
        rows = [ln.split("\t") for ln in self.tsv.read_text().splitlines()]
        self.assertEqual({len(c) for c in rows}, {6})                      # the header and the rows agree
        self.assertEqual(rows[1][:5], FIVE.split("\t"))                    # the render's row is kept, not replaced
        self.assertEqual([(c[1], c[5]) for c in rows[1:]], [("5", ""), ("7", "review")])
        session.write_claims("lane-w", session.parse_claims("acme/widgets#7:none,acme/widgets#5:none"))
        self.assertEqual(self.tsv.read_text().splitlines()[1:], [FIVE + "\t"])   # released; the own row stays

    def test_a_bare_repo_row_and_an_owner_repo_claim_are_one_pr(self):
        self.tsv.write_text("repo\tpr\thead7\tstate\tticket\n" + "widgets\t5\tabc1234\topen\tK-1\n")
        err = io.StringIO()
        with unittest.mock.patch.object(session.profile, "get", return_value="acme"), contextlib.redirect_stderr(err):
            skipped = session.write_claims("lane-w", session.parse_claims("acme/widgets#5:review"))
        self.assertEqual(skipped, {("acme/widgets", 5)})
        self.assertNotIn("review", self.tsv.read_text())
        self.assertIn("claim skipped", err.getvalue())


class Readers(unittest.TestCase):
    """DW-5: session.py, mission.py, gen_sessions.py, swarm.py and cost_report.py against a six-column file."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sess = Path(self.tmp.name, "sessions"); (self.sess / "lane-r").mkdir(parents=True)
        self.tsv = self.sess / "lane-r" / "prs.tsv"
        self.tsv.write_text("repo\tpr\thead7\tstate\tticket\trole\n" + SIX + "\n" + FIVE + "\n")
        self.sess.joinpath("lane-r.md").write_text("---\nsession: lane-r\nstatus: active\n---\n\n# Session\n")

    def test_session_py_reads_both_widths(self):
        with unittest.mock.patch.object(session, "SESS_DIR", str(self.sess)):
            self.assertEqual(session._prs_tsv_rows("lane-r"), [SIX, FIVE])
            self.assertEqual(session._owned("lane-r", {})[1], ["acme/widgets#5"])   # a review claim is not owned
            out = session._predecessor_open_prs("lane-r")
        # BLOCK-2: the successor re-arms the open-PR block only; the review row sits in its own block, never in that one
        own, _, claims = out.partition("review/watch claims")
        self.assertIn(FIVE, own)
        self.assertNotIn(SIX, own)
        self.assertIn(SIX, claims)

    def test_a_claim_only_file_falls_back_to_the_prose_open_prs(self):
        (self.sess / "lane-p").mkdir()
        (self.sess / "lane-p" / "prs.tsv").write_text("repo\tpr\thead7\tstate\tticket\trole\n" + SIX + "\n")
        self.sess.joinpath("lane-p.md").write_text("---\nsession: lane-p\nstatus: active\n---\n\n# Session\n\n## Open PRs\n\n- acme/widgets#40 draft\n")
        with unittest.mock.patch.object(session, "SESS_DIR", str(self.sess)):
            out = session._predecessor_open_prs("lane-p")
        own, _, claims = out.partition("review/watch claims")
        self.assertIn("acme/widgets#40", own)
        self.assertNotIn("(prs.tsv)", own)
        self.assertNotIn(SIX, own)
        self.assertIn(SIX, claims)
        rows = mission.session_open_prs(self.sess / "lane-p.md", "## Open PRs\n\n- acme/widgets#40 draft\n")
        self.assertEqual([(r["number"], r.get("claim")) for r in rows], [(40, None), (12, "review")])
        # a file with an authored row is unchanged: the table speaks, the prose is not read
        (self.sess / "lane-p" / "prs.tsv").write_text("repo\tpr\thead7\tstate\tticket\trole\n" + SIX + "\n" + FIVE + "\n")
        with unittest.mock.patch.object(session, "SESS_DIR", str(self.sess)):
            self.assertIn("(prs.tsv)\n" + FIVE, session._predecessor_open_prs("lane-p"))
        self.assertEqual([r["number"] for r in mission.session_open_prs(self.sess / "lane-p.md", "## Open PRs\n\n- #40\n")], [12, 5])
        # claimed then released: the writer leaves the header-only file, and both readers read the prose list
        prose = "## Open PRs\n\n- acme/widgets#40 draft\n"
        (self.sess / "lane-p" / "prs.tsv").write_text(session.PRS_TSV_HEADER + "\n" + SIX + "\n")
        with unittest.mock.patch.object(session.profile, "get", return_value="acme"), unittest.mock.patch.object(session, "SESS_DIR", str(self.sess)):
            session.write_claims("lane-p", session.parse_claims("acme/widgets#12:none"))
            self.assertEqual((self.sess / "lane-p" / "prs.tsv").read_text(), session.PRS_TSV_HEADER + "\n")
            out = session._predecessor_open_prs("lane-p")
        self.assertIn("acme/widgets#40", out)
        self.assertNotIn("(prs.tsv)", out)
        self.assertEqual([r["number"] for r in mission.session_open_prs(self.sess / "lane-p.md", prose)], [40])
        (self.sess / "lane-p" / "prs.tsv").write_text("repo\tpr\thead7\tstate\tticket\n" + FIVE + "\n")   # old five-column file
        with unittest.mock.patch.object(session, "SESS_DIR", str(self.sess)):
            self.assertIn("(prs.tsv)\n" + FIVE, session._predecessor_open_prs("lane-p"))

    def test_mission_py_reads_both_widths(self):
        rows = mission.prs_tsv_entries(self.sess / "lane-r.md")
        self.assertEqual([(r["repo"], r["number"]) for r in rows], [("acme/widgets", 12), ("acme/widgets", 5)])
        self.assertEqual((rows[0].get("claim"), rows[0]["text"]), ("review", "review claim: acme/widgets#12"))
        self.assertNotIn("claim", rows[1])

    def test_a_restored_swept_lane_loses_its_review_claims(self):
        arch = self.sess / "archive"; arch.mkdir()
        os.replace(self.sess / "lane-r.md", arch / "lane-r.md")
        os.replace(self.sess / "lane-r", arch / "lane-r")
        with unittest.mock.patch.object(session, "SESS_DIR", str(self.sess)), contextlib.redirect_stdout(io.StringIO()):
            session.restore_from_archive("lane-r")
        self.assertEqual(self.tsv.read_text(), "repo\tpr\thead7\tstate\tticket\trole\n" + FIVE + "\n")

    def test_gen_sessions_py_carries_the_six_column_file_with_its_row(self):
        dst_md = str(self.sess / "archive" / "lane-r-20260101.md")
        os.makedirs(os.path.dirname(dst_md))
        with unittest.mock.patch.object(gen_sessions, "SESS_DIR", str(self.sess)):
            gen_sessions._archive_session_dir("lane-r", dst_md)
        moved = self.sess / "archive" / "lane-r-20260101" / "prs.tsv"
        self.assertIn(SIX, moved.read_text())

    def test_swarm_py_writes_five_columns_and_session_claims_reads_them_as_author(self):
        led = {"repo": "acme/widgets", "tickets": {"K-1": {"repo": "acme/widgets", "pr": 5, "head": "abc1234def", "status": "pr",
                                                           "pr_state": "open"}}}
        with unittest.mock.patch.object(swarm, "pr_open", return_value=True):
            written = swarm.prs_tsv(led)
        row = written.splitlines()[1]
        self.assertEqual(len(row.split("\t")), 5)
        self.assertEqual(session_claims.parse_row(row, "acme"), ("acme/widgets#5", "author"))
        self.assertEqual(session_claims.parse_row(SIX, "acme"), ("acme/widgets#12", "review"))

    def test_cost_report_py_keeps_its_own_prs_tsv_and_never_reads_the_registry_file(self):
        src = (KIT / "skills" / "cost-report" / "cost_report.py").read_text()
        self.assertIn('work / "prs.tsv"', src)          # a different file: the report's own work dir
        self.assertNotIn('"sessions"', src)
        self.assertNotIn("SESS_DIR", src)


if __name__ == "__main__":
    unittest.main()
