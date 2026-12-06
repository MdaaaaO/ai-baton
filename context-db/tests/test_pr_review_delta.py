"""The delta re-review (#785): `fetch-context.sh` writes `delta.patch` and `prior.json` in `follow_up` mode, and
`fetch-context.sh --delta-check` is the script-side gate on the delta-runner's `delta.json`: an all-addressed verdict passes
only when every hunk it cites is a real hunk of the finding's file whose CHANGED lines all sit at that finding's lines (widened
by delta_fix_margin), with a code change on them, every delta hunk is cited, and the fetch's seal of its inputs holds; anything
else goes to the full runner (exit 3). A false "addressed" must never reach the walk as a close-out.

Each fetch runs the script against a stub `gh` (the one of test_pr_review_scripts.py, behind a wrapper that answers the
compare and events reads), no network; PR_REVIEW_HOME, HOME and TMPDIR sit in the class's temp dir. The gate cases build
their bundle by hand (prior.json eligible, sealed like the fetch seals it) and run the real `--delta-check`; the fetch-side
mirror and the property test run the script's own DELTA_PY in-process. Stdlib unittest. Run: make -C context-db test."""
from __future__ import annotations
import contextlib
import hashlib
import io
import json
import os
import random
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


def delta_py() -> dict:
    """the script's own DELTA_PY program, loaded in-process (its __main__ block does not run)"""
    src = FETCH.read_text(encoding="utf-8")
    a = src.index("DELTA_PY=$(cat <<'PY'\n") + len("DELTA_PY=$(cat <<'PY'\n")
    ns = {"__name__": "delta_py"}
    exec(compile(src[a:src.index("\nPY\n)", a)], "DELTA_PY", "exec"), ns)
    return ns


def hunk(a: int, b: int, c: int, d: int, *body: str) -> str:
    return "@@ -%d,%d +%d,%d @@\n%s" % (a, b, c, d, "\n".join(body))


# the review's gate table (finding T1 at app.py:10, delta_fix_margin 10)
FIX = hunk(8, 5, 8, 5, " a", " b", "-c = 1", "+c = 2", " d", " e")
SHAPES = {
    "A the fix at its line": [FIX],
    "B the fix plus an unrelated 150-line hunk, both cited": [
        FIX, hunk(100, 3, 100, 153, " p", *["+new%d = %d" % (i, i) for i in range(150)], " q", " r")],
    "C one hunk: the fix plus 150 added lines": [
        hunk(8, 5, 8, 155, " a", " b", "-c = 1", "+c = 2", *["+n%d = %d" % (i, i) for i in range(150)], " d", " e")],
    "D a comment-only hunk at the finding": [hunk(8, 5, 8, 6, " a", " b", "+# fixed per review", " c", " d", " e")],
    "E a change 3 lines below, its line untouched": [hunk(10, 7, 10, 7, " a", " b", " c", "-d = 1", "+d = 2", " e", " f", " g")],
    "I its file deleted": [hunk(1, 20, 0, 0, *["-l%d = %d" % (i, i) for i in range(20)])],
    "W a whitespace-only rewrite of its line": [hunk(8, 5, 8, 5, " a", " b", "-c = 1", "+c  =  1", " d", " e")],
}


def hk(a: int, *body: str) -> str:
    """a hunk at old (and new) line a whose counts come from its body"""
    return hunk(a, sum(x[:1] in " -" for x in body), a, sum(x[:1] in " +" for x in body), *body)


