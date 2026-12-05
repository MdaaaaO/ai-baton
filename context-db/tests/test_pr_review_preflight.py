"""skills/pr-review/scripts/preflight.sh (#868): one read of a PR's state before the runner spawns. Stub `gh` on
PATH (two reads: the pull, its reviews), temp dirs, no network. One shared workspace for the class; each case is
one script run. Run: make -C context-db test T=test_pr_review_preflight."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SCRIPT = KIT / "skills" / "pr-review" / "scripts" / "preflight.sh"
ME = "tester"
GH_STUB = """#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case "$*" in
  *"/reviews"*) [ -n "${STUB_FAIL_REVIEWS:-}" ] && exit 1; printf '%s' "$STUB_REVIEWS_JSON";;
  *) [ -n "${STUB_FAIL_PULL:-}" ] && exit 1; printf '%s' "$STUB_PULL_JSON";;
esac
"""


def pull(**kw):
    p = {"state": "open", "merged": False, "draft": False, "requested_reviewers": [{"login": ME}], "requested_teams": []}
    p.update(kw)
    return p


def review(login, state):
    return {"user": {"login": login}, "state": state}


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class Preflight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="kit-preflight-test.")))
        (cls.tmp / "ws" / ".context").mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("WORKSPACE_", "CLAUDE_PLUGIN_OPTION_"))}
        env["CONTEXT_ROOT"] = str(cls.tmp / "ws" / ".context")
        for args in (("init", "--blank"), ("config-set", "github.bots", '["robo[bot]"]'),
                     ("config-set", "github.owner_teams", '["core"]')):
            r = subprocess.run(["python3", str(KIT / "context-db" / "bin" / "kb.py"), *args], env=env,
                               capture_output=True, text=True, timeout=60)
            assert r.returncode == 0, r.stderr
        (cls.tmp / "bin").mkdir()
        gh = cls.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def run_pf(self, pull_json, reviews=(), args=("o/r", "7"), **extra):
        log = self.tmp / "gh.log"
        log.write_text("")
        env = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")}
        env.update({"PATH": f"{self.tmp / 'bin'}{os.pathsep}{env['PATH']}", "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"),
                    "WORKSPACE_GITHUB_LOGIN": ME, "STUB_LOG": str(log),
                    "STUB_PULL_JSON": json.dumps(pull_json), "STUB_REVIEWS_JSON": json.dumps(list(reviews)), **extra})
        env.pop("XDG_RUNTIME_DIR", None)
        p = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=60)
        self.calls = log.read_text().splitlines()
        return p

    def flags(self, p):
        line = p.stdout.splitlines()[0]
        self.assertTrue(line.startswith("preflight: o/r#7 "), line)
        return dict(kv.split("=", 1) for kv in line.split()[2:])

    def test_direct_request_on_an_open_pr_prints_no_flag(self):
        p = self.run_pf(pull(), [review("peer", "COMMENTED")])
        self.assertEqual(p.returncode, 0, p.stderr)
        f = self.flags(p)
        self.assertEqual((f["flags"], f["requested"], f["state"], f["draft"]), ("none", "direct", "open", "no"))
        self.assertEqual(len(self.calls), 2, "the pull and its reviews, nothing else")
        self.assertTrue(all(c.startswith("api ") and "-X" not in c and "POST" not in c for c in self.calls))

    def test_each_flag(self):
        cases = {
            "merged": (pull(state="closed", merged=True), []),
            "closed": (pull(state="closed"), []),
            "draft": (pull(draft=True), []),
            "not-requested": (pull(requested_reviewers=[]), []),
            "human-approved": (pull(), [review("peer", "APPROVED")]),
        }
        for flag, (pj, rv) in cases.items():
            with self.subTest(flag=flag):
                p = self.run_pf(pj, rv)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(self.flags(p)["flags"], flag)

    def test_team_only_request(self):
        p = self.run_pf(pull(requested_reviewers=[], requested_teams=[{"slug": "core"}]), [])
        self.assertEqual(p.returncode, 0, p.stderr)
        f = self.flags(p)
        self.assertEqual((f["flags"], f["requested"]), ("team-only", "team"))
        # a team that is not in github.owner_teams is not the user's request
        f = self.flags(self.run_pf(pull(requested_reviewers=[], requested_teams=[{"slug": "other"}]), []))
        self.assertEqual((f["flags"], f["requested"]), ("not-requested", "none"))

    def test_flags_combine_and_bots_and_self_do_not_count(self):
        rv = [review("peer", "APPROVED"), review("peer", "CHANGES_REQUESTED"), review(ME, "APPROVED"), review("robo[bot]", "APPROVED"), review("peer2", "APPROVED")]
        f = self.flags(self.run_pf(pull(draft=True), rv))
        self.assertEqual((f["flags"], f["human_approvals"], f["changes_requested"]), ("draft,human-approved", "1", "1"))

    def test_unreadable_facts_are_unknown_never_none(self):
        for name, args, extra in (
            ("pull fails", (pull(),), {"STUB_FAIL_PULL": "1"}),
            ("reviews fail", (pull(), []), {"STUB_FAIL_REVIEWS": "1"}),
            ("draft missing", ({"state": "open", "merged": False, "requested_reviewers": [], "requested_teams": []}, []), {}),
        ):
            with self.subTest(name):
                p = self.run_pf(*args, **extra)
                self.assertEqual(p.returncode, 4, p.stdout)
                self.assertIn("unknown: ", p.stdout)
                self.assertNotIn("flags=none", p.stdout)

    def test_usage_error_is_exit_2(self):
        for args in ((), ("o/r",), ("o/r", "x"), ("nope", "7")):
            with self.subTest(args=args):
                self.assertEqual(self.run_pf(pull(), args=args).returncode, 2)


if __name__ == "__main__":
    unittest.main()
