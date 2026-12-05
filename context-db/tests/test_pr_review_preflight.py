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
HEAD = "a" * 40
OLD = "b" * 40
GH_STUB = """#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case "$*" in
  *"/reviews"*) [ -n "${STUB_FAIL_REVIEWS:-}" ] && exit 1; printf '%s' "${STUB_REVIEWS_RAW-$STUB_REVIEWS_JSON}";;
  *) [ -n "${STUB_FAIL_PULL:-}" ] && exit 1; printf '%s' "$STUB_PULL_JSON";;
esac
"""


def pull(**kw):
    p = {"state": "open", "merged": False, "draft": False, "requested_reviewers": [{"login": ME}], "requested_teams": [],
         "user": {"login": "author"}, "head": {"sha": HEAD}}
    p.update(kw)
    return p


def review(login, state, commit=HEAD, body=""):
    return {"user": {"login": login}, "state": state, "commit_id": commit, "body": body}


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
        extra = {k: v for k, v in extra.items() if v is not None}
        log = self.tmp / "gh.log"
        log.write_text("")
        env = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")}
        env.update({"PATH": f"{self.tmp / 'bin'}{os.pathsep}{env['PATH']}", "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"),
                    "WORKSPACE_GITHUB_LOGIN": ME, "STUB_LOG": str(log),
                    "STUB_PULL_JSON": json.dumps(pull_json), "STUB_REVIEWS_JSON": json.dumps(list(reviews)), **extra})
        env.pop("XDG_RUNTIME_DIR", None)
        if "STUB_REVIEWS_RAW" not in extra:
            env.pop("STUB_REVIEWS_RAW", None)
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
        bad_user = [{"user": "peer", "state": "APPROVED", "commit_id": HEAD}]
        nohead = pull()
        del nohead["head"]
        for name, args, extra in (
            ("pull fails", (pull(),), {"STUB_FAIL_PULL": "1"}),
            ("reviews fail", (pull(), []), {"STUB_FAIL_REVIEWS": "1"}),
            ("reviews body empty", (pull(), []), {"STUB_REVIEWS_RAW": ""}),
            ("reviews body not json", (pull(), []), {"STUB_REVIEWS_RAW": "<html>"}),
            ("review user not an object", (pull(), bad_user), {}),
            ("draft missing", ({**pull(), "draft": None}, []), {}),
            ("head missing", (nohead, []), {}),
        ):
            with self.subTest(name):
                p = self.run_pf(*args, **extra)
                self.assertEqual(p.returncode, 4, p.stdout)
                self.assertIn("unknown: ", p.stdout)
                self.assertNotIn("flags=none", p.stdout)
                self.assertIn("unknown", self.flags(p)["flags"].split(","))

    def test_a_flag_and_an_unknown_both_show_in_flags(self):
        f = self.flags(self.run_pf(pull(state="closed", merged=True), [], STUB_FAIL_REVIEWS="1"))
        self.assertEqual(f["flags"], "merged,unknown")

    def test_approval_on_an_older_head_is_stale_not_approved(self):
        f = self.flags(self.run_pf(pull(), [review("peer", "APPROVED", OLD)]))
        self.assertEqual((f["flags"], f["human_approvals"], f["stale_approvals"]), ("human-approved-stale", "0", "1"))

    def test_the_latest_review_decides_and_a_bot_login_is_never_human(self):
        rv = [review("peer", "APPROVED"), review("peer", "COMMENTED", body="one more thing"),
              review("dependabot[bot]", "APPROVED")]
        self.assertEqual(self.flags(self.run_pf(pull(), rv))["flags"], "none")
        rv = [review("peer", "APPROVED"), review("peer", "COMMENTED", body="")]
        self.assertEqual(self.flags(self.run_pf(pull(), rv))["flags"], "human-approved")

    def test_own_pr_and_already_reviewed(self):
        f = self.flags(self.run_pf(pull(requested_reviewers=[], user={"login": ME}), []))
        self.assertEqual(f["flags"], "own-pr")
        f = self.flags(self.run_pf(pull(requested_reviewers=[]), [review(ME, "COMMENTED", body="x")]))
        self.assertEqual(f["flags"], "already-reviewed")
        f = self.flags(self.run_pf(pull(), [review(ME, "COMMENTED", body="x")]))  # re-requested by name: a new review
        self.assertEqual(f["flags"], "none")

    def test_bad_arguments_are_exit_2(self):
        for args in ((), ("o/r",), ("o/r", "x"), ("nope", "7"), ("o/r", "0"), ("../..", "7"), ("o/..", "7"), ("o/r", "7", "8")):
            with self.subTest(args=args):
                self.assertEqual(self.run_pf(pull(), args=args).returncode, 2)
                self.assertEqual(self.calls, [], "no gh call on a usage error")

class SkillText(unittest.TestCase):
    def test_step_0b_runs_the_script_after_the_claim_check_and_before_the_spawn(self):
        skill = (KIT / "skills" / "pr-review" / "SKILL.md").read_text(encoding="utf-8")
        walk = (KIT / "skills" / "pr-review" / "reference" / "walk.md").read_text(encoding="utf-8")
        i_claim, i_pre, i_spawn = (skill.index(x) for x in ("## 0. Coordinate", "preflight.sh", "## 1–4."))
        self.assertTrue(i_claim < i_pre < i_spawn)
        self.assertIn("a Skip releases the claim", skill)
        self.assertIn("Parallel reads are fine; two reviews on one PR are not.", skill)
        self.assertIn("## 0b. Preflight", walk)
        self.assertIn("appends ` · draft` to the runner's RECOMMEND line", walk)


if __name__ == "__main__":
    unittest.main()
