"""The posting scripts' exit codes and the rows they leave behind (#840, #845, the #783 `post_failed` ask).

`submit-review.sh` and `reply-threads.sh` run against a stub `gh` first on PATH in a temp dir (no network), with the
pr-review state dir (and so the ledger) in that temp dir. Each script's header holds the one table of its codes; the
tests here read that table and compare it with the `exit N` values in the code, then drive each code a caller branches
on: 10 a GitHub read failed, 3 the head moved, 1 a failed resolve (partial), 9 posted but the ledger write failed, 7 the
verify read missed a review whose row is already written, 6 a rejected POST that leaves a `post_failed` row.

The `post_failed` status has every reader decided: `row-state.py` (needs you, post failed), `pr-scan.sh` (neither the A
nor the C path, not pending auto work, a row that needs the user), and the docs that list ledger statuses. A person's
`held` row stops the A path as well as the C path. Stdlib unittest."""
from __future__ import annotations
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_pr_scan_auto_comment import (  # noqa: E402
    PY_SHIM, ScanHarness, direct_entry, pr_json)

KIT = Path(__file__).resolve().parents[2]
SCRIPTS = KIT / "skills" / "pr-review" / "scripts"
SUBMIT = SCRIPTS / "submit-review.sh"
REPLY = SCRIPTS / "reply-threads.sh"
ROW_STATE = KIT / "skills" / "pr-scan" / "row-state.py"
REPO = "acme/widgets"
PR = "9"
HEAD = "a" * 40
BASE = "b" * 40
ME = "tester"
ROOT_IGNORES_MODES = hasattr(os, "geteuid") and os.geteuid() == 0

# STUB_DIR/reviews.json is the "GitHub" store. STUB_PR: ok | fail (the PR read exits 1) | moved (another head) | moved_after_post
# is not needed: STUB_PR_FAIL_AFTER=N fails every PR read after the first N. STUB_FILES=fail, STUB_LIST=fail (every review list),
# STUB_HIDE_REVIEWS (the list is always empty), STUB_THREADS=fail, STUB_RESOLVE_FAIL=<thread id>, STUB_POST: ok | fail (no HTTP
# status, nothing stored) | reject422 (HTTP 422, nothing stored; STUB_LONG_ERR makes its stderr 600 characters) | reject
# (HTTP $STUB_REJECT_STATUS with the message $STUB_REJECT_MSG, gh's shape: the message on stderr and in the JSON answer).
GH_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
[ "$1" = api ] || { echo "stub gh: unexpected call: $*" >&2; exit 9; }
shift
if [ "$1" = graphql ]; then
  shift; q=""; t=""
  while [ $# -gt 0 ]; do case "$1" in -f) case "$2" in query=*) q=${2#query=};; esac; shift 2;; -F) case "$2" in t=*) t=${2#t=};; esac; shift 2;; *) shift;; esac; done
  case "$q" in
    *addPullRequestReviewThreadReply*) echo "REPLY $t" >> "$STUB_DIR/replies.log"
      echo '{"data":{"addPullRequestReviewThreadReply":{"comment":{"databaseId":1,"url":"https://example.test/c"}}}}'; exit 0;;
    *resolveReviewThread*) echo "RESOLVE $t" >> "$STUB_DIR/replies.log"
      [ "${STUB_RESOLVE_FAIL:-}" = "$t" ] && { echo "gh: resolve refused (HTTP 403)" >&2; exit 1; }
      echo '{"data":{}}'; exit 0;;
    *) [ "${STUB_THREADS:-ok}" = fail ] && { echo "graphql failed" >&2; exit 1; }
       nodes=$(jq -c 'map({id, isResolved, path, line, root: {nodes: [{author: {login: .comments[0].author}}]},
         last: {nodes: [{author: {login: .comments[-1].author}}]},
         recent: {totalCount: (.comments | length), nodes: (.comments[-10:] | map({author: {login: .author}, body: .body}))}})' "$STUB_DIR/threads.json")
       printf '{"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":false},"nodes":%s}}}}}\n' "$nodes"; exit 0;;
  esac
