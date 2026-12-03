"""A retried submit or reply never posts twice (#801): submit-review.sh and reply-threads.sh against a stub `gh`
on PATH (a temp dir) — no network. Stdlib unittest.

Exits of submit-review.sh (header table) and their tests here: 5 and 6 and 7 below; 2/3/4/8 are covered in
test_pr_review_scripts.py and test_pr_review_auto_comment.py. Exits of reply-threads.sh: 2 (already replied,
resolve refused), 5 (second submit), 4 (confirm) below; 3 and the lint 2 in test_pr_review_scripts.py."""
from __future__ import annotations
import json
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

# STUB_DIR/reviews.json is the "GitHub" store. STUB_POST: stored_fail (store, then exit 1), fail (exit 1, store nothing),
# ok (store, answer). STUB_LIST: ok | fail (the reviews list call exits 1). Thread state: STUB_DIR/threads.json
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
    *) printf '{"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":false},"nodes":%s}}}}}\n' "$(cat "$STUB_DIR/threads.json")"; exit 0;;
  esac
fi
path=""; method=""
while [ $# -gt 0 ]; do case "$1" in -X) method=$2; shift 2;; --paginate) shift;; -H|-f|-F|--input) shift 2;; *) [ -z "$path" ] && path=$1; shift;; esac; done
case "$path" in
  repos/*/pulls/*/reviews)
    [ "$method" = POST ] || { echo "stub gh: unexpected non-POST on $path" >&2; exit 9; }
    payload=$(cat)
    [ "$STUB_POST" = fail ] && { echo "client side failure" >&2; exit 1; }
    n=$(( $(jq length "$STUB_DIR/reviews.json") + 100 ))
    jq --argjson n "$n" --argjson p "$payload" --arg me "$ME" --arg now "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
      '. + [{id:$n, state:"COMMENTED", html_url:("https://example.test/r/" + ($n|tostring)), user:{login:$me}, commit_id:$p.commit_id, body:$p.body, submitted_at:$now}]' \
      "$STUB_DIR/reviews.json" > "$STUB_DIR/reviews.tmp" && mv "$STUB_DIR/reviews.tmp" "$STUB_DIR/reviews.json"
    [ "$STUB_POST" = stored_fail ] && { echo "operation timed out" >&2; exit 1; }
    jq -c 'last' "$STUB_DIR/reviews.json"; exit 0 ;;
  */pulls/*/reviews\?per_page=100)
    [ "${STUB_LIST:-ok}" = fail ] && { echo "list failed" >&2; exit 1; }
    [ -n "${STUB_HIDE_REVIEWS:-}" ] && { echo '[]'; exit 0; }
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
        return subprocess.run(["bash", str(SUBMIT), mode, "--repo", REPO, "--pr", PR, "--head", HEAD, "--request", req, *extra],
                              env=self.env(), capture_output=True, text=True, timeout=60)

    def digest(self, req: str) -> str:
        r = self.run_submit("preview", req)
        self.assertEqual(r.returncode, 0, r.stderr)
        return next(x.split()[1] for x in r.stdout.splitlines() if x.startswith("digest: "))

    def posts(self) -> int:
        return sum(1 for x in self.gh_lines() if "-X POST" in x and "/reviews" in x)

    def test_dw1_a_post_that_stored_the_review_then_failed_is_reported_submitted_and_a_retry_posts_nothing(self):
        self.env_extra["STUB_POST"] = "stored_fail"
        req = self.request(self.REQ)
        d = self.digest(req)
        r = self.run_submit("submit", req, "--confirm", d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("status: submitted", r.stdout)
        self.assertIn("review 100", r.stdout)
        self.assertEqual(self.posts(), 1)
        self.assertTrue((self.state / ".submitted" / d).is_dir(), "the lock must stay")
        rows = self.ledger()
        self.assertEqual([x["status"] for x in rows], ["reviewed"])
        self.assertEqual(rows[0]["review_id"], 100)
        again = self.run_submit("submit", req, "--confirm", d)
        self.assertEqual(again.returncode, 5, again.stdout + again.stderr)
        self.assertIn("review 100", again.stderr)  # exit 5 names the stored review
        self.assertEqual(self.posts(), 1, "the retry must post nothing")

    def test_a_failed_post_that_stored_nothing_frees_the_lock_and_exits_6(self):
        self.env_extra["STUB_POST"] = "fail"
        req = self.request(self.REQ)
        d = self.digest(req)
        r = self.run_submit("submit", req, "--confirm", d)
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)
        self.assertFalse((self.state / ".submitted" / d).exists())
        self.assertEqual(self.ledger(), [])
        self.env_extra["STUB_POST"] = "ok"   # a corrected retry is allowed
        ok = self.run_submit("submit", req, "--confirm", d)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

    def test_a_review_with_another_body_does_not_count_as_the_one_that_landed(self):
        (self.stub / "reviews.json").write_text(json.dumps([{
            "id": 7, "state": "COMMENTED", "user": {"login": ME}, "commit_id": HEAD, "body": "something else",
            "submitted_at": "2999-01-01T00:00:00Z"}]))
        self.env_extra["STUB_POST"] = "fail"
        req = self.request(self.REQ)
        r = self.run_submit("submit", req, "--confirm", self.digest(req))
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)

    def test_an_older_identical_review_is_not_taken_for_this_run(self):
        # same login, head and body, but submitted before this run began: a second, deliberate review stays allowed
        r0 = self.request(self.REQ)
        prev = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD, "--request", r0],
                              env=self.env(), capture_output=True, text=True, timeout=60).stdout
        body = prev.split("-- body --\n")[1].split("\n-- end body --")[0]
        (self.stub / "reviews.json").write_text(json.dumps([{
            "id": 7, "state": "COMMENTED", "user": {"login": ME}, "commit_id": HEAD, "body": body,
            "submitted_at": "2000-01-01T00:00:00Z"}]))
        self.env_extra["STUB_POST"] = "fail"
        r = self.run_submit("submit", r0, "--confirm", self.digest(r0))
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)

    def test_dw2_exit_7_leaves_an_uncertain_ledger_row(self):
        # the POST answers with an id, but the review is not listed yet
        self.env_extra["STUB_HIDE_REVIEWS"] = "1"
        req = self.request(self.REQ)
        d = self.digest(req)
        r = self.run_submit("submit", req, "--confirm", d)
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)
        self.assertIn("uncertain", r.stdout)
        rows = self.ledger()
        self.assertEqual([x["status"] for x in rows], ["uncertain"])
        self.assertEqual(rows[0]["review_id"], 100)
        self.assertEqual(rows[0]["head"], HEAD)
        self.assertTrue((self.state / ".submitted" / d).is_dir(), "the lock stays on an uncertain run")
        self.assertEqual(self.run_submit("submit", req, "--confirm", d).returncode, 5)

    def test_a_failed_post_and_a_failed_list_is_exit_7_with_an_uncertain_row_and_the_lock_kept(self):
        self.env_extra["STUB_POST"] = "stored_fail"
        req = self.request(self.REQ)
        d = self.digest(req)
        self.env_extra["STUB_LIST"] = "fail"
        r = self.run_submit("submit", req, "--confirm", d)
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)
        self.assertEqual([x["status"] for x in self.ledger()], ["uncertain"])
        self.assertTrue((self.state / ".submitted" / d).is_dir())
        self.assertEqual(self.posts(), 1)

    def test_the_header_names_exits_5_6_and_7(self):
        head = "\n".join(SUBMIT.read_text().splitlines()[:30])
        for needle in ("5 this digest was already submitted", "6 the POST failed", "7 uncertain", "`uncertain`"):
            self.assertIn(needle, head)


class ReplyRetry(RetryBase):
    def thread(self, tid="PRRT_one", root=ME, last="alice", n=2, recent=None, resolved=False):
        recent = recent if recent is not None else [{"author": {"login": last}, "body": "x"}]
        return {"id": tid, "isResolved": resolved, "path": "a.py", "line": 3,
                "root": {"nodes": [{"author": {"login": root}}]}, "last": {"nodes": [{"author": {"login": last}}]},
                "recent": {"totalCount": n, "nodes": recent}}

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
        self.set_threads(self.thread(last=ME))
        item = {"thread_id": "PRRT_one", "body": "Thanks, see the new commit."}
        r = self.run_reply("preview", self.request({"replies": [item]}))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("already replied", r.stdout)
        ok = self.run_reply("preview", self.request({"replies": [{**item, "again": True}]}))
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

    def test_a_recent_comment_of_ours_with_the_same_body_is_refused_though_someone_commented_after(self):
        rec = [{"author": {"login": ME}, "body": "Fixed in the next commit.\n"}, {"author": {"login": "bob"}, "body": "ok"}]
        self.set_threads(self.thread(last="bob", recent=rec))
        r = self.run_reply("preview", self.request({"replies": [{"thread_id": "PRRT_one", "body": "Fixed in the next commit."}]}))
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("already replied", r.stdout)
        other = self.run_reply("preview", self.request({"replies": [{"thread_id": "PRRT_one", "body": "A different answer."}]}))
        self.assertEqual(other.returncode, 0, other.stdout)

    def test_dw4_resolve_in_a_51_comment_thread_follows_the_last_comment_not_the_first_50(self):
        self.set_threads(self.thread(root=ME, last="bob", n=51))
        item = {"thread_id": "PRRT_one", "body": "Done.", "resolve": True}
        r = self.run_reply("preview", self.request({"replies": [item]}))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("third party", r.stdout)
        self.set_threads(self.thread(root=ME, last=ME, n=51))
        ok = self.run_reply("preview", self.request({"replies": [{**item, "again": True}]}))
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("root=tester last=tester", ok.stdout)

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
        # the reply landed: live state changes (last comment is now ours) but the digest must not move
        self.set_threads(self.thread("PRRT_one", last=ME, n=3), self.thread("PRRT_two"))
        again = self.run_reply("submit", req, "--confirm", d)
        self.assertEqual(again.returncode, 2, again.stdout)   # the plan refuses "already replied" before the lock
        self.assertIn("already replied", again.stdout)
        self.set_threads(self.thread("PRRT_one"), self.thread("PRRT_two"))   # a third party answered last: same digest, lock refuses
        self.assertEqual(self.run_reply("submit", req, "--confirm", d).returncode, 5)
        self.assertEqual(self.replies(), ["REPLY PRRT_one", "REPLY PRRT_two"])

    def test_the_digest_ignores_live_thread_state(self):
        self.set_threads(self.thread("PRRT_one", last="alice"))
        req = self.request({"replies": [{"thread_id": "PRRT_one", "body": "One.", "again": True}]})
        d1 = self.digest(req)
        self.set_threads(self.thread("PRRT_one", last=ME, n=9))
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
        head = "\n".join(REPLY.read_text().splitlines()[:16])
        for needle in ("5 this exact batch was already submitted", "already replied", '"again": true'):
            self.assertIn(needle, head)


if __name__ == "__main__":
    unittest.main()
