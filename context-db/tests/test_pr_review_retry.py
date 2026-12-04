"""A retried submit or reply never posts twice (#801): submit-review.sh and reply-threads.sh against a stub `gh`
on PATH (a temp dir) — no network. Stdlib unittest.

Exits of submit-review.sh (header table) and their tests here: 5 and 6 and 7 below; 2/3/4/8 are covered in
test_pr_review_scripts.py and test_pr_review_auto_comment.py. Exits of reply-threads.sh: 2 (already replied,
resolve refused), 5 (second submit), 4 (confirm) below; 3 and the lint 2 in test_pr_review_scripts.py."""
from __future__ import annotations
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SUBMIT = KIT / "skills" / "pr-review" / "scripts" / "submit-review.sh"
REPLY = KIT / "skills" / "pr-review" / "scripts" / "reply-threads.sh"
REPO = "acme/widgets"
PR = "9"
HEAD = "a" * 40
BASE = "b" * 40
ME = "tester"

# STUB_DIR/reviews.json is the "GitHub" store. STUB_POST: stored_fail (store, then exit 1 with no HTTP status, like a timeout),
# fail (exit 1, nothing stored, no HTTP status), reject422 (HTTP 422, nothing stored), ok (store, answer). STUB_LIST: ok | fail
# (every list call exits 1) | failafter (list calls fail once a POST happened). STUB_LAG=N: the first N list calls after a POST do
# not show the stored review. STUB_HIDE_REVIEWS: the list is always empty. STUB_CRLF: stored bodies come back with CRLF line ends.
# STUB_SUBMITTED_AT: the stored review's submitted_at (a skewed clock). Thread state: STUB_DIR/threads.json, one object per thread
# with a full `comments` list [{author, body}]; the GraphQL answer slices it by the first:N / last:N the query text asks for
# (an alias the query does not ask for is absent from the answer).
GH_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
[ "$1" = api ] || { echo "stub gh: unexpected call: $*" >&2; exit 9; }
shift
if [ "$1" = graphql ]; then
  shift; q=""; t=""
  while [ $# -gt 0 ]; do case "$1" in -f) case "$2" in query=*) q=${2#query=};; esac; shift 2;; -F) case "$2" in t=*) t=${2#t=};; esac; shift 2;; *) shift;; esac; done
  case "$q" in
    *addPullRequestReviewThreadReply*) echo "REPLY $t" >> "$STUB_DIR/replies.log"
      [ "${STUB_REPLY_FAIL:-}" = "$t" ] && { echo boom >&2; exit 1; }
      echo '{"data":{"addPullRequestReviewThreadReply":{"comment":{"databaseId":1,"url":"https://example.test/c"}}}}'; exit 0;;
    *resolveReviewThread*) echo "RESOLVE $t" >> "$STUB_DIR/replies.log"; echo '{"data":{}}'; exit 0;;
    *) nodes=$(jq -c --arg q "$q" 'def sl($a): . as $t | ($q | capture("\\b" + $a + ":comments\\((?<d>first|last):(?<n>[0-9]+)\\)")?) as $c
         | if $c == null then null else ($c.n | tonumber) as $n | {totalCount: ($t.comments | length),
             nodes: ((if $c.d == "first" then $t.comments[:$n] else $t.comments[-$n:] end) | map({author: {login: .author}, body: .body}))} end;
         map({id, isResolved, path, line, root: sl("root"), last: sl("last"), recent: sl("recent")})' "$STUB_DIR/threads.json")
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
    [ "$STUB_POST" = reject422 ] && { echo "gh: Unprocessable Entity (HTTP 422)" >&2; echo '{"message":"Unprocessable Entity"}'; exit 1; }
    n=$(( $(jq length "$STUB_DIR/reviews.json") + 100 ))
    jq --argjson n "$n" --argjson p "$payload" --arg me "$ME" --arg now "${STUB_SUBMITTED_AT:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}" --arg crlf "${STUB_CRLF:-}" \
      '. + [{id:$n, state:"COMMENTED", html_url:("https://example.test/r/" + ($n|tostring)), user:{login:$me}, commit_id:$p.commit_id, body:($p.body | if $crlf != "" then gsub("\n"; "\r\n") else . end), submitted_at:$now}]' \
      "$STUB_DIR/reviews.json" > "$STUB_DIR/reviews.tmp" && mv "$STUB_DIR/reviews.tmp" "$STUB_DIR/reviews.json"
    echo "${STUB_LAG:-0}" > "$STUB_DIR/lag"
    [ "$STUB_POST" = stored_fail ] && { echo "operation timed out" >&2; exit 1; }
    jq -c 'last' "$STUB_DIR/reviews.json"; exit 0 ;;
  */pulls/*/reviews\?per_page=100)
    [ "${STUB_LIST:-ok}" = fail ] && { echo "list failed" >&2; exit 1; }
    [ "${STUB_LIST:-ok}" = failafter ] && [ -f "$STUB_DIR/lag" ] && { echo "list failed" >&2; exit 1; }
    [ -n "${STUB_HIDE_REVIEWS:-}" ] && { echo '[]'; exit 0; }
    if [ -f "$STUB_DIR/lag" ] && [ "$(cat "$STUB_DIR/lag")" -gt 0 ]; then
      echo $(( $(cat "$STUB_DIR/lag") - 1 )) > "$STUB_DIR/lag"; jq 'map(select(.id < 100))' "$STUB_DIR/reviews.json"; exit 0
    fi
    cat "$STUB_DIR/reviews.json"; exit 0 ;;
  */pulls/*/comments\?per_page=100) echo '[]'; exit 0 ;;
  */pulls/*/files\?per_page=100) echo '[]'; exit 0 ;;
  */pulls/*) printf '{"head":{"sha":"%s"},"base":{"sha":"%s"},"state":"open","user":{"login":"alice"}}\n' "$HEAD" "$BASE"; exit 0 ;;
  *) echo "stub gh: unhandled api path: $path" >&2; exit 9 ;;
esac
"""


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class RetryBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-prreview-retry-test."))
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
        self.waits = "0 0 0"

    def env(self) -> dict:
        import os
        e = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")}
        e.update({"PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
                  "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"), "WORKSPACE_GITHUB_LOGIN": ME,
                  "STUB_LOG": str(self.log), "STUB_DIR": str(self.stub), "ME": ME, "HEAD": HEAD, "BASE": BASE,
                  "STUB_POST": "ok", **self.env_extra})
        e.pop("XDG_RUNTIME_DIR", None)
        return e

    def request(self, payload: dict) -> str:
        p = self.tmp / "req.json"
        p.write_text(json.dumps(payload))
        return str(p)

    def ledger(self) -> list[dict]:
        f = self.state / "ledger.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines() if x.strip()] if f.exists() else []

    def gh_lines(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []


class SubmitRetry(RetryBase):
    REQ = {"event": "COMMENT", "body": "Checked: the retry path.", "comments": []}

    def run_submit(self, mode: str, req: str, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(SUBMIT), mode, "--repo", REPO, "--pr", PR, "--head", HEAD, "--request", req, "--list-waits", self.waits, *extra],
                              env=self.env(), capture_output=True, text=True, timeout=60)

    def digest(self, req: str) -> str:
        r = self.run_submit("preview", req)
        self.assertEqual(r.returncode, 0, r.stderr)
        return next(x.split()[1] for x in r.stdout.splitlines() if x.startswith("digest: "))

    def posts(self) -> int:
        return sum(1 for x in self.gh_lines() if "-X POST" in x and "/reviews" in x)

    def stored(self) -> int:
        return len(json.loads((self.stub / "reviews.json").read_text()))

    def lock(self, d: str) -> Path:
        return self.state / ".submitted" / d

    def submit_once(self, **env):
        self.env_extra.update(env)
        req = self.request(self.REQ)
        d = self.digest(req)
        return req, d, self.run_submit("submit", req, "--confirm", d)

    def test_dw1_a_post_that_stored_the_review_then_failed_is_reported_submitted_and_a_retry_posts_nothing(self):
        req, d, r = self.submit_once(STUB_POST="stored_fail")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("status: submitted", r.stdout)
        self.assertIn("review 100", r.stdout)
        self.assertEqual(self.posts(), 1)
        self.assertTrue(self.lock(d).is_dir(), "the lock must stay")
        rows = self.ledger()
        self.assertEqual([x["status"] for x in rows], ["reviewed"])
        self.assertEqual(rows[0]["review_id"], 100)
        again = self.run_submit("submit", req, "--confirm", d)
        self.assertEqual(again.returncode, 5, again.stdout + again.stderr)
        self.assertIn("review 100", again.stderr)  # exit 5 names the stored review
        self.assertEqual(self.posts(), 1, "the retry must post nothing")

    def test_the_reviews_list_lagging_once_after_a_stored_post_still_posts_one_copy(self):
        req, d, r = self.submit_once(STUB_POST="stored_fail", STUB_LAG="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("status: submitted", r.stdout)
        self.assertTrue(self.lock(d).is_dir())
        self.assertEqual(self.run_submit("submit", req, "--confirm", d).returncode, 5)
        self.assertEqual((self.posts(), self.stored()), (1, 1))

    def test_a_post_rejected_with_422_exits_6_frees_the_lock_and_the_retry_posts_once(self):
        req, d, r = self.submit_once(STUB_POST="reject422")
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)
        self.assertFalse(self.lock(d).exists())
        rows = self.ledger()   # a clear rejection leaves one post_failed row (#840), which blocks no retry
        self.assertEqual([x["status"] for x in rows], ["post_failed"])
        self.assertEqual((rows[0]["repo"], rows[0]["pr"], rows[0]["head"]), (REPO, int(PR), HEAD))
        self.env_extra["STUB_POST"] = "ok"
        ok = self.run_submit("submit", req, "--confirm", d)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertEqual((self.posts(), self.stored()), (2, 1))   # two attempts, one stored review
        self.assertTrue(self.lock(d).is_dir())

    def test_a_list_that_never_shows_the_review_is_exit_7_with_the_lock_kept_and_the_retry_posts_nothing(self):
        req, d, r = self.submit_once(STUB_POST="stored_fail", STUB_HIDE_REVIEWS="1")
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)
        self.assertIn("uncertain", r.stdout)
        self.assertEqual([x["status"] for x in self.ledger()], ["uncertain"])
        self.assertTrue(self.lock(d).is_dir())
        again = self.run_submit("submit", req, "--confirm", d)
        self.assertEqual(again.returncode, 5, again.stdout + again.stderr)   # exit 5 at once, never a POST
        self.assertEqual((self.posts(), self.stored()), (1, 1))

    def test_a_timeout_and_a_list_that_fails_afterwards_is_exit_7_lock_kept(self):
        req, d, r = self.submit_once(STUB_POST="stored_fail", STUB_LIST="failafter")
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)
        self.assertEqual([x["status"] for x in self.ledger()], ["uncertain"])
        self.assertTrue(self.lock(d).is_dir())
        self.assertEqual(self.posts(), 1)

    def test_a_failed_list_before_the_post_is_exit_10_and_nothing_is_posted(self):
        req, d, r = self.submit_once(STUB_LIST="fail")
        self.assertEqual(r.returncode, 10, r.stdout + r.stderr)   # a failed GitHub read has its own code (#840)
        self.assertEqual(self.posts(), 0)
        self.assertFalse(self.lock(d).exists())

    def test_a_post_that_failed_with_no_http_status_and_stored_nothing_is_exit_7_not_6(self):
        req, d, r = self.submit_once(STUB_POST="fail")
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)
        self.assertTrue(self.lock(d).is_dir(), "no clear rejection: the lock stays")
        self.assertEqual(self.run_submit("submit", req, "--confirm", d).returncode, 5)
        self.assertEqual(self.posts(), 1)

    def test_a_skewed_clock_cannot_hide_the_stored_review(self):
        # no clock is compared: a review stamped years before this run still counts when its id is new
        req, d, r = self.submit_once(STUB_POST="stored_fail", STUB_SUBMITTED_AT="2000-01-01T00:00:00Z")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.run_submit("submit", req, "--confirm", d).returncode, 5)
        self.assertEqual(self.posts(), 1)

    def test_a_stored_body_that_comes_back_with_crlf_still_matches(self):
        req, d, r = self.submit_once(STUB_POST="stored_fail", STUB_CRLF="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.posts(), 1)

    def test_an_older_identical_review_is_not_taken_for_this_run(self):
        # same login, head and body, but already listed before the POST: a second, deliberate review stays allowed
        r0 = self.request(self.REQ)
        prev = self.run_submit("preview", r0).stdout
        section = prev.split("-- body --\n")[1].split("\n-- end body --")[0]
        # the preview prints the body indented six spaces: strip exactly that, then pin it to the request's own body
        lines = section.split("\n")
        self.assertTrue(all(l.startswith("      ") for l in lines), section)
        body = "\n".join(l[6:] for l in lines)
        self.assertTrue(body.startswith(self.REQ["body"] + "\n\n<!-- pr-review:v1 "), body)
        self.assertEqual(json.loads(Path(r0).read_text())["body"], self.REQ["body"])
        (self.stub / "reviews.json").write_text(json.dumps([{
            "id": 7, "state": "COMMENTED", "user": {"login": ME}, "commit_id": HEAD, "body": body,
            "submitted_at": "2999-01-01T00:00:00Z"}]))
        self.env_extra["STUB_POST"] = "fail"
        r = self.run_submit("submit", r0, "--confirm", self.digest(r0))
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)   # not matched: uncertain, never "submitted"
        self.assertEqual([x["status"] for x in self.ledger()], ["uncertain"])

    def test_a_review_with_another_body_does_not_count_as_the_one_that_landed(self):
        (self.stub / "reviews.json").write_text(json.dumps([{
            "id": 7, "state": "COMMENTED", "user": {"login": ME}, "commit_id": HEAD, "body": "something else",
            "submitted_at": "2999-01-01T00:00:00Z"}]))
        req, d, r = self.submit_once(STUB_POST="fail")
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)

    def test_dw2_exit_7_leaves_an_uncertain_ledger_row(self):
        # the POST gives no answer (it left, then timed out) and the review is not listed after the backoff reads
        req, d, r = self.submit_once(STUB_POST="stored_fail", STUB_HIDE_REVIEWS="1")
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)
        self.assertIn("uncertain", r.stdout)
        rows = self.ledger()
        self.assertEqual([x["status"] for x in rows], ["uncertain"])
        self.assertEqual((rows[0]["repo"], rows[0]["pr"], rows[0]["head"]), (REPO, int(PR), HEAD))
        self.assertTrue(self.lock(d).is_dir(), "the lock stays on an uncertain run")
        self.assertEqual(self.run_submit("submit", req, "--confirm", d).returncode, 5)
        self.assertEqual(self.posts(), 1)
    # A POST that answered with a review id but is not listed yet writes the normal row (#845):
    # test_pr_review_post_exits.Submit.test_a_verify_read_that_misses_the_review_exits_7_with_the_row_already_written.

    def test_a_bad_wait_list_exits_2(self):
        for bad in ("2 x 8", "-1", "", "1.5"):
            self.waits = bad
            req = self.request(self.REQ)
            r = self.run_submit("preview", req)
            self.assertEqual(r.returncode, 2, (bad, r.stdout, r.stderr))
            self.assertIn("--list-waits", r.stderr)

    def test_the_header_names_the_exits_and_what_the_unattended_caller_does(self):
        head = re.sub(r"\s*\n#\s*", " ", "\n".join(SUBMIT.read_text().splitlines()[:32]))
        for needle in ("5 this digest was already submitted", "6 the server rejected", "7 uncertain", "`uncertain`",
                       "exit 6 -> the lock is free", "Exit 7 -> hold", 'rm -rf "$PR_REVIEW_HOME/.submitted/<digest>"', "Exit 5 -> stop"):
            self.assertIn(needle, head)


def comments(*pairs):
    return [{"author": a, "body": b} for a, b in pairs]


class ReplyRetry(RetryBase):
    def thread(self, tid="PRRT_one", comms=None, resolved=False):
        comms = comms if comms is not None else comments((ME, "root"), ("alice", "x"))
        return {"id": tid, "isResolved": resolved, "path": "a.py", "line": 3, "comments": comms}

    def set_threads(self, *threads):
        (self.stub / "threads.json").write_text(json.dumps(list(threads)))

    def run_reply(self, mode, req, *extra):
        return subprocess.run(["bash", str(REPLY), mode, "--repo", REPO, "--pr", PR, "--head", HEAD, "--request", req, *extra],
                              env=self.env(), capture_output=True, text=True, timeout=60)

    def digest(self, req):
        r = self.run_reply("preview", req)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return next(x.split()[1] for x in r.stdout.splitlines() if x.startswith("digest: "))

    def replies(self):
        f = self.stub / "replies.log"
        return f.read_text().splitlines() if f.exists() else []

    def test_dw3_a_thread_whose_last_comment_is_ours_is_refused_and_again_passes(self):
        # we opened it, the author answered, we replied: the last comment is our reply
        self.set_threads(self.thread(comms=comments((ME, "root"), ("alice", "q"), (ME, "a"))))
        item = {"thread_id": "PRRT_one", "body": "Thanks, see the new commit."}
        r = self.run_reply("preview", self.request({"replies": [item]}))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("already replied", r.stdout)
        ok = self.run_reply("preview", self.request({"replies": [{**item, "again": True}]}))
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

    def test_a_first_follow_up_on_our_own_unanswered_comment_is_not_already_replied(self):
        self.set_threads(self.thread(comms=comments((ME, "root"))))
        r = self.run_reply("preview", self.request({"replies": [{"thread_id": "PRRT_one", "body": "Fixed, thanks.", "resolve": True}]}))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_thread_id_in_a_replied_ledger_row_of_this_pr_is_already_replied_even_with_one_comment(self):
        self.set_threads(self.thread(comms=comments((ME, "root"))))
        (self.state / "ledger.jsonl").write_text(json.dumps(
            {"repo": REPO, "pr": int(PR), "head": HEAD, "status": "replied", "replies": 1, "threads": ["PRRT_one"]}) + "\n")
        r = self.run_reply("preview", self.request({"replies": [{"thread_id": "PRRT_one", "body": "Fixed, thanks."}]}))
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("already replied", r.stdout)

    def test_a_recent_comment_of_ours_with_the_same_body_is_refused_though_someone_commented_after(self):
        self.set_threads(self.thread(comms=comments((ME, "root"), (ME, "Fixed in the next commit.\n"), ("bob", "ok"))))
        r = self.run_reply("preview", self.request({"replies": [{"thread_id": "PRRT_one", "body": "Fixed in the next commit."}]}))
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("already replied", r.stdout)
        other = self.run_reply("preview", self.request({"replies": [{"thread_id": "PRRT_one", "body": "A different answer."}]}))
        self.assertEqual(other.returncode, 0, other.stdout)

    def test_dw4_resolve_in_a_51_comment_thread_follows_the_last_comment_not_the_first_50(self):
        long_third = comments((ME, "root"), *[("alice", f"c{i}") for i in range(49)], ("bob", "newest"))
        self.assertEqual(len(long_third), 51)
        self.set_threads(self.thread(comms=long_third))
        item = {"thread_id": "PRRT_one", "body": "Done.", "resolve": True}
        r = self.run_reply("preview", self.request({"replies": [item]}))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("third party", r.stdout)
        self.assertIn("last=bob", r.stdout)
        # root and last are ours (one comment, never answered): resolve passes without "again"
        self.set_threads(self.thread(comms=comments((ME, "root"))))
        ok = self.run_reply("preview", self.request({"replies": [item]}))
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("root=tester last=tester", ok.stdout)

    def test_the_query_reads_the_root_and_the_last_comment_separately(self):
        self.set_threads(self.thread())
        self.run_reply("preview", self.request({"replies": [{"thread_id": "PRRT_one", "body": "x"}]}))
        q = "\n".join(self.gh_lines())
        for needle in ("root:comments(first:1)", "last:comments(last:1)", "recent:comments(last:10)"):
            self.assertIn(needle, q)

    def test_dw5_the_replied_row_holds_the_thread_ids_and_a_partial_batch_retry_posts_nothing_twice(self):
        self.set_threads(self.thread("PRRT_one"), self.thread("PRRT_two"))
        self.env_extra["STUB_REPLY_FAIL"] = "PRRT_two"
        req = self.request({"replies": [{"thread_id": "PRRT_one", "body": "One."}, {"thread_id": "PRRT_two", "body": "Two."}]})
        d = self.digest(req)
        r = self.run_reply("submit", req, "--confirm", d)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("partial", r.stdout)
        rows = self.ledger()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "replied")
        self.assertEqual(rows[0]["threads"], ["PRRT_one"])
        self.assertEqual(rows[0]["replies"], 1)
        # the reply landed: live state changes (our reply is now last) but the digest must not move
        landed = self.thread("PRRT_one", comments((ME, "root"), ("alice", "x"), (ME, "One.")))
        self.set_threads(landed, self.thread("PRRT_two"))
        again = self.run_reply("submit", req, "--confirm", d)
        self.assertEqual(again.returncode, 2, again.stdout)   # the plan refuses "already replied" before the lock
        self.assertIn("already replied", again.stdout)
        self.set_threads(self.thread("PRRT_one", comments((ME, "root"), ("alice", "x"), (ME, "One."), ("bob", "hm"))), self.thread("PRRT_two"))
        # a third party spoke last, but a recent comment of ours holds the same body: still refused (same-body check)
        self.assertEqual(self.run_reply("submit", req, "--confirm", d).returncode, 2)
        self.assertEqual(self.replies(), ["REPLY PRRT_one", "REPLY PRRT_two"])

    def test_the_digest_ignores_live_thread_state(self):
        self.set_threads(self.thread("PRRT_one"))
        req = self.request({"replies": [{"thread_id": "PRRT_one", "body": "One.", "again": True}]})
        d1 = self.digest(req)
        self.set_threads(self.thread("PRRT_one", comments((ME, "root"), ("alice", "x"), (ME, "y"), (ME, "z"))))
        self.assertEqual(self.digest(req), d1)

    def test_a_second_submit_of_the_same_batch_exits_5_and_posts_nothing(self):
        self.set_threads(self.thread("PRRT_one"))
        req = self.request({"replies": [{"thread_id": "PRRT_one", "body": "One.", "again": True}]})
        d = self.digest(req)
        self.assertEqual(self.run_reply("submit", req, "--confirm", d).returncode, 0)
        self.assertEqual(self.run_reply("submit", req, "--confirm", d).returncode, 5)
        self.assertEqual(self.replies(), ["REPLY PRRT_one"])

    def test_a_wrong_confirm_exits_4(self):
        self.set_threads(self.thread("PRRT_one"))
        req = self.request({"replies": [{"thread_id": "PRRT_one", "body": "One."}]})
        self.assertEqual(self.run_reply("submit", req, "--confirm", "nope").returncode, 4)

    def test_again_must_be_a_boolean(self):
        self.set_threads(self.thread("PRRT_one"))
        r = self.run_reply("preview", self.request({"replies": [{"thread_id": "PRRT_one", "body": "One.", "again": "yes"}]}))
        self.assertEqual(r.returncode, 2)

    def test_the_header_names_the_exits_and_the_already_replied_rule(self):
        head = re.sub(r"\s*\n#\s*", " ", "\n".join(REPLY.read_text().splitlines()[:16]))
        for needle in ("5 this exact batch was already submitted", "already replied", '"again": true', "only the last 10 are read"):
            self.assertIn(needle, head)

if __name__ == "__main__":
    unittest.main()