fi
path=""; method=""
while [ $# -gt 0 ]; do case "$1" in -X) method=$2; shift 2;; --paginate) shift;; -H|-f|-F|--input) shift 2;; *) [ -z "$path" ] && path=$1; shift;; esac; done
case "$path" in
  repos/*/pulls/*/reviews)
    [ "$method" = POST ] || { echo "stub gh: unexpected non-POST on $path" >&2; exit 9; }
    payload=$(cat)
    [ "$STUB_POST" = fail ] && { echo "client side failure" >&2; exit 1; }
    if [ "$STUB_POST" = reject422 ]; then
      if [ -n "${STUB_LONG_ERR:-}" ]; then printf 'x%.0s' $(seq 1 600) >&2; echo >&2; fi
      echo "gh: Unprocessable Entity (HTTP 422)" >&2; echo '{"message":"Unprocessable Entity"}'; exit 1
    fi
    if [ "$STUB_POST" = reject ]; then
      echo "gh: $STUB_REJECT_MSG (HTTP $STUB_REJECT_STATUS)" >&2; jq -nc --arg m "$STUB_REJECT_MSG" '{message: $m}'; exit 1
    fi
    n=$(( $(jq length "$STUB_DIR/reviews.json") + 100 ))
    jq --argjson n "$n" --argjson p "$payload" --arg me "$ME" \
      '. + [{id:$n, state:"COMMENTED", html_url:("https://example.test/r/" + ($n|tostring)), user:{login:$me}, commit_id:$p.commit_id, body:$p.body}]' \
      "$STUB_DIR/reviews.json" > "$STUB_DIR/reviews.tmp" && mv "$STUB_DIR/reviews.tmp" "$STUB_DIR/reviews.json"
    jq -c 'last' "$STUB_DIR/reviews.json"; exit 0 ;;
  */pulls/*/reviews\?per_page=100)
    [ "${STUB_LIST:-ok}" = fail ] && { echo "list failed" >&2; exit 1; }
    [ -n "${STUB_HIDE_REVIEWS:-}" ] && { echo '[]'; exit 0; }
    cat "$STUB_DIR/reviews.json"; exit 0 ;;
  */pulls/*/comments\?per_page=100) echo '[]'; exit 0 ;;
  */pulls/*/files\?per_page=100) [ "${STUB_FILES:-ok}" = fail ] && { echo "HTTP 502" >&2; exit 1; }; echo '[]'; exit 0 ;;
  */pulls/*)
    [ "${STUB_PR:-ok}" = fail ] && { echo "gh: Bad Gateway (HTTP 502)" >&2; exit 1; }
    h=$HEAD; [ "${STUB_PR:-ok}" = moved ] && h=cccccccccccccccccccccccccccccccccccccccc
    printf '{"head":{"sha":"%s"},"base":{"sha":"%s"},"state":"open","user":{"login":"alice"}}\n' "$h" "$BASE"; exit 0 ;;
  *) echo "stub gh: unhandled api path: $path" >&2; exit 9 ;;
esac
"""


def header_codes(script: Path) -> list[int]:
    """The codes of the script's header table: the `#   N text` lines of its leading comment block."""
    codes = []
    for line in script.read_text().splitlines()[1:]:
        if not line.startswith("#"):
            break
        m = re.match(r"#   (\d+) \S", line)
        if m:
            codes.append(int(m.group(1)))
    return codes


def code_exits(script: Path) -> set[int]:
    """Every literal `exit N` in the code (comments left out); an `exit $var` is reported as -1."""
    found: set[int] = set()
    for line in script.read_text().splitlines():
        code = line.split(" # ")[0] if not line.lstrip().startswith("#") else ""
        # an `exit` in statement position (line start, after ; & | { or then/else/do), never the word inside a message
        stmt = r"(?:^\s*|[;&|{]\s*|\b(?:then|else|do)\s+)exit "
        found.update(int(n) for n in re.findall(stmt + r"(\d+)\b", code))
        if re.search(stmt + r"\$", code):
            found.add(-1)
    return found


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class HeaderTable(unittest.TestCase):
    """DW-1: each header lists exactly the codes the script returns, once each, in order."""

    def check(self, script: Path, want: list[int]):
        table = header_codes(script)
        self.assertEqual(table, sorted(set(table)), f"{script.name}: a code listed twice or out of order: {table}")
        self.assertEqual(set(table), code_exits(script), f"{script.name}: header {table} vs code {sorted(code_exits(script))}")
        self.assertEqual(table, want)

    def test_submit_review_header_matches_its_exits(self):
        self.check(SUBMIT, [0, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])

    def test_reply_threads_header_matches_its_exits(self):
        self.check(REPLY, [0, 1, 2, 3, 4, 5, 9, 10])

    def test_post_header_matches_its_exits(self):
        self.check(SCRIPTS / "post.sh", [0, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16])

    def test_the_parsers_see_a_drifted_header(self):
        # the comparison is not vacuous: a code dropped from the header, or an `exit $rc`, shows up
        tmp = Path(tempfile.mkdtemp(prefix="kit-post-exits-hdr.")); self.addCleanup(shutil.rmtree, tmp, True)
        f = tmp / "s.sh"
        f.write_text(SUBMIT.read_text().replace("#   9 posted", "#   posted", 1) + "\nexit $lrc\n")
        self.assertNotIn(9, header_codes(f))
        self.assertIn(9, code_exits(f))
        self.assertIn(-1, code_exits(f))


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-post-exits-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        env_dir = self.tmp / "ws" / ".context" / "reference" / "env"
        env_dir.mkdir(parents=True)
        env_dir.joinpath("config.json").write_text(json.dumps({"github": {"review_bot": "", "sandbox_token_prefix": ""}}))
        self.state = self.tmp / "ws" / ".context" / "state" / "pr-review"
        self.state.mkdir(parents=True)
        self.state.joinpath("config.json").write_text(json.dumps(
            {"footer": "", "submitted_retention_days": 14, "auto_approve": {"mode": "off"}, "auto_comment": {"mode": "off"}}))
        self.stub = self.tmp / "stub"
        self.stub.mkdir()
        (self.stub / "reviews.json").write_text("[]")
        (self.stub / "threads.json").write_text("[]")
        self.log = self.tmp / "gh.log"
        self.env_extra: dict = {}

    def env(self) -> dict:
        e = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME", "XDG_RUNTIME_DIR")}
        e.update({"PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
                  "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"), "WORKSPACE_GITHUB_LOGIN": ME,
                  "STUB_LOG": str(self.log), "STUB_DIR": str(self.stub), "ME": ME, "HEAD": HEAD, "BASE": BASE,
                  "STUB_POST": "ok", **self.env_extra})
        return e

    def request(self, payload: dict) -> str:
        p = self.tmp / "req.json"
        p.write_text(json.dumps(payload))
        return str(p)

    def ledger(self) -> list[dict]:
        f = self.state / "ledger.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines() if x.strip()] if f.is_file() else []

    def posts(self) -> int:
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return sum(1 for x in lines if "-X POST" in x and "/reviews" in x)

    def ledger_unwritable(self):
        """The ledger path is a directory: ledger-append.sh's `>>` fails (exit 4) for every user, root included."""
        (self.state / "ledger.jsonl").mkdir()


class Submit(Base):
    REQ = {"event": "COMMENT", "body": "Checked: the exit codes.", "comments": []}

    def run_submit(self, mode: str, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(SUBMIT), mode, "--repo", REPO, "--pr", PR, "--head", HEAD, "--request",
                               self.request(self.REQ), "--list-waits", "0 0 0", *extra],
                              env=self.env(), capture_output=True, text=True, timeout=60)

    def digest(self) -> str:
        r = self.run_submit("preview")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return next(x.split()[1] for x in r.stdout.splitlines() if x.startswith("digest: "))

    def submit(self, **env) -> subprocess.CompletedProcess:
        d = self.digest()
        self.env_extra.update(env)
        return self.run_submit("submit", "--confirm", d)

    # DW-2
    def test_an_unreadable_pr_exits_10_and_posts_nothing(self):
        self.env_extra["STUB_PR"] = "fail"
        r = self.run_submit("preview")
        self.assertEqual(r.returncode, 10, r.stdout + r.stderr)
        self.assertIn("cannot read", r.stderr)
        self.assertEqual(self.posts(), 0)

    def test_a_moved_head_exits_3_and_posts_nothing(self):
        self.env_extra["STUB_PR"] = "moved"
        r = self.run_submit("preview")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("head moved", r.stderr)
        self.assertEqual(self.posts(), 0)

    def test_an_unreadable_file_list_exits_10(self):
        self.env_extra["STUB_FILES"] = "fail"
        r = self.run_submit("preview")
        self.assertEqual(r.returncode, 10, r.stdout + r.stderr)

    def test_an_unreadable_review_list_before_the_post_exits_10_and_posts_nothing(self):
        r = self.submit(STUB_LIST="fail")
        self.assertEqual(r.returncode, 10, r.stdout + r.stderr)
        self.assertEqual(self.posts(), 0)
        self.assertEqual(self.ledger(), [])

    def test_a_pr_number_that_is_not_a_number_exits_2_before_any_read(self):
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", "9x", "--head", HEAD, "--request",
                            self.request(self.REQ)], env=self.env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertFalse(self.log.exists() and self.log.read_text().strip(), "no gh call before the refusal")

    # DW-5
    def test_an_unwritable_ledger_after_a_post_exits_9_and_says_posted_ledger_write_failed(self):
        self.ledger_unwritable()
        r = self.submit()
        self.assertEqual(r.returncode, 9, r.stdout + r.stderr)
        self.assertIn("posted, ledger write failed", r.stdout)
        self.assertIn('"status":"reviewed"', r.stdout)   # the row to append by hand is printed
        self.assertEqual(self.posts(), 1)
        locks = list((self.state / ".submitted").iterdir())
        self.assertEqual(len(locks), 1, "the lock stays, so a retry never posts again")

    def test_an_unwritable_ledger_on_an_uncertain_post_exits_11_not_9(self):
        # 9 says the review is on GitHub; here nobody knows, so the caller gets its own code (review of #881, W2)
        self.ledger_unwritable()
        r = self.submit(STUB_POST="fail")
        self.assertEqual(r.returncode, 11, r.stdout + r.stderr)
        self.assertIn("uncertain, ledger write failed", r.stdout)
        self.assertIn('"status":"uncertain"', r.stdout)

    # DW-7
    def test_a_post_answered_with_an_id_but_not_listed_yet_exits_0_with_the_row_written_and_the_lock_kept(self):
        # the 2026-12-04 delta: an id is proof the review landed, so this is no exit 7 (whose step releases the lock)
        r = self.submit(STUB_HIDE_REVIEWS="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = self.ledger()
        self.assertEqual([x["status"] for x in rows], ["reviewed"], rows)
        self.assertEqual((rows[0]["review_id"], rows[0]["head"], rows[0]["pr"], rows[0]["repo"]), (100, HEAD, 9, REPO))
        self.assertIn("not listed yet", r.stdout)
        self.assertNotIn("uncertain", r.stdout)
        locks = list((self.state / ".submitted").iterdir())
        self.assertEqual(len(locks), 1, "the lock stays")
        again = self.run_submit("submit", "--confirm", locks[0].name)
        self.assertEqual(again.returncode, 5, again.stdout + again.stderr)
        self.assertEqual(self.posts(), 1, "a second submit posts nothing")

    def test_a_clean_post_writes_one_posted_row_and_exits_0(self):
        r = self.submit()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([x["status"] for x in self.ledger()], ["reviewed"])

    # DW-9
    def test_a_rejected_post_exits_6_with_a_post_failed_row_and_a_corrected_retry_still_posts(self):
        r = self.submit(STUB_POST="reject422")
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)
        rows = self.ledger()
        self.assertEqual([x["status"] for x in rows], ["post_failed"], rows)
        row = rows[0]
        self.assertEqual((row["repo"], row["pr"], row["head"], row["rc"], row["event"]), (REPO, 9, HEAD, 1, "COMMENT"))
        self.assertIn("HTTP 422", row["error"])
        self.assertNotIn("transient", row)
        self.assertFalse((self.state / ".submitted").exists() and any((self.state / ".submitted").iterdir()))
        self.env_extra["STUB_POST"] = "ok"
        again = self.run_submit("submit", "--confirm", self.digest())
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)   # the post_failed row blocks no retry
        self.assertEqual([x["status"] for x in self.ledger()], ["post_failed", "reviewed"])

    def test_the_post_failed_error_holds_the_first_200_characters(self):
        r = self.submit(STUB_POST="reject422", STUB_LONG_ERR="1")
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)
        err = self.ledger()[0]["error"]
        self.assertEqual(len(err), 200)
        self.assertEqual(err, "x" * 200)

    def test_a_rejected_post_with_an_unwritable_ledger_stays_exit_6_and_warns(self):
        self.ledger_unwritable()
        r = self.submit(STUB_POST="reject422")
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)
        self.assertIn("post_failed ledger row above was not written", r.stderr)
        self.assertIn('"status":"post_failed"', r.stdout)   # the row is printed, never swallowed (NIT 9)

    def reject(self, status: str, msg: str) -> subprocess.CompletedProcess:
        return self.submit(STUB_POST="reject", STUB_REJECT_STATUS=status, STUB_REJECT_MSG=msg)

    def test_a_rejection_github_may_lift_exits_10_with_a_transient_row_and_the_lock_free(self):
        for status, msg in (("429", "Too Many Requests"), ("403", "You have exceeded a secondary rate limit"),
                            ("403", "API rate limit exceeded for user"), ("401", "Bad credentials")):
            with self.subTest(status=status, msg=msg):
                if (self.state / "ledger.jsonl").exists():
                    (self.state / "ledger.jsonl").unlink()
                self.env_extra.pop("STUB_POST", None)
                r = self.reject(status, msg)
                self.assertEqual(r.returncode, 10, r.stdout + r.stderr)
                self.assertIn("transient", r.stdout)
                rows = self.ledger()
                self.assertEqual([(x["status"], x.get("transient")) for x in rows], [("post_failed", True)], rows)
                self.assertEqual((rows[0]["repo"], rows[0]["pr"], rows[0]["head"]), (REPO, 9, HEAD))
                sub = self.state / ".submitted"
                self.assertFalse(sub.exists() and any(sub.iterdir()), "the lock is free")

    def test_a_403_that_names_no_rate_limit_stays_exit_6_and_permanent(self):
        r = self.reject("403", "Resource not accessible by integration")
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)
        self.assertEqual([(x["status"], x.get("transient")) for x in self.ledger()], [("post_failed", None)])


class Reply(Base):
    def thread(self, tid: str) -> dict:
        return {"id": tid, "isResolved": False, "path": "a.py", "line": 3,
                "comments": [{"author": ME, "body": "root"}, {"author": "alice", "body": "x"}]}

    def run_reply(self, mode: str, req: dict, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(REPLY), mode, "--repo", REPO, "--pr", PR, "--head", HEAD, "--request",
                               self.request(req), *extra], env=self.env(), capture_output=True, text=True, timeout=60)

    def submit(self, req: dict, **env) -> subprocess.CompletedProcess:
        (self.stub / "threads.json").write_text(json.dumps([self.thread("PRRT_one"), self.thread("PRRT_two")]))
        pre = self.run_reply("preview", req)
        self.assertEqual(pre.returncode, 0, pre.stdout + pre.stderr)
        d = next(x.split()[1] for x in pre.stdout.splitlines() if x.startswith("digest: "))
        self.env_extra.update(env)
        return self.run_reply("submit", req, "--confirm", d)

    ONE = {"replies": [{"thread_id": "PRRT_one", "body": "Fixed.", "resolve": True}]}

    # DW-2
    def test_an_unreadable_pr_exits_10(self):
        self.env_extra["STUB_PR"] = "fail"
        r = self.run_reply("preview", self.ONE)
        self.assertEqual(r.returncode, 10, r.stdout + r.stderr)

    def test_a_moved_head_exits_3(self):
        self.env_extra["STUB_PR"] = "moved"
        r = self.run_reply("preview", self.ONE)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)

    def test_an_unreadable_thread_list_exits_10(self):
        self.env_extra["STUB_THREADS"] = "fail"
        r = self.run_reply("preview", self.ONE)
        self.assertEqual(r.returncode, 10, r.stdout + r.stderr)

    def test_a_ledger_that_cannot_be_read_refuses_before_any_reply(self):
        (self.state / "ledger.jsonl").write_text("not json\n")
        (self.stub / "threads.json").write_text(json.dumps([self.thread("PRRT_one")]))
        r = self.run_reply("preview", self.ONE)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("cannot be read", r.stderr)

    def test_a_ledger_that_turns_unreadable_before_submit_exits_2_and_posts_no_reply(self):
        (self.stub / "threads.json").write_text(json.dumps([self.thread("PRRT_one")]))
        pre = self.run_reply("preview", self.ONE)
        self.assertEqual(pre.returncode, 0, pre.stdout + pre.stderr)
        d = next(x.split()[1] for x in pre.stdout.splitlines() if x.startswith("digest: "))
        (self.state / "ledger.jsonl").write_text("not json\n")
        r = self.run_reply("submit", self.ONE, "--confirm", d)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("cannot be read", r.stderr)
        self.assertFalse((self.stub / "replies.log").exists(), "no reply and no resolve was sent")

    # DW-3
    def test_a_failed_resolve_is_partial_exits_1_and_still_writes_the_replied_row(self):
        r = self.submit(self.ONE, STUB_RESOLVE_FAIL="PRRT_one")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("status: partial", r.stdout)
        self.assertIn("RESOLVE FAILED", r.stdout)
        rows = self.ledger()
        self.assertEqual([x["status"] for x in rows], ["replied"])
        self.assertEqual(rows[0]["threads"], ["PRRT_one"])

    def test_a_clean_batch_exits_0(self):
        r = self.submit(self.ONE)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("status: submitted", r.stdout)

    # DW-6
    @unittest.skipIf(ROOT_IGNORES_MODES, "root ignores file modes")
    def test_an_unwritable_ledger_after_a_reply_exits_9_and_says_posted_ledger_write_failed(self):
        led = self.state / "ledger.jsonl"
        led.write_text("")
        led.chmod(0o444)
        self.addCleanup(led.chmod, 0o644)
        r = self.submit(self.ONE)
        self.assertEqual(r.returncode, 9, r.stdout + r.stderr)
        self.assertIn("posted, ledger write failed", r.stdout)
        self.assertIn('"status":"replied"', r.stdout)
        self.assertTrue(any((self.state / ".submitted").iterdir()), "the lock stays")

    @unittest.skipIf(ROOT_IGNORES_MODES, "root ignores file modes")
    def test_exit_9_wins_over_a_partial_batch(self):
        led = self.state / "ledger.jsonl"
        led.write_text("")
        led.chmod(0o444)
        self.addCleanup(led.chmod, 0o644)
        r = self.submit(self.ONE, STUB_RESOLVE_FAIL="PRRT_one")
        self.assertEqual(r.returncode, 9, r.stdout + r.stderr)
        self.assertIn("status: partial", r.stdout)


class WritesGoThroughLedgerAppend(unittest.TestCase):
    """DW-8: the rows after a POST go through ledger-append.sh; no inline `>> "$LEDGER"` is left after the POST."""

    def test_no_inline_append_after_the_post(self):
        for script, marker in ((SUBMIT, 'gh api -X POST'), (REPLY, 'mrep=')):
            text = script.read_text()
            after = text[text.index(marker):]
            self.assertIn("ledger-append.sh", text)
            self.assertNotIn('>> "$LEDGER"', after, script.name)


ROWS_QUEUE = [{"repo": REPO, "pr": 9, "head": HEAD, "kind": "new", "auto_comment": {"eligible": False}}]


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class RowStatePostFailed(unittest.TestCase):
    def state_of(self, ledger: list[dict]) -> dict:
        tmp = Path(tempfile.mkdtemp(prefix="kit-post-exits-rs.")); self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "q.json").write_text(json.dumps(ROWS_QUEUE))
        (tmp / "l.jsonl").write_text("".join(json.dumps(x) + "\n" for x in ledger))
        r = subprocess.run([sys.executable, str(ROW_STATE), "--queue", str(tmp / "q.json"), "--ledger", str(tmp / "l.jsonl")],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)[0]

    def failed(self, head=HEAD) -> dict:
        return {"repo": REPO, "pr": 9, "head": head, "status": "post_failed", "rc": 1, "error": "HTTP 422", "event": "COMMENT"}

    def test_post_failed_on_this_head_needs_you(self):
        row = self.state_of([self.failed()])
        self.assertEqual((row["state"], row["section"], row["state_label"]),
                         ("post_failed", "Needs you", "needs you (post failed)"))

    def test_a_later_posted_row_on_the_head_wins(self):
        row = self.state_of([self.failed(), {"repo": REPO, "pr": 9, "head": HEAD, "status": "reviewed", "event": "COMMENT"}])
        self.assertNotEqual(row["state"], "post_failed")

    def test_post_failed_on_an_older_head_leaves_the_new_head_new(self):
        row = self.state_of([self.failed("f" * 40)])
        self.assertEqual(row["state"], "new")

    def test_an_unusable_line_with_a_raw_control_byte_is_reported_escaped(self):
        tmp = Path(tempfile.mkdtemp(prefix="kit-post-exits-rs.")); self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "q.json").write_text(json.dumps(ROWS_QUEUE))
        (tmp / "l.jsonl").write_bytes(b'{"repo":"a/b","status":"\x1b[2J**x** [y](http://e.x) `z`"}\n')
        r = subprocess.run([sys.executable, str(ROW_STATE), "--queue", str(tmp / "q.json"), "--ledger", str(tmp / "l.jsonl")],
                           capture_output=True, text=True, timeout=30)
        self.assertNotEqual(r.returncode, 0)
        line = next(x for x in r.stderr.splitlines() if "skipped ledger line 1" in x)
        self.assertNotIn("\x1b", line)
        self.assertTrue(line.endswith('**x** [y](http://e.x) z"}`'), line)

    def transient(self, head=HEAD) -> dict:
        return {**self.failed(head), "transient": True, "error": "HTTP 429"}

    def test_two_transient_rows_block_nothing_and_three_block_the_head(self):
        self.assertEqual(self.state_of([self.transient()] * 2)["state"], "new")
        row = self.state_of([self.transient()] * 3)
        self.assertEqual((row["state"], row["section"]), ("post_failed", "Needs you"))

    def test_three_transient_rows_on_an_older_head_leave_the_new_head_new(self):
        self.assertEqual(self.state_of([self.transient("f" * 40)] * 3)["state"], "new")


class Docs(unittest.TestCase):
    """DW-9: every file that lists ledger statuses names `post_failed`; DW-4: runner.md holds no code table."""

    def test_every_reader_names_post_failed(self):
        for rel in ("skills/pr-scan/row-state.py", "skills/pr-scan/pr-scan.sh", "skills/pr-review/reference/runner.md",
                    "skills/pr-scan/SKILL.md", "skills/pr-review/reference/auto-approve.md",
                    "skills/pr-review/scripts/submit-review.sh"):
            self.assertTrue("post_failed" in (KIT / rel).read_text(), f"{rel} does not name post_failed")

    def test_runner_points_to_the_headers_and_holds_no_code_table(self):
        text = (KIT / "skills" / "pr-review" / "reference" / "runner.md").read_text()
        self.assertNotRegex(text, r"(?m)^\|\s*`?(exit )?\d+`?\s*\|")
        self.assertTrue("submit-review.sh` header" in text and "reply-threads.sh` header" in text,
                        "runner.md points to both script headers for the exit codes")


HEAD_A = "8" * 40
HEAD_B = "9" * 40


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class ScanReadsTheStatuses(ScanHarness, unittest.TestCase):
    """pr-scan.sh: a `post_failed` or `held` head reaches neither unattended path; a row on an older head blocks nothing."""

    def scan(self, status: str, ledger_head: str, head: str, times: int = 1, **extra):
        self.write_config(prios=[1], max_per_tick=2)
        cfg = json.loads(self.state_dir.joinpath("config.json").read_text())
        cfg["auto_approve"] = {"mode": "live", "bot_authors": [], "max_files": 10, "max_lines": 200}
        self.state_dir.joinpath("config.json").write_text(json.dumps(cfg))
        self.write_ledger([{"repo": REPO, "pr": 502, "head": ledger_head, "status": status,
                            "event": "COMMENT", "ts": "2026-01-01T00:00:00Z", **extra}] * times)
        env = self.env(use_py_shim=True, py_shim=PY_SHIM,
                       STUB_DIRECT_JSON=json.dumps([direct_entry(502, "alice", "2026-01-03T00:00:00Z")]),
                       STUB_PR_502_JSON=json.dumps(pr_json(502, "alice", head)), STUB_REVIEWS_502_JSON="[]")
        r = self.run_scan(env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r, self.row(502)

    def test_post_failed_head_is_neither_a_nor_c_nor_pending_and_needs_you(self):
        r, row = self.scan("post_failed", HEAD_A, HEAD_A, rc=1, error="HTTP 422")
        self.assertFalse(row["auto"]["eligible"], row["auto"])
        self.assertIn("post failed on this head", row["auto"]["reasons"])
        self.assertEqual(row["auto_comment"], {"eligible": False, "reason": "post failed"})
        self.assertEqual((row["state"], row["section"], row["ledger"]), ("post_failed", "Needs you", "post_failed"))
        for k in (" auto=0 ", " auto_comment=0 ", " pending_auto=0 "):
            self.assertIn(k, r.stdout)

    def test_post_failed_on_an_older_head_leaves_the_new_head_eligible(self):
        r, row = self.scan("post_failed", HEAD_A, HEAD_B, rc=1, error="HTTP 422")
        self.assertTrue(row["auto"]["eligible"], row["auto"])
        self.assertIn(" auto=1 ", r.stdout)

    def test_three_transient_post_failed_rows_block_a_and_c_and_pending_auto(self):
        r, row = self.scan("post_failed", HEAD_A, HEAD_A, times=3, rc=1, error="HTTP 429", transient=True)
        self.assertFalse(row["auto"]["eligible"], row["auto"])
        self.assertIn("post failed 3 times (transient) on this head", row["auto"]["reasons"])
        self.assertEqual(row["auto_comment"], {"eligible": False, "reason": "post failed 3 times (transient)"})
        self.assertEqual((row["state"], row["section"], row["ledger"]), ("post_failed", "Needs you", "post_failed"))
        for k in (" auto=0 ", " auto_comment=0 ", " pending_auto=0 "):
            self.assertIn(k, r.stdout)

    def test_two_transient_post_failed_rows_leave_the_head_eligible_for_the_next_tick(self):
        r, row = self.scan("post_failed", HEAD_A, HEAD_A, times=2, rc=1, error="HTTP 429", transient=True)
        self.assertTrue(row["auto"]["eligible"], row["auto"])
        self.assertTrue(row["auto_comment"]["eligible"], row["auto_comment"])
        self.assertNotEqual(row["ledger"], "post_failed")
        self.assertNotEqual(row["state"], "post_failed")
        for k in (" auto=1 ", " auto_comment=1 ", " pending_auto=1 "):
            self.assertIn(k, r.stdout)

    def test_three_transient_rows_on_an_older_head_do_not_block_the_new_head(self):
        r, row = self.scan("post_failed", HEAD_A, HEAD_B, times=3, rc=1, error="HTTP 429", transient=True)
        self.assertTrue(row["auto"]["eligible"], row["auto"])
        self.assertTrue(row["auto_comment"]["eligible"], row["auto_comment"])

    def test_a_held_head_is_not_auto_approve_eligible_and_not_counted(self):
        r, row = self.scan("held", HEAD_A, HEAD_A, reason="stop")
        self.assertFalse(row["auto"]["eligible"], row["auto"])
        self.assertIn("held on this head", row["auto"]["reasons"])
        self.assertEqual(row["auto_comment"]["reason"], "held")
        self.assertIn(" auto=0 ", r.stdout)

    def test_a_held_row_on_an_older_head_does_not_block_the_new_head(self):
        r, row = self.scan("held", HEAD_A, HEAD_B, reason="stop")
        self.assertTrue(row["auto"]["eligible"], row["auto"])
        self.assertIn(" auto=1 ", r.stdout)

    def test_need_def_counts_a_post_failed_row_as_one_that_needs_the_user(self):
        # NEED_DEF drives the cut order and hidden_needs; a low-priority row needs the user only through its ledger status
        need = re.search(r"(?m)^NEED_DEF='([^']*)'", (KIT / "skills" / "pr-scan" / "pr-scan.sh").read_text()).group(1)
        rows = [{"kind": "new", "prio": 5, "ledger": s} for s in ("post_failed", "uncertain", "held", "", "reviewed")]
        r = subprocess.run(["jq", "-c", need + " map(need)"], input=json.dumps(rows), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), [True, True, True, False, False])

    def test_row_state_names_the_bad_ledger_lines_in_errors_txt(self):
        self.write_config(prios=[1], max_per_tick=2)
        # valid JSON (pr-scan refuses the whole ledger otherwise) without a head: a raw RTL override, markdown, a code span, 200 more
        hostile = json.dumps({"repo": "a/b", "pr": 1, "status": "\u202e**done** [ok](http://e.x) `tick`" + "y" * 200},
                             ensure_ascii=False)
        self.state_dir.joinpath("ledger.jsonl").write_text(json.dumps({"repo": REPO, "pr": 502, "status": "held"}) + "\n" + hostile + "\n")
        env = self.env(STUB_DIRECT_JSON=json.dumps([direct_entry(502, "alice", "2026-01-03T00:00:00Z")]),
                       STUB_PR_502_JSON=json.dumps(pr_json(502, "alice", HEAD_A)), STUB_REVIEWS_502_JSON="[]")
        r = self.run_scan(env, "--brief")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        errors = (self.tmp / "scanout" / "latest" / "errors.txt").read_text().splitlines()
        self.assertTrue(errors[0].startswith("FAIL row-state"), errors)
        self.assertTrue(any("skipped ledger line 1" in e and "object without head" in e for e in errors), errors)
        self.assertIn("skipped ledger line 1", r.stdout)   # the brief's **Errors** line shows it
        # W5: a hostile unusable line reaches errors.txt and the brief only as an escaped, capped code span
        bad = next(e for e in errors if "skipped ledger line 2" in e)
        for text in (bad, r.stdout):
            self.assertNotIn("\u202e", text)
            self.assertNotIn("`tick`", text)
        span = re.search(r"`([^`]*)`$", bad)
        self.assertTrue(span, bad)
        self.assertLessEqual(len(span.group(1)), 80)
        self.assertIn("**done** [ok](http://e.x)", span.group(1))   # inside the code span, never rendered


if __name__ == "__main__":
    unittest.main()