# the code-change rule ON the finding's own lines (fix round 2, the verifier's G1 and G2): finding T1 at app.py:10, margin 10,
# one hunk cited for it; the exit the gate must give
OWN = {
    "G1 a re-indent of its line and a code change at line 15, one hunk": (3, [hk(8, " a", " b", "-c = 1", "+c  =  1", " d", " e", " f", " g", "-h = 1", "+h = 2", " i")]),
    "G2 only the trailing comment of its line changes": (3, [hk(8, " a", " b", "-c = 1  # old", "+c = 1  # new", " d", " e")]),
    "G2 plus a code change at line 15, one hunk": (3, [hk(8, " a", " b", "-c = 1  # old", "+c = 1  # new", " d", " e", " f", " g", "-h = 1", "+h = 2", " i")]),
    "a comment marker inside a string literal (cannot tell)": (3, [hk(8, " a", " b", '-c = "x # a"', '+c = "x # b"', " d", " e")]),
    "its line moved to line 15 and a change at 16": (3, [hk(8, " a", " b", "-c = 1", " d", " e", " f", " g", "+c = 1", "-h = 1", "+h = 2", " i")]),
    "a real change on its line and a far change in the same hunk beyond the margin": (
        3, [hk(8, " a", " b", "-c = 1", "+c = 2", *[" k%d" % i for i in range(11, 25)], "-z = 1", "+z = 2", " y")]),
    # fix round 4: '1' leaves line 10 but the file's added lines still hold one '1' (line 11's), so it cannot be told: strict
    "strict: a real change on its line whose old token stays in the file's added lines": (3, [hk(8, " a", " b", "-c = 1", "-d = 1  # old", "+c = 2", "+d = 1  # new", " e")]),
    "insertion only: a code line right after its line": (0, [hk(8, " a", " b", " c = 1", "+guard(c)", " d", " e")]),
    "deletion only: its line removed": (0, [hk(8, " a", " b", "-c = 1", " d", " e")]),
    # fix round 3: the verifier's G3 (exit 0 at f49c4e3, where `edits` paired '-c' with '+k'), and the multiset rule's edges
    "G3a a line moved to just before its line plus a re-indent of its line": (3, [hk(7, "-k = 9", " a", " b", "-c = 1", "+k = 9", "+c  = 1", " d")]),
    "G3b the same move, its line untouched": (3, [hk(7, "-k = 9", " a", " b", "+k = 9", " c = 1", " d")]),
    "G3c the same move plus a trailing-comment edit of its line": (3, [hk(7, "-k = 9", " a", " b", "-c = 1  # old", "+k = 9", "+c = 1  # new", " d")]),
    "its line moved 8 lines down, nothing else changed": (3, [hk(8, " a", " b", "-c = 1", *[" k%d" % i for i in range(11, 19)], "+c = 1", " y")]),
    "two copies of its line removed, one re-added: which one moved cannot be told": (3, [hk(8, " a", " b", "-c = 1", " d", "-c = 1", " e", "+c = 1", " f")]),
    "two different lines swapped (its line and the next)": (3, [hk(8, " a", " b", "-c = 1", "-d = 1", "+d = 1", "+c = 1", " e")]),
    "a real replacement on its line": (0, [hk(8, " a", " b", "-c = 1", "+c = 2", " d", " e")]),
    "a line moved in from line 7 plus a real change of its line": (0, [hk(7, "-k = 9", " a", " b", "-c = 1", "+k = 9", "+c = 2", " d")]),
    "one of two copies removed at its line, the other kept": (0, [hk(8, " a", " b", "-c = 1", " d", " c = 1", " e")]),
    # fix round 4: the verifier's G4 (exit 0 at dbe1e7e, whose rule read whole lines): the unit is the token
    "G4a its line re-wrapped over two lines": (3, [hk(9, " b", "-c = f(x, y)", "+c = f(x,", "+      y)", " d")]),
    "G4b a js call chain split over two lines": (3, [hk(9, " b", "-a.b().c();", "+a.b()", "+  .c();", " d")], "app.js", 10),
    "G4c two lines joined (finding at 10-11)": (3, [hk(9, " b", "-c = f(x,", "-      y)", "+c = f(x, y)", " d")], "app.py", 11),
    "a re-wrap of its line plus a move to another hunk within the margin": (
        3, [hk(9, " b", "-c = f(x, y)", "+c = f(x,", " d"), hk(14, " p", "+      y)", " q")]),
    "a zero-width space inserted in its line": (3, [hk(8, " a", " b", "-c = 1", "+c =\u200b 1", " d", " e")]),
    "strict: a real change on its line whose new tokens are removed elsewhere in the file": (
        3, [hk(8, " a", " b", "-c = 1", "+c = x + 1", " d", " e", " f", " g", "-h = x + 2", "+h = 2", " i")]),
    "a renamed variable on its line": (0, [hk(8, " a", " b", "-c = 1", "+cc = 1", " d", " e")]),
    "an added argument on its line": (0, [hk(9, " b", "-c = f(x)", "+c = f(x, y)", " d")]),
    "a removed call on its line": (0, [hk(9, " b", "-c = f(x)", "+c = x", " d")]),
    # fix round 5: the verifier's read 4 (exit 0 at 87412cf, where only the code part of a line was tokenised and the comment
    # table's idea of code moved with the line breaks): pure re-wraps, now refused by view F (the full text, no comment cut)
    "L1 a js join whose second line starts with '*' (finding at 10-11)": (
        3, [hk(9, " b", "-const y = a", "-  * b;", "+const y = a * b;", " d")], "app.js", 11),
    "L1b a js split whose new line starts with '*'": (3, [hk(9, " b", "-const y = a * b;", "+const y = a", "+  * b;", " d")], "app.js", 10),
    "L2 a sql join of SELECT / * / FROM (finding at 10-12)": (3, [hk(9, " b", "-SELECT", "-  *", "-FROM t", "+SELECT * FROM t", " d")], "q.sql", 12),
    "L3 a js split after a leading block comment": (3, [hk(9, " b", "-/* note */ x = 1;", "+/* note */", "+x = 1;", " d")], "app.js", 10),
    "L4 a py join across a '#' inside a string (finding at 10-11)": (3, [hk(9, " b", '-g("#",', "-  y)", '+g("#", y)', " d")], "app.py", 11),
    "L5 a c join whose second line starts with '*' (finding at 10-11)": (3, [hk(9, " b", "-if (ok)", "-    *p = 3;", "+if (ok) *p = 3;", " d")], "m.c", 11),
    "seed 115: a py split after a '#' inside a string": (3, [hk(9, " b", '-g10("#", y10)', '+g10("#",', "+    y10)", " d")]),
    "seed 230: a js join across '//' inside a string (finding at 10-11)": (
        3, [hk(9, " b", '-g11("http://h",', "-  y11);", '+g11("http://h", y11);', " d")], "app.js", 11),
    "a js split after '/*' inside a string": (3, [hk(9, " b", '-s = "a /* b"; t = 1;', '+s = "a /* b";', "+t = 1;", " d")], "app.js", 10),
    "a re-wrap across a '#' in a string plus a comment-only edit": (3, [hk(9, " b", '-g("#", y)  # old', '+g("#",', "+  y)  # new", " d")]),
    "strict: a real change on a js line that starts with '*' (its code part reads as a comment)": (3, [hk(9, " b", "-  * b;", "+  * c;", " d")], "app.js", 10),
}


TWO = [thread("T1", 10, [(ME, "c is wrong"), (AUTHOR, "fixed")]),
       thread("T2", 30, [(ME, "the second c too")], resolved=True)]


