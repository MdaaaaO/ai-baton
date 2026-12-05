"""The delta re-review (#785): `fetch-context.sh` writes `delta.patch` and `prior.json` in `follow_up` mode, and
`fetch-context.sh --delta-check` is the script-side gate on the delta-runner's `delta.json`: an all-addressed verdict passes
only when every hunk it cites is a real hunk of the finding's file that touches its lines, and anything else goes to the full
runner (exit 3). A false "addressed" must never reach the walk as a close-out.

Each fetch runs the script against a stub `gh` (the one of test_pr_review_scripts.py, behind a wrapper that answers the
compare and events reads), no network. Stdlib unittest. Run: make -C context-db test."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_pr_review_scripts import FETCH, GH_STUB, HEAD, PR, PR_JSON, REPO

OLD = "c" * 40
ME = "tester"
AUTHOR = "author"

WRAP = r"""#!/usr/bin/env bash
# the compare of our reviewed head with the head, and the PR's events; every other call goes to the shared stub
for a in "$@"; do
  case "$a" in
    repos/*/compare/*...*\?per_page=1) printf '{"merge_base_commit":{"sha":"%s"}}\n' "$(printf 'b%.0s' $(seq 40))"; exit 0 ;;
    repos/*/compare/*...*) echo "$*" >> "$STUB_LOG"; [ -n "${STUB_COMPARE_JSON:-}" ] || { echo "HTTP 404" >&2; exit 1; }; printf '%s\n' "$STUB_COMPARE_JSON"; exit 0 ;;
    repos/*/issues/*/events\?per_page=100) echo "$*" >> "$STUB_LOG"; printf '%s\n' "${STUB_EVENTS_JSON:-[]}"; exit 0 ;;
  esac
done
exec "$STUB_BASE" "$@"
"""

HUNK1 = "@@ -8,5 +8,5 @@ def f():\n a\n b\n-c\n+C\n d\n e"
HUNK2 = "@@ -28,5 +28,5 @@ def g():\n a\n b\n-c\n+C\n d\n e"
FILES = [{"filename": "app.py", "status": "modified", "changes": 4, "additions": 2, "deletions": 2,
          "patch": "@@ -1,3 +1,3 @@\n x\n-y\n+Y\n z"}]


def review(rid: int, commit: str, body: str, user: str = ME) -> dict:
    return {"id": rid, "user": {"login": user}, "state": "COMMENTED", "commit_id": commit, "body": body,
            "submitted_at": "2026-01-01T00:00:00Z", "html_url": f"https://example.test/r/{rid}"}


def marked(head: str, text: str = "") -> str:
    return f"{text}\n\n<!-- pr-review:v1 head={head} base={'b' * 40} by={ME} -->"


def comment(i: int, who: str, body: str) -> dict:
    return {"databaseId": i, "author": {"login": who}, "body": body, "createdAt": f"2026-01-02T00:{i % 60:02d}:00Z",
            "url": f"https://example.test/c/{i}"}


def thread(tid: str, line: int, talk: list, resolved: bool = False, review_id: int = 1, commit: str = OLD) -> dict:
    """A review thread as the GraphQL query returns it: the first 50 comments, the root (first:1) and the last (last:1) apart."""
    cs = [comment(n, who, body) for n, (who, body) in enumerate(talk, 1)]
    root = dict(cs[0], pullRequestReview={"databaseId": review_id}, originalCommit={"oid": commit})
    return {"id": tid, "isResolved": resolved, "isOutdated": True, "path": "app.py", "line": None, "originalLine": line,
            "originalStartLine": None, "diffSide": "RIGHT", "resolvedBy": {"login": AUTHOR} if resolved else None,
            "comments": {"nodes": cs[:50]}, "root": {"nodes": [root]},
            "last": {"totalCount": len(cs), "nodes": [cs[-1]]}}


def graphql(nodes: list) -> str:
    return json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": {
        "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}}})


def compare(*hunks: str, status: str = "ahead", parents: int = 1, adds: int = 2, dels: int = 2) -> str:
    return json.dumps({"status": status, "ahead_by": 1, "behind_by": 0 if status == "ahead" else 1, "total_commits": 1,
                       "commits": [{"sha": HEAD, "parents": [{"sha": OLD}] * parents}],
                       "files": [{"filename": "app.py", "status": "modified", "additions": adds, "deletions": dels,
                                  "patch": "\n".join(hunks)}]})


TWO = [thread("T1", 10, [(ME, "c is wrong"), (AUTHOR, "fixed")]),
       thread("T2", 30, [(ME, "the second c too")], resolved=True)]


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class DeltaFetch(unittest.TestCase):
    """One stub workspace for the class; each test fetches into its own --out dir."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="kit-delta-test."))
        (cls.tmp / "bin").mkdir()
        base = cls.tmp / "stub-gh"
        base.write_text(GH_STUB)
        base.chmod(0o755)
        gh = cls.tmp / "bin" / "gh"
        gh.write_text(WRAP)
        gh.chmod(0o755)
        ctx = cls.tmp / "ws" / ".context"
        (ctx / "reference" / "env").mkdir(parents=True)
        (ctx / "reference" / "env" / "config.json").write_text(json.dumps({"github": {"review_bot": "", "sandbox_token_prefix": ""}}))
        cls.state = ctx / "state" / "pr-review"
        cls.state.mkdir(parents=True)
        (cls.tmp / "counters").mkdir()
        (cls.tmp / "t").mkdir()
        cls.config()
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    @classmethod
    def config(cls, **extra):
        (cls.state / "config.json").write_text(json.dumps({"bundle_max_files": 60, "bundle_max_kb": 200, **extra}))

    def env(self, **stub) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")}
        env.update(PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
                   STUB_BASE=str(self.tmp / "stub-gh"), STUB_LOG=str(self.tmp / "gh.log"), STUB_PR_JSON=PR_JSON,
                   STUB_FILES_JSON=json.dumps(FILES), STUB_COUNTERS_DIR=str(self.tmp / "counters"),
                   PR_REVIEW_FETCH_RETRY_DELAY="0", WORKSPACE_GITHUB_LOGIN=ME, TMPDIR=str(self.tmp / "t"))
        env.update(stub)
        return env

    def fetch(self, threads=TWO, reviews=None, cmp=None, events="[]", bundle=True):
        self.__class__.n += 1
        out = self.tmp / f"out{self.n}"
        reviews = [review(1, OLD, marked(OLD))] if reviews is None else reviews
        stub = dict(STUB_GRAPHQL_JSON=graphql(threads), STUB_REVIEWS_JSON=json.dumps(reviews), STUB_EVENTS_JSON=events)
        if cmp is not None:
            stub["STUB_COMPARE_JSON"] = cmp
        args = ["bash", str(FETCH), REPO, PR, "--out", str(out)] + ([] if bundle else ["--no-bundle"])
        r = subprocess.run(args, env=self.env(**stub), capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r, out

    def check(self, out: Path, verdict) -> tuple[int, str, dict]:
        if verdict is not None:
            (out / "delta.json").write_text(json.dumps(verdict))
        r = subprocess.run(["bash", str(FETCH), "--delta-check", str(out)], env=self.env(), capture_output=True, text=True, timeout=60)
        gate = json.loads((out / "delta-gate.json").read_text()) if (out / "delta-gate.json").exists() else {}
        return r.returncode, r.stdout + r.stderr, gate

    @staticmethod
    def verdict(*cites, new=None, head=HEAD) -> dict:
        return {"head": head, "new_findings": [] if new is None else new,
                "findings": [{"thread_id": t, "verdict": v, "hunks": [{"path": "app.py", "hunk": h} for h in hs], "why": "x"}
                             for t, v, hs in cites]}

    # --- DW-1: follow_up writes both files; the other modes write neither ---

    def test_follow_up_writes_delta_patch_and_prior_json(self):
        """DW-1. origin/main writes neither file."""
        r, out = self.fetch(cmp=compare(HUNK1, HUNK2))
        prior = json.loads((out / "prior.json").read_text())
        patch = (out / "delta.patch").read_text()
        self.assertTrue(patch.startswith("--- a/app.py\n+++ b/app.py\n@@ -8,5 +8,5 @@"), patch)
        self.assertEqual(prior["marker_head"], OLD)
        self.assertTrue(prior["eligible"], prior["reasons"])
        t1, t2 = prior["findings"]
        self.assertEqual((t1["thread_id"], t1["is_resolved"], t1["last_reply"]["body"], t1["hunks"]), ("T1", False, "fixed", ["@@ -8,5 +8,5 @@"]))
        self.assertEqual((t2["resolved_by"], t2["is_outdated"], t2["anchored_lines_changed"]), (AUTHOR, True, True))
        self.assertIn("delta: eligible for the delta-runner - 2 earlier findings", r.stdout)
        log = (self.tmp / "gh.log").read_text()
        self.assertIn(f"compare/{OLD}...{HEAD}", log)

    def test_full_and_replies_only_and_follow_up_without_findings_write_neither_file(self):
        for name, reviews, threads in (("full", [], TWO), ("replies_only", [review(1, HEAD, marked(HEAD))], TWO),
                                       ("follow_up, no finding of ours", None, [thread("T9", 3, [(AUTHOR, "a note")])])):
            with self.subTest(name):
                r, out = self.fetch(threads=threads, reviews=reviews, cmp=compare(HUNK1, HUNK2))
                self.assertFalse((out / "prior.json").exists())
                self.assertFalse((out / "delta.patch").exists())
                self.assertNotIn("delta:", r.stdout)

    # --- DW-5: a thread of 51 comments ---

    def test_a_thread_of_51_comments_names_the_51st_author_last_and_the_opener_root(self):
        """DW-5. origin/main reads the first 50 comments only (and writes no prior.json)."""
        talk = [(ME, "opening finding")] + [(AUTHOR if i % 2 == 0 else "someone", f"reply {i}") for i in range(1, 50)] + [(AUTHOR, "the 51st")]
        self.assertEqual(len(talk), 51)
        r, out = self.fetch(threads=[thread("T1", 10, talk)], cmp=compare(HUNK1))
        f = json.loads((out / "prior.json").read_text())["findings"][0]
        self.assertEqual((f["root_author"], f["last_author"], f["n_comments"]), (ME, AUTHOR, 51))
        self.assertEqual(f["last_reply"]["body"], "the 51st")
        th = json.loads((out / "threads.json").read_text())[0]
        self.assertEqual((th["root_author"], th["last_author"], th["n_comments"], th["last_comment"]["body"]), (ME, AUTHOR, 51, "the 51st"))
        self.assertIn("last:comments(last:1)", (self.tmp / "gh.log").read_text())

    # --- DW-2: all addressed, a hunk cited for each: the gate passes ---

    def test_all_addressed_with_a_hunk_citation_for_each_passes_the_gate(self):
        """DW-2. origin/main has no --delta-check (usage error, exit 2)."""
        r, out = self.fetch(cmp=compare(HUNK1, HUNK2))
        rc, text, gate = self.check(out, self.verdict(("T1", "addressed", ["@@ -8,5 +8,5 @@"]), ("T2", "addressed", ["@@ -28,5 +28,5 @@"])))
        self.assertEqual(rc, 0, text)
        self.assertTrue(gate["ok"])
        self.assertEqual([(a["thread_id"], a["hunks"]) for a in gate["addressed"]], [("T1", ["@@ -8,5 +8,5 @@"]), ("T2", ["@@ -28,5 +28,5 @@"])])
        self.assertEqual(json.loads((out / "triage.json").read_text()), [])
        sheet = json.loads((out / "sheet.json").read_text())
        self.assertEqual((sheet["head"], sheet["recommend"], sheet["settled_unreadable"]), (HEAD, "COMMENT", []))
        rows = json.loads((out / "replies.draft.json").read_text())["threads"]
        self.assertEqual([x["thread_id"] for x in rows], ["T1"])  # T2 is resolved by the author: no reply
        self.assertFalse((out / "request.draft.json").exists())

    # --- DW-3: one unaddressed finding goes to the full runner ---

    def test_one_unaddressed_finding_goes_to_the_full_runner(self):
        """DW-3. The delta changes T1's lines only: prior.json closes the path, and a verdict that calls T2 addressed is refused."""
        r, out = self.fetch(cmp=compare(HUNK1, adds=1, dels=1))
        prior = json.loads((out / "prior.json").read_text())
        self.assertFalse(prior["eligible"])
        self.assertIn("finding 2 (app.py:30): no change at its lines in the delta", prior["reasons"])
        self.assertIn("delta: full runner - finding 2", r.stdout)
        rc, text, gate = self.check(out, self.verdict(("T1", "addressed", ["@@ -8,5 +8,5 @@"]), ("T2", "addressed", ["@@ -8,5 +8,5 @@"])))
        self.assertEqual(rc, 3, text)
        self.assertFalse(gate["ok"])
        self.assertIn("delta: full runner", text)
        self.assertFalse((out / "sheet.json").exists())

    def test_a_doubtful_verdict_goes_to_the_full_runner(self):
        """Every way the verdict can fail the gate; each run starts from the same fetched bundle."""
        _, out = self.fetch(cmp=compare(HUNK1, HUNK2))
        good = [("T1", "addressed", ["@@ -8,5 +8,5 @@"]), ("T2", "addressed", ["@@ -28,5 +28,5 @@"])]
        cases = {
            "no citation": self.verdict(good[0], ("T2", "addressed", [])),
            "a hunk not in delta.patch": self.verdict(good[0], ("T2", "addressed", ["@@ -40,5 +40,5 @@"])),
            "a hunk that misses the lines": self.verdict(good[0], ("T2", "addressed", ["@@ -8,5 +8,5 @@"])),
            "a finding left out": self.verdict(good[0]),
            "an outstanding verdict": self.verdict(good[0], ("T2", "outstanding", ["@@ -28,5 +28,5 @@"])),
            "a new finding": self.verdict(*good, new=[{"path": "app.py", "line": 9, "finding": "x"}]),
            "another head": self.verdict(*good, head=OLD),
        }
        for name, v in cases.items():
            with self.subTest(name):
                rc, text, gate = self.check(out, v)
                self.assertEqual(rc, 3, text)
                self.assertFalse(gate["ok"], gate)
        with self.subTest("a delta.patch changed after the fetch"):
            p = out / "delta.patch"
            p.write_text(p.read_text().replace("+C", "+D", 1))
            rc, text, _ = self.check(out, self.verdict(*good))
            self.assertEqual(rc, 3, text)
            self.assertIn("delta.patch is not the one the fetch wrote", text + (out / "delta-gate.json").read_text())
        with self.subTest("no delta.json"):
            (out / "delta.json").unlink()
            rc, text, _ = self.check(out, None)
            self.assertEqual(rc, 3, text)
        with self.subTest("usage"):
            r = subprocess.run(["bash", str(FETCH), "--delta-check", str(out / "nope")], env=self.env(), capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_an_uncited_delta_hunk_goes_to_the_full_runner(self):
        """Code in the delta that no finding asked for is never closed by the cheap path."""
        extra = "@@ -50,5 +50,6 @@\n a\n b\n+new code\n c\n d\n e"
        r, out = self.fetch(cmp=compare(HUNK1, HUNK2, extra, adds=3))
        self.assertTrue(json.loads((out / "prior.json").read_text())["eligible"])
        rc, text, gate = self.check(out, self.verdict(("T1", "addressed", ["@@ -8,5 +8,5 @@"]), ("T2", "addressed", ["@@ -28,5 +28,5 @@"])))
        self.assertEqual(rc, 3, text)
        self.assertIn("no addressed finding cites", " ".join(gate["reasons"]))

    def test_each_fetch_side_doubt_closes_the_delta_path(self):
        """A force-push, a base retarget, a merge commit, a delta over delta_max_lines, a failed compare, no bundle."""
        retarget = json.dumps([{"event": "base_ref_changed", "created_at": "2026-01-03T00:00:00Z"}])
        cases = [("history was rewritten", dict(cmp=compare(HUNK1, HUNK2, status="diverged"))),
                 ("base was changed", dict(cmp=compare(HUNK1, HUNK2), events=retarget)),
                 ("a merge commit", dict(cmp=compare(HUNK1, HUNK2, parents=2))),
                 ("could not be read", dict(cmp=None)),
                 ("coverage record is not complete", dict(cmp=compare(HUNK1, HUNK2), bundle=False))]
        for why, kw in cases:
            with self.subTest(why):
                _, out = self.fetch(**kw)
                prior = json.loads((out / "prior.json").read_text())
                self.assertFalse(prior["eligible"])
                self.assertTrue(any(why in x for x in prior["reasons"]), prior["reasons"])
        self.config(delta_max_lines=3)
        try:
            _, out = self.fetch(cmp=compare(HUNK1, HUNK2))
            self.assertTrue(any("over delta_max_lines=3" in x for x in json.loads((out / "prior.json").read_text())["reasons"]))
        finally:
            self.config()

    def test_a_bad_delta_max_lines_is_exit_2(self):
        self.config(delta_max_lines="200")
        try:
            r = subprocess.run(["bash", str(FETCH), REPO, PR, "--out", str(self.tmp / "bad")], env=self.env(), capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("delta_max_lines", r.stderr)
        finally:
            self.config()


if __name__ == "__main__":
    unittest.main()