# A no-op `sleep` first on the test's PATH keeps every call and its retry or poll, without the wait (the pattern of
# test_pr_review_voice.py); the shim run that justified it is in the PR body.
def no_wait(bin_dir: Path) -> None:
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "sleep").chmod(0o755)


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
        no_wait(cls.tmp / "bin")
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
                   PR_REVIEW_HOME=str(self.state), HOME=str(self.tmp / "home"),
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
        """Code in the delta that no finding asked for is never closed by the cheap path (the prior step and the gate, both
        driven directly: no fetch run)."""
        extra = "@@ -50,5 +50,6 @@\n a\n b\n+new code\n c\n d\n e"
        prior = self.prior_in_process(compare(HUNK1, HUNK2, extra, adds=3), threads=TWO)
        self.assertFalse(prior["eligible"])
        self.assertIn("delta hunk app.py @@ -50,5 +50,6 @@ changes lines at no single earlier finding", " ".join(prior["reasons"]))
        rc, text, gate = self.check(self.sealed_bundle("uncited", [FIX, extra], cite=[0]), None)
        self.assertEqual(rc, 3, text)
        self.assertIn("no addressed finding cites", " ".join(gate["reasons"]))

    def prior_in_process(self, cmp, events: str = "[]", dmax: int = 200, threads=None) -> dict:
        """the script's own `prior` step over fixture inputs, in-process (no fetch): prior.json as the fetch would write it"""
        ns = delta_py()
        d = self.tmp / "fetchside"
        shutil.rmtree(d, True)
        d.mkdir()
        raw = d / "threads.raw"
        raw.write_text("".join(json.dumps(t) + "\n" for t in (threads or [thread("T1", 10, [(ME, "c is wrong"), (AUTHOR, "fixed")])])))
        (d / "events.json").write_text(events)
        (d / "compare.json").write_text(cmp)
        (d / "manifest.json").write_text("{}")
        inp = {"repo": REPO, "pr": int(PR), "head": HEAD, "marker_head": OLD, "me": ME, "dmax": dmax, "margin": 10, "footer": "",
               "mine": {"id": 1, "body": marked(OLD), "submitted_at": "2026-01-01T00:00:00Z"}, "pr_author": AUTHOR,
               "threads_complete": True, "coverage": {"files_complete": True, "unreadable": []}}
        with contextlib.redirect_stdout(io.StringIO()):
            ns["prior"](str(d), inp, str(raw), "1", "1", str(d), str(d / "seal.json"))
        return json.loads((d / "prior.json").read_text())

    def test_each_fetch_side_doubt_closes_the_delta_path(self):
        """A force-push, a base retarget, a merge commit, a delta over delta_max_lines (the script's own prior step), a failed
        compare and no bundle (two real fetches)."""
        retarget = json.dumps([{"event": "base_ref_changed", "created_at": "2026-01-03T00:00:00Z"}])
        for why, kw in [("not a fast-forward", dict(cmp=compare(HUNK1, HUNK2, status="diverged"), threads=TWO)),
                        ("base was changed", dict(cmp=compare(HUNK1, HUNK2), events=retarget, threads=TWO)),
                        ("a merge commit", dict(cmp=compare(HUNK1, HUNK2, parents=2), threads=TWO)),
                        ("over delta_max_lines=3", dict(cmp=compare(HUNK1, HUNK2), dmax=3, threads=TWO))]:
            with self.subTest(why):
                prior = self.prior_in_process(**kw)
                self.assertFalse(prior["eligible"])
                self.assertTrue(any(why in x for x in prior["reasons"]), prior["reasons"])
        for why, kw in [("could not be read", dict(cmp=None)), ("coverage record is not complete", dict(cmp=compare(HUNK1, HUNK2), bundle=False))]:
            with self.subTest(why):
                _, out = self.fetch(**kw)
                prior = json.loads((out / "prior.json").read_text())
                self.assertFalse(prior["eligible"])
                self.assertTrue(any(why in x for x in prior["reasons"]), prior["reasons"])

    def test_a_bad_delta_max_lines_is_exit_2(self):
        self.config(delta_max_lines="200")
        try:
            r = subprocess.run(["bash", str(FETCH), REPO, PR, "--out", str(self.tmp / "bad")], env=self.env(), capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("delta_max_lines", r.stderr)
        finally:
            self.config()

    def test_a_bad_delta_fix_margin_is_exit_2(self):
        for bad in ("10", -1, 51, 1.5, True):
            with self.subTest(bad=bad):
                self.config(delta_fix_margin=bad)
                try:
                    r = subprocess.run(["bash", str(FETCH), "--delta-check", str(self.tmp)], env=self.env(), capture_output=True, text=True, timeout=60)
                    self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                    self.assertIn("delta_fix_margin", r.stderr)
                finally:
                    self.config()

    # --- B1: the gate lets no unreviewed code through; W1: changed lines, not context; W2: the seal ---

    def sealed_bundle(self, name: str, hunks: list, path: str = "app.py", cite=None, extra: str = "", end: int = 10) -> Path:
        """a bundle as an eligible fetch leaves it (finding T1 at <path>:10, fix_signal true), sealed the way the fetch seals it,
        with a delta.json that calls T1 addressed and cites every hunk (or the hunks at the indexes in `cite`); `extra` is
        appended to delta.patch as is (another file's section, no finding there); `end` is T1's last line"""
        ns = delta_py()
        d = self.tmp / ("gate-" + "".join(c if c.isalnum() else "-" for c in name))
        shutil.rmtree(d, True)
        d.mkdir()
        text = "--- a/%s\n+++ b/%s\n%s\n" % (path, path, "\n".join(hunks)) + extra
        (d / "delta.patch").write_text(text)
        (d / "manifest.json").write_text(json.dumps({"repo": REPO, "pr": int(PR), "head": HEAD, "mode": "follow_up", "me": ME, "humans": [],
                                                     "coverage": {"files_complete": True, "unreadable": []}}))
        (d / "bundle.json").write_text("{}")
        (d / "prior.json").write_text(json.dumps({
            "repo": REPO, "pr": int(PR), "head": HEAD, "pr_author": AUTHOR, "eligible": True, "reasons": [],
            "delta": {"sha256": hashlib.sha256(text.encode()).hexdigest()},
            "findings": [{"n": 1, "thread_id": "T1", "path": path, "original_line": end, "original_start_line": 10, "line": end,
                          "fix_signal": True, "is_resolved": False, "last_author": AUTHOR}]}))
        (d / "delta.json").write_text(json.dumps({"head": HEAD, "new_findings": [], "findings": [
            {"thread_id": "T1", "verdict": "addressed", "why": "x",
             "hunks": [{"path": path, "hunk": h.split("\n")[0]} for i, h in enumerate(hunks) if cite is None or i in cite]}]}))
        (d / "request.draft.json").write_text("{}")
        seal = Path(ns["seal_path"](str(self.state), REPO, int(PR)))
        seal.parent.mkdir(exist_ok=True)
        seal.write_text(json.dumps(ns["sealed"](str(d), REPO, int(PR), HEAD)))
        return d

    def test_the_gate_refuses_a_delta_that_holds_code_no_finding_is_at(self):
        """The review's cases B, C, D, E and I (and a whitespace-only rewrite) exit 3 at the gate, from a bundle whose prior.json
        is eligible and sealed: the gate's own rule, not the fetch's, refuses them. The plain fix (A) still exits 0.
        The first version of this gate (2a770bd, the pre-ready review's gate table) passed B, C, D, E and I with exit 0."""
        for name, hunks in SHAPES.items():
            with self.subTest(name):
                d = self.sealed_bundle(name, hunks)
                rc, text, gate = self.check(d, None)
                self.assertEqual(rc, 0 if name.startswith("A ") else 3, text + json.dumps(gate))
                self.assertEqual((d / "request.draft.json").exists(), rc != 0)
        with self.subTest("a file type whose comments the kit cannot tell"):
            rc, text, gate = self.check(self.sealed_bundle("unknown", [FIX], path="app.xyz"), None)
            self.assertEqual(rc, 3, text)
            self.assertIn("cannot tell comments from code", " ".join(gate["reasons"]))

    def test_the_code_change_must_be_on_the_findings_own_lines(self):
        """The verifier's G1 and G2 (both exit 0 at 48e5fc6, whose rewrite test ran over the whole hunk), G3a/G3c (exit 0 at
        f49c4e3, whose `edits` paired a run's '-' and '+' lines in order) and G4a-c (exit 0 at dbe1e7e, whose rule read whole
        lines) and L1-L5 (exit 0 at 87412cf, whose tokens came from each line's code part alone): the code-change rule reads
        only the finding's own lines and counts a TOKEN only when, both in its code part (no trailing comment) and in its full
        text, the finding's removed lines hold it more often than the file's added lines, or its added lines more often than
        the file's removed lines: a moved or re-wrapped line never counts, wherever a comment marker falls. A real replacement,
        insertion or deletion at its lines counts, unless its tokens also occur elsewhere in the file's patch (strict). The gate
        runs in-process."""
        ns = delta_py()
        for name, (want, hunks, *where) in OWN.items():
            path, end = where or ("app.py", 10)
            with self.subTest(name):
                d = self.sealed_bundle(name, hunks, path=path, end=end)
                with contextlib.redirect_stdout(io.StringIO()) as o:
                    rc = ns["check"](str(d), 200, 10, str(self.state))
                gate = json.loads((d / "delta-gate.json").read_text())
                self.assertEqual(rc, want, o.getvalue() + json.dumps(gate))
                if want == 3 and not name.startswith("a real change"):
                    self.assertIn("no code change on its own lines", " ".join(gate["reasons"]))
                pre = ns["prefixes"](path)
                hs = [ns["hunks_of"](h)[0] for h in hunks]
                self.assertEqual(ns["own"](hs, hs, 10, end, pre)[1], want == 0 or name.startswith("a real change"), name)
        with self.subTest("its line moved to a far hunk of the same file: no code change at the finding"):
            hs = [ns["hunks_of"](h)[0] for h in (hk(8, " a", " b", "-c = 1", " d"), hk(40, " p", "+c = 1", " q"))]
            self.assertEqual(ns["own"](hs, hs[:1], 10, 10, ns["prefixes"]("app.py")), (True, False))
        with self.subTest("its line moved to another file: a deletion here, and the other file's hunk needs its own finding"):
            # per FILE: app.py really loses the line (a code change at the finding); the code that lands in lib.py is uncited
            # here, so the gate refuses it unless a finding of lib.py cites it and gets a code change on its own lines
            gone = hk(8, " a", " b", "-c = 1", " d", " e")
            lib = "--- a/lib.py\n+++ b/lib.py\n%s\n" % hk(3, " x", "+c = 1", " y")
            hs = [ns["hunks_of"](gone)[0]]
            self.assertEqual(ns["own"](hs, hs, 10, 10, ns["prefixes"]("app.py")), (True, True))
            d = self.sealed_bundle("cross-file move", [gone], extra=lib)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ns["check"](str(d), 200, 10, str(self.state)), 3)
            self.assertIn("no addressed finding cites (lib.py", " ".join(json.loads((d / "delta-gate.json").read_text())["reasons"]))

    def test_the_fetch_closes_the_same_shapes_before_any_runner(self):
        """The same location rule at fetch time (one helper): prior.json's anchored_lines_changed and fix_signal read changed
        lines, not context; B-I and W are not eligible, A is."""
        for name, hunks in SHAPES.items():
            with self.subTest(name):
                cmp = json.loads(compare(*hunks))
                if name.startswith("I "):
                    cmp["files"][0]["status"] = "removed"
                p = self.prior_in_process(json.dumps(cmp))
                self.assertEqual(p["eligible"], name.startswith("A "), p["reasons"])
                f = p["findings"][0]
                # D: its '+' line follows line 9 (the old line before it), so it is not placed on line 10
                self.assertEqual(f["anchored_lines_changed"], {"D": False, "E": False, "I": None}.get(name[0], True), name)
                # B: T1's own hunk is a fix; the 150-line hunk is the delta's reason (no finding is at it)
                self.assertEqual(f["fix_signal"], name[0] in "AB", f["why"])

    def test_a_rewritten_prior_and_patch_break_the_seal(self):
        """The review's case N: the runner (it can Write in the bundle) drops finding T2 from prior.json and its hunk from
        delta.patch, re-hashes, and writes a one-entry delta.json: the seal outside the bundle refuses it. A missing seal too."""
        ns = delta_py()
        _, out = self.fetch(cmp=compare(HUNK1, HUNK2))
        both = self.verdict(("T1", "addressed", ["@@ -8,5 +8,5 @@"]), ("T2", "addressed", ["@@ -28,5 +28,5 @@"]))
        seal = Path(ns["seal_path"](str(self.state), REPO, int(PR)))
        kept = seal.read_text()
        seal.unlink()
        rc, text, gate = self.check(out, both)
        self.assertEqual(rc, 3, text)
        self.assertIn("seal", " ".join(gate["reasons"]))
        seal.write_text(kept)
        patch = "--- a/app.py\n+++ b/app.py\n%s\n" % HUNK1
        (out / "delta.patch").write_text(patch)
        prior = json.loads((out / "prior.json").read_text())
        prior["findings"] = prior["findings"][:1]
        prior["delta"]["sha256"] = hashlib.sha256(patch.encode()).hexdigest()
        (out / "prior.json").write_text(json.dumps(prior))
        rc, text, gate = self.check(out, self.verdict(("T1", "addressed", ["@@ -8,5 +8,5 @@"])))
        self.assertEqual(rc, 3, text)
        self.assertIn("not what the fetch sealed", " ".join(gate["reasons"]))

    def test_exit_0_means_every_changed_line_sits_at_an_addressed_finding_that_cites_it(self):
        """Property, over 400 generated deltas (seeded): whenever the gate passes, every changed line of delta.patch (a '-' at
        its old line, a '+' at the old line it goes in before) lies within delta_fix_margin of the lines of an addressed finding
        that cites its hunk, and each finding has a changed line on its own lines. The oracle walks the hunks itself."""
        import difflib
        import re
        ns, rng, m = delta_py(), random.Random(785), 10
        root = self.tmp / "prop-root"
        (root / "delta-seal").mkdir(parents=True, exist_ok=True)
        passed = refused = 0
        for case in range(400):
            old = ["v%d = %d" % (i, i) for i in range(1, 301)]
            lines = sorted(rng.sample(range(20, 280), rng.randint(1, 3)))
            edits = [(ln + rng.choice([0, 0, 0, 0, 1, -1, 3, 8, 14]), rng.choice(["replace", "replace", "insert", "comment", "delete", "many", "reindent", "tcomment"]))
                     for ln in lines if rng.random() < 0.95]
            if rng.random() < 0.3:
                edits.append((rng.randint(5, 295), "replace"))
            new = list(old)
            for p, kind in sorted(set(edits), reverse=True):
                if kind == "replace":
                    new[p - 1] = "v%d = changed" % p
                elif kind == "insert":
                    new.insert(p, "w%d = 1" % p)
                elif kind == "comment":
                    new.insert(p - 1, "# note %d" % p)
                elif kind == "delete":
                    del new[p - 1]
                elif kind == "reindent":
                    new[p - 1] = "v%d  =  %d" % (p, p)
                elif kind == "tcomment":
                    new[p - 1] = "v%d = %d  # note" % (p, p)
                else:
                    new[p:p] = ["x%d_%d = 0" % (p, i) for i in range(rng.choice([3, 30]))]
            diff = list(difflib.unified_diff(old, new, lineterm="", n=3))[2:]
            if not diff:
                continue
            hunks, cur = [], []
            for x in diff:
                if x.startswith("@@") and cur:
                    hunks.append("\n".join(cur)); cur = []
                cur.append(x)
            hunks.append("\n".join(cur))
            ctx = self.tmp / "prop" / str(case)
            ctx.mkdir(parents=True, exist_ok=True)
            text = "--- a/app.py\n+++ b/app.py\n%s\n" % "\n".join(hunks)
            (ctx / "delta.patch").write_text(text)
            (ctx / "manifest.json").write_text(json.dumps({"repo": REPO, "pr": case, "head": HEAD, "mode": "follow_up", "me": ME,
                                                           "humans": [], "coverage": {"files_complete": True, "unreadable": []}}))
            (ctx / "bundle.json").write_text("{}")

            def span(h):
                g = re.match(r"@@ -(\d+)(?:,(\d+))? ", h)
                return int(g[1]), int(g[2]) if g[2] is not None else 1
            cites = {}
            for n, ln in enumerate(lines, 1):
                near = [h for h in hunks if span(h)[0] - 15 <= ln <= sum(span(h)) + 15]
                cites["T%d" % n] = hunks if rng.random() < 0.15 else near
            (ctx / "prior.json").write_text(json.dumps({
                "head": HEAD, "pr_author": AUTHOR, "eligible": True, "reasons": [],
                "delta": {"sha256": hashlib.sha256(text.encode()).hexdigest()},
                "findings": [{"n": n, "thread_id": "T%d" % n, "path": "app.py", "original_line": ln, "original_start_line": ln,
                              "line": ln, "fix_signal": True, "is_resolved": True, "last_author": AUTHOR}
                             for n, ln in enumerate(lines, 1)]}))
            (ctx / "delta.json").write_text(json.dumps({"head": HEAD, "new_findings": [], "findings": [
                {"thread_id": t, "verdict": "addressed", "why": "x", "hunks": [{"path": "app.py", "hunk": h.split("\n")[0]} for h in hs]}
                for t, hs in cites.items()]}))
            Path(ns["seal_path"](str(root), REPO, case)).write_text(json.dumps(ns["sealed"](str(ctx), REPO, case, HEAD)))
            with contextlib.redirect_stdout(io.StringIO()):
                rc = ns["check"](str(ctx), 1000, m, str(root))
            if rc != 0:
                refused += 1
                continue
            passed += 1
            on = {t: False for t in cites}
            for h in hunks:
                a, b = span(h)
                o, pos = (a if b else a + 1), []
                for x in h.split("\n")[1:]:
                    if x.startswith("-"):
                        pos.append(("-", o)); o += 1
                    elif x.startswith("+"):
                        pos.append(("+", o))
                    else:
                        o += 1
                for sg, p in pos:
                    near = [(t, ln) for (t, hs), ln in zip(cites.items(), lines) if h in hs and ln - m <= p <= ln + m]
                    self.assertTrue(near, "case %d: changed line %s%d of %s is at no citing finding %s" % (case, sg, p, h.split("\n")[0], lines))
                    for t, ln in near:
                        on[t] = on[t] or ln <= p <= ln + (sg == "+")
            self.assertTrue(all(on.values()), "case %d: a finding with no change on its own line passed: %s" % (case, on))
        # 19 pass since fix round 3 (24 before): a code line inserted just before the finding's line no longer counts
        self.assertGreater(passed, 10, (passed, refused))
        self.assertGreater(refused, 20, (passed, refused))

    def test_exit_0_means_a_code_token_on_each_findings_lines_is_removed_or_added_for_real(self):
        """Property (fix rounds 3 and 4), over 300 generated deltas (seeded, in-process, hand-made bundles with a matching seal,
        no fetch): whenever the gate passes, each finding's own lines hold a code TOKEN that its removed lines hold more often
        than all added lines of the file, or that its added lines hold more often than all removed lines of the file; and a
        file whose removed and added token multisets are equal never passes. The deltas mix real edits with the shapes that
        must not count: moves (also to just before or after the finding's line, and into another file), re-indents,
        trailing-comment edits, comment lines, duplicate lines, re-wraps of a line over two lines and joins of two lines. The
        oracle reads the patch itself: the code part of a line is its text before '#'; a token is a run of ASCII letters, digits
        and '_' or one other non-space character; a '+' line is placed at the old lines its run of changed lines removes, or
        at the old line before it, and is on the finding's lines only when all of its place is."""
        import difflib
        import re
        ns, rng, m = delta_py(), random.Random(7854), 10
        root = self.tmp / "prop4-root"
        (root / "delta-seal").mkdir(parents=True, exist_ok=True)

        def toks(t):
            return re.findall(r"[A-Za-z0-9_]+|[^A-Za-z0-9_ \t]", t.split("#", 1)[0])

        def ftoks(t):
            return re.findall(r"[A-Za-z0-9_]+|[^A-Za-z0-9_ \t]", t)

        def placed(h, toks=toks):
            g = re.match(r"@@ -(\d+)(?:,(\d+))? ", h)
            o = int(g[1]) if g[2] != "0" else int(g[1]) + 1
            out, run = [], None
            for x in h.split("\n")[1:]:
                if x[:1] in ("-", "+"):
                    if run is None:
                        run = [o, []]
                    if x[:1] == "-":
                        out.append(([o], "-", toks(x[1:]))); o += 1
                    else:
                        run[1].append(toks(x[1:]))
                    continue
                if run is not None:
                    out += [(list(range(run[0], o)) or [run[0] - 1], "+", c) for c in run[1]]; run = None
                o += x[:1] in (" ", "")
            if run is not None:
                out += [(list(range(run[0], o)) or [run[0] - 1], "+", c) for c in run[1]]
            return out

        def section(path, old, new):
            diff = list(difflib.unified_diff(old, new, lineterm="", n=3))[2:]
            hunks, cur = [], []
            for x in diff:
                if x.startswith("@@") and cur:
                    hunks.append("\n".join(cur)); cur = []
                cur.append(x)
            return hunks + ["\n".join(cur)] if cur else []

        def bag(lines):
            out = {}
            for ts in lines:
                for t in ts:
                    out[t] = out.get(t, 0) + 1
            return out

        passed = refused = same = 0
        kinds = ["replace", "delete", "insert", "reindent", "tcomment", "comment", "move_before", "move_after", "move_far",
                 "move_file", "swap", "dup_delete", "rewrap", "rewrap", "join", "join"]
        for case in range(300):
            files = {"app.py": ["v%d = f(x, %d)" % (i, i) if i % 3 else ("x = 0" if i % 9 == 0 else "v%d = %d" % (i, i))
                                for i in range(1, 61)],
                     "lib.py": ["w%d = %d" % (i, i) for i in range(1, 31)]}
            new = {k: list(v) for k, v in files.items()}
            spots = sorted(rng.sample(range(8, 52), rng.randint(1, 2)))
            for p in reversed(spots):
                for kind in rng.sample(kinds, rng.choice([1, 1, 2])):
                    a, t = new["app.py"], new["app.py"][p - 1]
                    if kind == "replace":
                        a[p - 1] = "v%d = changed" % p
                    elif kind == "delete":
                        del a[p - 1]
                    elif kind == "insert":
                        a.insert(p, "n%d = 1" % p)
                    elif kind == "reindent":
                        a[p - 1] = "  " + t.replace(" = ", "  =  ")
                    elif kind == "tcomment":
                        a[p - 1] = t + "  # note"
                    elif kind == "comment":
                        a.insert(p - 1, "# note %d" % p)
                    elif kind == "move_before":
                        k = rng.randint(1, 4)
                        a.insert(p - 1, a.pop(p - 1 - k))
                    elif kind == "move_after":
                        a.insert(p + rng.randint(1, 4), a.pop(p - 1))
                    elif kind == "move_far":
                        a.insert(min(len(a), p + rng.choice([6, 9, 20])), a.pop(p - 1))
                    elif kind == "move_file":
                        new["lib.py"].insert(rng.randint(0, 29), a.pop(p - 1))
                    elif kind == "swap" and p < len(a):
                        a[p - 1], a[p] = a[p], a[p - 1]
                    elif kind == "dup_delete":
                        a.insert(p + 2, t)
                        del a[p - 1]
                    elif kind == "rewrap" and " " in t.strip():
                        cut = rng.choice([i for i, ch in enumerate(t) if ch == " "])
                        a[p - 1:p] = [t[:cut], "        " + t[cut + 1:]]
                    elif kind == "join" and p < len(a):
                        a[p - 1:p + 1] = [t + " " + a[p].strip()]
            secs = {k: section(k, files[k], new[k]) for k in files}
            secs = {k: v for k, v in secs.items() if v}
            if not secs:
                continue
            text = "".join("--- a/%s\n+++ b/%s\n%s\n" % (k, k, "\n".join(v)) for k, v in secs.items())
            finds = [("app.py", p, p + (rng.random() < 0.3)) for p in spots]
            if "lib.py" in secs and rng.random() < 0.7:
                first = placed(secs["lib.py"][0])[0][0][0]
                finds += [("lib.py", first, first)] if first >= 1 else []
            ctx = self.tmp / "prop4" / str(case)
            ctx.mkdir(parents=True, exist_ok=True)
            (ctx / "delta.patch").write_text(text)
            (ctx / "manifest.json").write_text(json.dumps({"repo": REPO, "pr": case, "head": HEAD, "mode": "follow_up", "me": ME,
                                                           "humans": [], "coverage": {"files_complete": True, "unreadable": []}}))
            (ctx / "bundle.json").write_text("{}")

            def near(path, lo, hi):
                return [h for h in secs.get(path, []) if any(lo - m <= q <= hi + m for at, _, _ in placed(h) for q in at)]
            cites = {"T%d" % n: (path, lo, hi, near(path, lo, hi)) for n, (path, lo, hi) in enumerate(finds, 1)}
            (ctx / "prior.json").write_text(json.dumps({
                "head": HEAD, "pr_author": AUTHOR, "eligible": True, "reasons": [],
                "delta": {"sha256": hashlib.sha256(text.encode()).hexdigest()},
                "findings": [{"n": n, "thread_id": "T%d" % n, "path": path, "original_line": hi, "original_start_line": lo,
                              "line": hi, "fix_signal": True, "is_resolved": True, "last_author": AUTHOR}
                             for n, (path, lo, hi) in enumerate(finds, 1)]}))
            (ctx / "delta.json").write_text(json.dumps({"head": HEAD, "new_findings": [], "findings": [
                {"thread_id": t, "verdict": "addressed", "why": "x", "hunks": [{"path": path, "hunk": h.split("\n")[0]} for h in hs]}
                for t, (path, lo, hi, hs) in cites.items()]}))
            Path(ns["seal_path"](str(root), REPO, case)).write_text(json.dumps(ns["sealed"](str(ctx), REPO, case, HEAD)))
            with contextlib.redirect_stdout(io.StringIO()):
                rc = ns["check"](str(ctx), 1000, m, str(root))
            every = {k: [x for h in v for x in placed(h)] for k, v in secs.items()}
            rem = {k: bag(ts for _, sg, ts in v if sg == "-") for k, v in every.items()}
            add = {k: bag(ts for _, sg, ts in v if sg == "+") for k, v in every.items()}
            full = {k: [x for h in v for x in placed(h, ftoks)] for k, v in secs.items()}
            if any(bag(ts for _, sg, ts in full[path] if sg == "-") == bag(ts for _, sg, ts in full[path] if sg == "+")
                   for path, _, _ in finds if path in secs):
                self.assertNotEqual(rc, 0, "case %d: a finding's file only rearranges characters, yet exit 0\n%s" % (case, text))
            if any(rem[path] == add[path] for path, _, _ in finds if path in secs):
                same += 1
                self.assertNotEqual(rc, 0, "case %d: a finding's file only rearranges text, yet exit 0\n%s" % (case, text))
            if rc != 0:
                refused += 1
                continue
            passed += 1
            for t, (path, lo, hi, hs) in cites.items():
                on = [(sg, ts) for h in hs for at, sg, ts in placed(h) if all(lo <= q <= hi for q in at)]
                gone, new_ = bag(ts for sg, ts in on if sg == "-"), bag(ts for sg, ts in on if sg == "+")
                real = [k for k, n in gone.items() if n > add[path].get(k, 0)] + [k for k, n in new_.items() if n > rem[path].get(k, 0)]
                self.assertTrue(real, "case %d: %s at %s:%d-%d passed with no real token change on its lines\n%s" % (case, t, path, lo, hi, text))
        self.assertGreater(passed, 20, (passed, refused))
        self.assertGreater(refused, 20, (passed, refused))
        self.assertGreater(same, 10, same)

    def test_exit_0_never_for_a_patch_that_only_rearranges_characters_in_any_language(self):
        """Property (fix round 5, the verifier's read 4: re-wraps that move what the comment table calls code), over 200
        generated deltas (seeded, 50 each in py, js, c and sql, in-process, hand-made sealed bundles, no fetch): a file whose
        patch removes and adds the same FULL-text tokens (no comment cut) never passes, and whenever the gate passes each
        finding's own lines hold a full-text token its removed lines hold more often than all added lines of the file, or its
        added lines more often than all removed lines. The files hold strings with '#', '//', '/*' and '--' in them, lines
        that start with '*', leading block comments and pre-wrapped statements; the ops are splits at a space, joins,
        re-indents, moves, swaps and trailing comments, mixed with real replacements, insertions and deletions."""
        import difflib
        import re
        ns, rng, m = delta_py(), random.Random(7855), 10
        root = self.tmp / "prop5-root"
        (root / "delta-seal").mkdir(parents=True, exist_ok=True)
        langs = {
            "app.py": (["v{i} = f(x, {i})", 'g{i}("#", y{i})', 's{i} = "a // b /* c"', ("h{i}(a,", "    * b)")], "  # note"),
            "app.js": (["const v{i} = f(x, {i});", 'g{i}("http://h", y{i});', ("const y{i} = a", "  * b;"),
                        "/* n{i} */ x{i} = 1;", 'u{i} = "#/*";'], "  // note"),
            "m.c": (["v{i} = f(x, {i});", ("if (ok{i})", "    *p{i} = 3;"), 's{i} = "//x";', "/* c{i} */ w{i} = 2;"], "  /* note */"),
            "q.sql": (["SELECT a{i} FROM t{i};", ("SELECT", "  *", "FROM t{i};"), "WHERE c{i} = '--x' AND d = '/*';",
                       ", b{i} * 2"], "  -- note"),
        }

        def ftoks(t):
            return re.findall(r"[A-Za-z0-9_]+|[^A-Za-z0-9_ \t]", t)

        def placed(h):
            g = re.match(r"@@ -(\d+)(?:,(\d+))? ", h)
            o = int(g[1]) if g[2] != "0" else int(g[1]) + 1
            out, run = [], None
            for x in h.split("\n")[1:] + [" "]:
                if x[:1] in ("-", "+"):
                    run = run or [o, []]
                    if x[:1] == "-":
                        out.append(([o], "-", ftoks(x[1:]))); o += 1
                    else:
                        run[1].append(ftoks(x[1:]))
                    continue
                if run is not None:
                    out += [(list(range(run[0], o)) or [run[0] - 1], "+", c) for c in run[1]]; run = None
                o += x[:1] in (" ", "")
            return out

        def bag(lines):
            out = {}
            for ts in lines:
                for t in ts:
                    out[t] = out.get(t, 0) + 1
            return out

        passed = refused = same = 0
        rear = ["split", "split", "join", "join", "reindent", "move", "swap", "tcomment"]
        for case in range(200):
            path = sorted(langs)[case % 4]
            forms, note = langs[path]
            old, i = [], 1
            while len(old) < 44:
                f = forms[i % len(forms)]
                old += [x.format(i=i) for x in (f if isinstance(f, tuple) else (f,))]
                i += 1
            a = list(old)
            spots = sorted(rng.sample(range(8, 37, 5), rng.randint(1, 2)))
            real = rng.random() < 0.4
            for q in reversed(spots):
                for kind in rng.sample(rear, rng.choice([1, 2])) + ([rng.choice(["replace", "insert", "delete"])] if real else []):
                    t = a[q - 1]
                    if kind == "split" and " " in t.strip():
                        cut = rng.choice([k for k, ch in enumerate(t) if ch == " " and t[:k].strip()])
                        a[q - 1:q] = [t[:cut], "  " + t[cut + 1:]]
                    elif kind == "join" and q < len(a):
                        a[q - 1:q + 1] = [t + " " + a[q].strip()]
                    elif kind == "reindent":
                        a[q - 1] = "  " + t
                    elif kind == "move":
                        a.insert(min(len(a), q + rng.randint(1, 12)), a.pop(q - 1))
                    elif kind == "swap" and q < len(a):
                        a[q - 1], a[q] = a[q], a[q - 1]
                    elif kind == "tcomment":
                        a[q - 1] = t + note
                    elif kind == "replace":
                        a[q - 1] = "z%d = 9;" % q
                    elif kind == "insert":
                        a.insert(q, "n%d = 1;" % q)
                    elif kind == "delete":
                        del a[q - 1]
            diff = list(difflib.unified_diff(old, a, lineterm="", n=3))[2:]
            if not diff:
                continue
            hunks, cur = [], []
            for x in diff:
                if x.startswith("@@") and cur:
                    hunks.append("\n".join(cur)); cur = []
                cur.append(x)
            hunks.append("\n".join(cur))
            text = "--- a/%s\n+++ b/%s\n%s\n" % (path, path, "\n".join(hunks))
            finds = [(q, q + (rng.random() < 0.3)) for q in spots]
            ctx = self.tmp / "prop5" / str(case)
            ctx.mkdir(parents=True, exist_ok=True)
            (ctx / "delta.patch").write_text(text)
            (ctx / "manifest.json").write_text(json.dumps({"repo": REPO, "pr": case, "head": HEAD, "mode": "follow_up", "me": ME,
                                                           "humans": [], "coverage": {"files_complete": True, "unreadable": []}}))
            (ctx / "bundle.json").write_text("{}")
            cites = {"T%d" % n: (lo, hi, [h for h in hunks if any(lo - m <= q <= hi + m for at, _, _ in placed(h) for q in at)])
                     for n, (lo, hi) in enumerate(finds, 1)}
            (ctx / "prior.json").write_text(json.dumps({
                "head": HEAD, "pr_author": AUTHOR, "eligible": True, "reasons": [],
                "delta": {"sha256": hashlib.sha256(text.encode()).hexdigest()},
                "findings": [{"n": n, "thread_id": "T%d" % n, "path": path, "original_line": hi, "original_start_line": lo,
                              "line": hi, "fix_signal": True, "is_resolved": True, "last_author": AUTHOR}
                             for n, (lo, hi) in enumerate(finds, 1)]}))
            (ctx / "delta.json").write_text(json.dumps({"head": HEAD, "new_findings": [], "findings": [
                {"thread_id": t, "verdict": "addressed", "why": "x", "hunks": [{"path": path, "hunk": h.split("\n")[0]} for h in hs]}
                for t, (lo, hi, hs) in cites.items()]}))
            Path(ns["seal_path"](str(root), REPO, case)).write_text(json.dumps(ns["sealed"](str(ctx), REPO, case, HEAD)))
            with contextlib.redirect_stdout(io.StringIO()):
                rc = ns["check"](str(ctx), 1000, m, str(root))
            every = [x for h in hunks for x in placed(h)]
            rem, add = bag(ts for _, sg, ts in every if sg == "-"), bag(ts for _, sg, ts in every if sg == "+")
            if rem == add:
                same += 1
                self.assertNotEqual(rc, 0, "case %d: the patch only rearranges characters, yet exit 0\n%s" % (case, text))
            if rc != 0:
                refused += 1
                continue
            passed += 1
            for t, (lo, hi, hs) in cites.items():
                on = [(sg, ts) for h in hs for at, sg, ts in placed(h) if all(lo <= q <= hi for q in at)]
                gone, new_ = bag(ts for sg, ts in on if sg == "-"), bag(ts for sg, ts in on if sg == "+")
                ok = [k for k, n in gone.items() if n > add.get(k, 0)] + [k for k, n in new_.items() if n > rem.get(k, 0)]
                self.assertTrue(ok, "case %d: %s at %s:%d-%d passed with no full-text token change\n%s" % (case, t, path, lo, hi, text))
        self.assertGreater(passed, 10, (passed, refused, same))
        self.assertGreater(same, 40, (passed, refused, same))

if __name__ == "__main__":
    unittest.main()
