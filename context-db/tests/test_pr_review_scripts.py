"""fetch-context.sh / submit-review.sh / reply-threads.sh against a stub `gh` on PATH — no network. Covers
two fetch-context.sh regressions (#159):
  - a filename word (built from the PR's touched files, fed to the KB-traps grep) carrying a regex
    metacharacter used to be spliced straight into a live awk pattern; an unbalanced one (a filename cut at
    its first "." can easily leave one) made the pattern invalid and awk aborted mid-file, silently dropping
    every KB section after the break — never just the one section the bad word was for.
  - a blob fetch that failed (rate-limited or otherwise) was never retried and never recorded: the file was
    simply absent from head/base with no entry anywhere a caller could discover, indistinguishable from
    "unchanged".
And one submit-review.sh / reply-threads.sh regression (#156): the bare-tracker-key lint used
`kit_profile.py get tracker.kind` to decide whether to run at all — gated on one tracker kind even though the
lint itself keys off the generic `tracker.key_regex` (so a non-Jira tracker with a configured key format got no
lint), and folded ANY nonzero exit from that lookup (a broken store, not just "unset") into "skip the lint",
posting with unlinted keys instead of stopping.
#799: both scripts call the one outbound lint (outbound_lint.py) — secret shapes, attribution lines and the config
footer are refused before any gh read, and a refusal names the rule, the item and the matched text.
Stdlib unittest, no network. Run: make -C .claude/context-db test."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
FETCH = KIT / "skills" / "pr-review" / "scripts" / "fetch-context.sh"
SUBMIT = KIT / "skills" / "pr-review" / "scripts" / "submit-review.sh"
REPLY = KIT / "skills" / "pr-review" / "scripts" / "reply-threads.sh"
REPO = "owner/proj"
PR = "9"
HEAD = "a" * 40
BASE = "b" * 40

PR_JSON = json.dumps({
    "head": {"sha": HEAD, "ref": "feature"}, "base": {"sha": BASE, "ref": "main", "repo": {"default_branch": "main"}},
    "title": "t", "state": "open", "user": {"login": "author"}, "draft": False, "mergeable_state": "clean",
    "additions": 1, "deletions": 0, "changed_files": 1, "html_url": "https://example.test/pr/9", "body": "",
    "labels": [], "requested_reviewers": [], "requested_teams": [], "updated_at": "2026-01-01T00:00:00Z",
})

GH_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
[ "$1" = api ] || { echo "stub gh: unexpected call: $*" >&2; exit 9; }
shift
path=""; accept=""
while [ $# -gt 0 ]; do
  case "$1" in
    -X) shift 2 ;;
    --paginate) shift ;;
    -H) accept=$2; shift 2 ;;
    -f|-F) shift 2 ;;
    --input) shift 2 ;;
    *) [ -z "$path" ] && path=$1; shift ;;
  esac
done
# defaults held in plain variables, never a literal `{...}` inside `${VAR:-...}`: a `}` in a
# parameter expansion's default word is a portability trap some shells mis-scan for the closing brace.
CHECKRUNS_DEFAULT='{"check_runs":[]}'
STATUS_DEFAULT='{"state":"success","total_count":0,"statuses":[]}'
case "$path" in
  graphql) printf '%s\n' "$STUB_GRAPHQL_JSON"; exit 0 ;;
  */pulls/*/files\?per_page=100) printf '%s\n' "$STUB_FILES_JSON"; exit 0 ;;
  */pulls/*/reviews\?per_page=100) printf '%s\n' "${STUB_REVIEWS_JSON:-[]}"; exit 0 ;;
  */pulls/*/comments\?per_page=100) printf '%s\n' "${STUB_REVIEW_COMMENTS_JSON:-[]}"; exit 0 ;;
  */issues/*/comments\?per_page=100) printf '%s\n' "${STUB_ISSUE_COMMENTS_JSON:-[]}"; exit 0 ;;
  */commits/*/check-runs\?per_page=100) printf '%s\n' "${STUB_CHECKRUNS_JSON:-$CHECKRUNS_DEFAULT}"; exit 0 ;;
  */commits/*/status) printf '%s\n' "${STUB_STATUS_JSON:-$STATUS_DEFAULT}"; exit 0 ;;
  */contents/*)
    f="${path#*/contents/}"; f="${f%%\?*}"
    key=$(printf '%s' "$f" | tr -c 'A-Za-z0-9' '_')
    ctr="$STUB_COUNTERS_DIR/$key"
    n=0; [ -f "$ctr" ] && n=$(cat "$ctr"); n=$((n + 1)); echo "$n" > "$ctr"
    case "$f" in
      *gone*) echo "error: simulated 429 rate limit" >&2; exit 1 ;;
      *flaky*) if [ "$n" -lt 3 ]; then echo "error: simulated 429 rate limit" >&2; exit 1; else printf 'flaky-content'; fi ;;
      *) printf 'content-of-%s' "$f" ;;
    esac
    exit 0 ;;
  */pulls/*)
    if [ "$accept" = "Accept: application/vnd.github.diff" ]; then printf '%s' "${STUB_DIFF:-}"
    else printf '%s\n' "$STUB_PR_JSON"; fi
    exit 0 ;;
  *) echo "stub gh: unhandled api path: $path" >&2; exit 9 ;;
esac
"""

EMPTY_THREADS_GRAPHQL = json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": {
    "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}}}}})
MATCHING_THREAD_GRAPHQL = json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": {
    "pageInfo": {"hasNextPage": False, "endCursor": None},
    "nodes": [{"id": "PRRT_x", "isResolved": False, "path": "a.txt", "line": 1,
               "comments": {"nodes": [{"author": {"login": "author"}, "body": "orig"}]}}]}}}}})


# A no-op `sleep` first on the test's PATH keeps every call and its retry or poll, without the wait (the pattern of
# test_pr_review_voice.py); the shim run that justified it is in the PR body.
def no_wait(bin_dir: Path) -> None:
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "sleep").chmod(0o755)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class FetchContextStub(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-fetchctx-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        no_wait(self.tmp / "bin")
        self.env_dir = self.tmp / "ws" / ".context" / "reference" / "env"
        self.env_dir.mkdir(parents=True)
        self.env_dir.joinpath("config.json").write_text(json.dumps(
            {"github": {"review_bot": "", "sandbox_token_prefix": ""}}))
        self.state_dir = self.tmp / "ws" / ".context" / "state" / "pr-review"
        self.state_dir.mkdir(parents=True)
        self.state_dir.joinpath("config.json").write_text(json.dumps(
            {"bundle_max_files": 60, "bundle_max_kb": 200}))
        self.log = self.tmp / "gh.log"
        self.counters = self.tmp / "counters"
        self.counters.mkdir()

    def run_fetch(self, files, kb_content=None, extra_env=None, timeout=60):
        if kb_content is not None:
            kb_dir = self.tmp / "ws" / ".context" / "pr-reviews"
            kb_dir.mkdir(parents=True, exist_ok=True)
            kb_dir.joinpath(f"{REPO.split('/')[-1]}.md").write_text(kb_content)
        env = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")}
        env.update(
            PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            CONTEXT_ROOT=str(self.tmp / "ws" / ".context"),
            STUB_LOG=str(self.log),
            STUB_PR_JSON=PR_JSON,
            STUB_FILES_JSON=json.dumps(files),
            STUB_GRAPHQL_JSON=EMPTY_THREADS_GRAPHQL,
            STUB_COUNTERS_DIR=str(self.counters),
            PR_REVIEW_FETCH_RETRY_DELAY="0", WORKSPACE_GITHUB_LOGIN="tester",
        )
        if extra_env:
            env.update(extra_env)
        out = self.tmp / "out"
        r = subprocess.run(["bash", str(FETCH), REPO, PR, "--out", str(out)],
                            env=env, capture_output=True, text=True, timeout=timeout)
        return r, out

    # --- #505: the runner's sheet is bound to a head — a re-fetch on a new head must not leave the old one
    # beside the new bundle, or the unattended approve gate could read an earlier head's clean sheet ---

    def test_a_new_head_removes_the_stale_runner_sheet(self):
        files = [{"filename": "a.txt", "status": "added", "changes": 1, "additions": 1, "deletions": 0}]
        sheet = ("triage.json", "sheet.json", "traps.json", "ff.json", "impact.json")
        r, out = self.run_fetch(files)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for name in sheet:
            (out / name).write_text("[]")
        r, out = self.run_fetch(files)  # same head: the sheet stays
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(all((out / n).exists() for n in sheet))
        moved = json.loads(PR_JSON)
        moved["head"]["sha"] = "c" * 40
        r, out = self.run_fetch(files, extra_env={"STUB_PR_JSON": json.dumps(moved)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([n for n in sheet if (out / n).exists()], [])
        self.assertIn("removed the stale runner sheet", r.stderr)

    # --- #159: a filename word with regex metacharacters must not break (or silently truncate) the KB grep ---

    def test_kb_traps_matches_a_word_with_unbalanced_regex_metacharacters(self):
        kb = ("## Known traps\nalways kept\n\n"
              "## foo(bar edge cases\nthis section is about a legacy parser\n")
        files = [{"filename": "src/foo(bar.txt", "status": "added", "changes": 1, "additions": 1, "deletions": 0}]
        r, out = self.run_fetch(files, kb_content=kb)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        traps = (out / "kb-traps.md").read_text()
        self.assertIn("Known traps", traps)
        self.assertIn("foo(bar edge cases", traps)
        self.assertIn("legacy parser", traps)

    # --- kb-traps.md keeps every documented trap heading form, and passes the whole KB when none matches ---

    NO_TOUCH = [{"filename": "a.txt", "status": "added", "changes": 1, "additions": 1, "deletions": 0}]
    NOTE = "TRAPS: no traps section, whole KB passed"

    def traps_for(self, kb):
        r, out = self.run_fetch(self.NO_TOUCH, kb_content=kb)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return (out / "kb-traps.md").read_text(), r.stdout

    def test_kb_traps_keeps_each_documented_heading_form(self):
        forms = ["## Known traps", "## Known traps — extras", "## Repo-specific traps", "## Traps",
                 "## traps & machinery facts", "## KNOWN TRAPS", "### Known traps", "### Repo-specific traps",
                 "### TRAPS"]
        for head in forms:
            with self.subTest(heading=head):
                kb = f"# Title\n\n## Machinery facts\nunrelated fact\n\n{head}\n- the trap bullet\n\n## Other\nlater prose\n"
                traps, stdout = self.traps_for(kb)
                self.assertIn("the trap bullet", traps)
                self.assertNotIn("unrelated fact", traps)
                self.assertNotIn("later prose", traps)
                self.assertNotIn(self.NOTE, traps)
                self.assertNotIn(self.NOTE, stdout)

    def test_kb_traps_h3_section_ends_at_next_heading_and_h2_keeps_its_subsections(self):
        kb = ("## Notes\nnote prose\n\n### Repo-specific traps\n- h3 trap\n\n### Other\nh3 other prose\n\n"
              "## Known traps\n- h2 trap\n\n### Detail\nnested detail\n\n## Tail\ntail prose\n")
        traps, _ = self.traps_for(kb)
        for want in ("h3 trap", "h2 trap", "nested detail"):
            self.assertIn(want, traps)
        for unwanted in ("note prose", "h3 other prose", "tail prose"):
            self.assertNotIn(unwanted, traps)

    def test_kb_traps_does_not_keep_a_heading_that_only_contains_traps_inside_a_word(self):
        kb = "# Title\n\n## Known traps\n- real trap\n\n## Trapsheet\nsheet prose\n"
        traps, _ = self.traps_for(kb)
        self.assertIn("real trap", traps)
        self.assertNotIn("sheet prose", traps)

    def test_kb_traps_falls_back_to_the_whole_kb_with_a_note_when_no_traps_heading(self):
        kb = "# Title\n\n## Machinery facts\nfact one\n\n## Conventions\nconvention two\n"
        traps, stdout = self.traps_for(kb)
        self.assertTrue(traps.startswith(self.NOTE), traps)
        self.assertIn("fact one", traps)
        self.assertIn("convention two", traps)
        self.assertIn(self.NOTE, stdout)

    def test_kb_traps_without_a_kb_file_is_empty_and_has_no_note(self):
        traps, stdout = self.traps_for(None)
        self.assertEqual(traps, "")
        self.assertNotIn(self.NOTE, stdout)

    # --- #159: a permanently failing blob fetch must be retried, then recorded — never just absent ---

    def test_flaky_blob_recovers_after_retries_and_gone_blob_is_recorded_skipped(self):
        files = [
            {"filename": "flaky.txt", "status": "added", "changes": 1, "additions": 1, "deletions": 0, "patch": "@@ -0,0 +1 @@\n+x"},
            {"filename": "gone.txt", "status": "added", "changes": 1, "additions": 1, "deletions": 0},
            {"filename": "ok.txt", "status": "added", "changes": 1, "additions": 1, "deletions": 0, "patch": "@@ -0,0 +1 @@\n+x"},
        ]
        r, out = self.run_fetch(files)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((out / "head" / "flaky.txt").read_text(), "flaky-content")
        self.assertEqual((out / "head" / "ok.txt").read_text(), "content-of-ok.txt")
        self.assertFalse((out / "head" / "gone.txt").exists())
        skipped = (out / "skipped.tsv").read_text()
        self.assertIn("gone.txt", skipped)
        self.assertIn("fetch-failed", skipped)
        self.assertEqual(skipped.count("gone.txt"), 1)   # gone.txt has no patch either: the fetch-failed row stays its one row (#843)
        self.assertNotIn("flaky.txt", skipped)  # it recovered — not a skip
        bundle = json.loads((out / "bundle.json").read_text())
        self.assertEqual(bundle["bundle"]["skipped_detail"], str(out / "skipped.tsv"))
        self.assertGreaterEqual(bundle["bundle"]["skipped"], 1)
        self.assertIn("skipped", r.stdout)

    # --- #48: the login is WORKSPACE_GITHUB_LOGIN (via kit_profile.py review-facts), never a config.json key. Unset
    #     it must fail fast naming where to set it, not run with ME="" (every "mine"/"own PR" comparison in the
    #     script would then silently match an empty author field) ---

    def test_unset_login_fails_fast_naming_the_key(self):
        r, out = self.run_fetch([], extra_env={"WORKSPACE_GITHUB_LOGIN": ""})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("login is not set", r.stderr)
        self.assertIn("WORKSPACE_GITHUB_LOGIN", r.stderr)
        self.assertFalse(out.exists())

    def test_a_leftover_login_in_config_is_not_a_source(self):
        # the old key, still in a machine's config.json, neither stands in for the identity nor overrides it
        self.state_dir.joinpath("config.json").write_text(json.dumps(
            {"login": "tester", "bundle_max_files": 60, "bundle_max_kb": 200}))
        r, _ = self.run_fetch([], extra_env={"WORKSPACE_GITHUB_LOGIN": ""})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("WORKSPACE_GITHUB_LOGIN", r.stderr)

    def test_a_config_that_is_not_an_object_fails_fast(self):
        self.state_dir.joinpath("config.json").write_text("[]")
        r, out = self.run_fetch([])
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertFalse(out.exists())

    # --- incomplete review-thread pagination (a `gh api graphql` call that never comes back with data):
    #     the snapshot is still written, flagged in the manifest AND named in errors.txt, so a reader of
    #     either sees that the thread counts are not the whole list. ---

    def test_incomplete_thread_pagination_is_flagged_and_named(self):
        files = [{"filename": "a.txt", "status": "added", "changes": 1, "additions": 1, "deletions": 0}]
        r, out = self.run_fetch(files, extra_env={"STUB_GRAPHQL_JSON": ""})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        manifest = json.loads((out / "manifest.json").read_text())
        self.assertFalse(manifest["threads_complete"])
        self.assertIn("review threads incomplete", (out / "errors.txt").read_text())
        self.assertIn("errors:", r.stdout)

    def test_missing_config_names_the_file_not_the_login(self):
        self.state_dir.joinpath("config.json").unlink()
        r, out = self.run_fetch([])
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("no readable config.json", r.stderr)

    def test_unparsable_config_says_so(self):
        self.state_dir.joinpath("config.json").write_text("{not json")
        r, out = self.run_fetch([])
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("cannot be parsed", r.stderr)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class TrackerKeyLint(unittest.TestCase):
    """#156: submit-review.sh / reply-threads.sh preview, against a real (non-stub) kit_profile.py — the store
    is small and valid, no network is reached before the lint fires (a bad request is refused before step 2)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-trackerlint-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env_dir = self.tmp / "ws" / ".context" / "reference" / "env"
        self.env_dir.mkdir(parents=True)
        self.state_dir = self.tmp / "ws" / ".context" / "state" / "pr-review"
        self.state_dir.mkdir(parents=True)
        self.state_dir.joinpath("config.json").write_text(json.dumps({
            "footer": "", "auto_approve": {"mode": "off"}, "submitted_retention_days": 14,
        }))
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)

    def write_env_config(self, **tracker):
        self.env_dir.joinpath("config.json").write_text(json.dumps({
            "github": {"sandbox_token_prefix": ""}, "tracker": tracker,
        }))

    def base_env(self):
        return {
            **{k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")},
            "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"), "WORKSPACE_GITHUB_LOGIN": "tester",
            "STUB_LOG": str(self.tmp / "gh.log"),
            "STUB_PR_JSON": json.dumps({"head": {"sha": HEAD}, "base": {"sha": BASE}, "state": "open",
                                         "user": {"login": "author"}}),
            "STUB_FILES_JSON": "[]",
            "STUB_GRAPHQL_JSON": EMPTY_THREADS_GRAPHQL,
        }

    def write_request(self, name, payload) -> str:
        p = self.tmp / name
        p.write_text(json.dumps(payload))
        return str(p)

    # --- item 2: the gate must key off tracker.key_regex, not off `kind == "jira"` ---

    def test_submit_review_lints_a_bare_key_on_a_non_jira_tracker(self):
        # a generic (non-Jira) tracker kind whose key format still needs a link — assembled, not a real vendor name
        kind = "".join(["generic", "-tracker"])
        key_regex = "[A-Z]{3,}-[0-9]+"
        self.write_env_config(kind=kind, key_regex=key_regex, url_template="https://tracker.example/{key}")
        req = self.write_request("req.json", {"event": "COMMENT", "body": "see ABC-123 for details", "comments": []})
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", req], env=self.base_env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("bare tracker key", r.stderr)

    def test_reply_threads_lints_a_bare_key_on_a_non_jira_tracker(self):
        kind = "".join(["generic", "-tracker"])
        key_regex = "[A-Z]{3,}-[0-9]+"
        self.write_env_config(kind=kind, key_regex=key_regex, url_template="https://tracker.example/{key}")
        req = self.write_request("req.json", {"replies": [
            {"thread_id": "PRRT_x", "body": "see ABC-123 for details", "resolve": False}]})
        r = subprocess.run(["bash", str(REPLY), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", req], env=self.base_env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("bare tracker key", r.stderr)

    # --- a GitHub tracker auto-links `#123` — the lint must not fire there, no matter what key_regex says ---

    def test_submit_review_does_not_refuse_a_github_hash_reference(self):
        key_regex = r"(?:^|[^\w/])#(\d+)\b"  # matches a bare #123 too — the kind must gate it out on GitHub
        self.write_env_config(kind="github", key_regex=key_regex)
        req = self.write_request("req.json", {"event": "COMMENT", "body": "see #123 for details", "comments": []})
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", req], env=self.base_env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("digest:", r.stdout)

    def test_reply_threads_does_not_refuse_a_github_hash_reference(self):
        key_regex = r"(?:^|[^\w/])#(\d+)\b"
        self.write_env_config(kind="github", key_regex=key_regex)
        req = self.write_request("req.json", {"replies": [
            {"thread_id": "PRRT_x", "body": "see #123 for details", "resolve": False}]})
        env = self.base_env(); env["STUB_GRAPHQL_JSON"] = MATCHING_THREAD_GRAPHQL
        r = subprocess.run(["bash", str(REPLY), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", req], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("digest:", r.stdout)

    # --- item 1: an unreadable lookup (not just "absent") must stop the script, never post unlinted. Since #799 the
    # lookup lives in outbound_lint.py: a key_regex that does not compile is "not checked" (exit 3) ---

    def test_submit_review_stops_when_the_key_regex_does_not_compile(self):
        self.write_env_config(kind="jira", key_regex="([A-Z]{3,}-[0-9]+", url_template="https://tracker.example/{key}")
        req = self.write_request("req.json", {"event": "COMMENT", "body": "see ABC-123 for details", "comments": []})
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", req], env=self.base_env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("digest:", r.stdout)  # never got to a printed preview
        self.assertIn("unreadable", r.stderr)

    def test_reply_threads_stops_when_the_key_regex_does_not_compile(self):
        self.write_env_config(kind="jira", key_regex="([A-Z]{3,}-[0-9]+", url_template="https://tracker.example/{key}")
        req = self.write_request("req.json", {"replies": [
            {"thread_id": "PRRT_x", "body": "see ABC-123 for details", "resolve": False}]})
        r = subprocess.run(["bash", str(REPLY), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", req], env=self.base_env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("digest:", r.stdout)
        self.assertIn("unreadable", r.stderr)

    def test_both_scripts_refuse_a_posix_class_key_regex(self):
        # jq (Oniguruma) reads `[[:upper:]]`; Python's re does not: the lint says "not checked", never a silent pass
        self.write_env_config(kind="jira", key_regex="[[:upper:]]+-[[:digit:]]+", url_template="https://tracker.example/{key}")
        for script, payload in ((SUBMIT, {"event": "COMMENT", "body": "see KEY-123", "comments": []}),
                                (REPLY, {"replies": [{"thread_id": "PRRT_x", "body": "see KEY-123", "resolve": False}]})):
            with self.subTest(script=script.name):
                req = self.write_request("req.json", payload)
                env = self.base_env(); env["STUB_GRAPHQL_JSON"] = MATCHING_THREAD_GRAPHQL
                r = subprocess.run(["bash", str(script), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                                    "--request", req], env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertNotIn("digest:", r.stdout)
                self.assertIn("did not check", r.stderr)

    def _python_shim(self, rc, stderr_msg):
        """A `python3` on PATH that fails every outbound_lint.py call with `rc` and `stderr_msg`, and runs the rest."""
        real = sys.executable
        shim_dir = self.tmp / "pyshim"
        shim_dir.mkdir(exist_ok=True)
        shim = shim_dir / "python3"
        shim.write_text(f"""#!/usr/bin/env bash
if [[ "$*" == *outbound_lint.py* ]]; then
  printf '%s\\n' "{stderr_msg}" >&2
  exit {rc}
fi
exec "{real}" "$@"
""")
        shim.chmod(0o755)
        return shim_dir

    # --- the lint's own exit: 3 (not checked) and an exit 1 WITH stderr (the Python-floor guard, a traceback) are
    # a real failure, never folded into "warnings only" the way an empty-stderr exit 1 is ---

    def test_submit_review_treats_a_lint_that_did_not_check_as_fatal(self):
        req = self.write_request("req.json", {"event": "COMMENT", "body": "fine", "comments": []})
        for rc, msg in ((3, "outbound_lint.py: not checked — tracker config unreadable"),
                        (1, "Traceback (most recent call last):\nSomeError: boom"),
                        (2, "python3: cannot open the lint file"), (0, "FutureWarning: Possible nested set")):
            with self.subTest(rc=rc):
                env = self.base_env(); env["PATH"] = f"{self._python_shim(rc, msg)}{os.pathsep}{env['PATH']}"
                r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                                    "--request", req], env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertNotIn("digest:", r.stdout)
                self.assertIn("did not check", r.stderr)

    def test_reply_threads_treats_a_lint_that_did_not_check_as_fatal(self):
        req = self.write_request("req.json", {"replies": [{"thread_id": "PRRT_x", "body": "fine", "resolve": False}]})
        for rc, msg in ((3, "outbound_lint.py: not checked — tracker config unreadable"),
                        (1, "Traceback (most recent call last):\nSomeError: boom"),
                        (2, "python3: cannot open the lint file"), (0, "FutureWarning: Possible nested set")):
            with self.subTest(rc=rc):
                env = self.base_env(); env["PATH"] = f"{self._python_shim(rc, msg)}{os.pathsep}{env['PATH']}"
                env["STUB_GRAPHQL_JSON"] = MATCHING_THREAD_GRAPHQL
                r = subprocess.run(["bash", str(REPLY), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                                    "--request", req], env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertNotIn("digest:", r.stdout)
                self.assertIn("did not check", r.stderr)

    # --- no env store at all is a documented, graceful state ("kit defaults apply") — never an error. `get`
    # says so with a stderr warning + exit 1; `source` (checked first, no warning) tells the two states apart. ---

    def test_submit_review_runs_without_a_store_skipping_the_lint(self):
        # setUp's env_dir has no config.json under it at all — no store, by construction
        req = self.write_request("req.json", {"event": "COMMENT", "body": "see ABC-123 for details", "comments": []})
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", req], env=self.base_env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("digest:", r.stdout)

    def test_reply_threads_runs_without_a_store_skipping_the_lint(self):
        req = self.write_request("req.json", {"replies": [
            {"thread_id": "PRRT_x", "body": "see ABC-123 for details", "resolve": False}]})
        env = self.base_env(); env["STUB_GRAPHQL_JSON"] = MATCHING_THREAD_GRAPHQL
        r = subprocess.run(["bash", str(REPLY), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", req], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("digest:", r.stdout)

    # --- a store that DOES exist but is broken (unreadable/invalid JSON) is still fatal, no-store or not ---

    def test_submit_review_a_broken_store_is_still_fatal(self):
        self.env_dir.joinpath("config.json").write_text("{not valid json")
        req = self.write_request("req.json", {"event": "COMMENT", "body": "see ABC-123 for details", "comments": []})
        r = subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", req], env=self.base_env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("digest:", r.stdout)

    def test_reply_threads_a_broken_store_is_still_fatal(self):
        self.env_dir.joinpath("config.json").write_text("{not valid json")
        req = self.write_request("req.json", {"replies": [
            {"thread_id": "PRRT_x", "body": "see ABC-123 for details", "resolve": False}]})
        r = subprocess.run(["bash", str(REPLY), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                            "--request", req], env=self.base_env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("digest:", r.stdout)


# assembled at run time, so no token or trailer shape sits in the repo for the leak scans to trip on
TOKEN = "gh" + "p_" + "Q7x" * 12
ATTRIBUTION = "Co-Authored-" + "By: Claude <noreply" + "@anthropic.com>"


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class OutboundLint(unittest.TestCase):
    """#799: both posting scripts call context-db/bin/outbound_lint.py before any gh read — a secret shape and an
    attribution line are refused (the token never printed), the config footer is linted before it is appended, and
    a refusal names the rule, the item (body, comments[i], replies[i], config footer) and the matched text."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-outbound-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state_dir = self.tmp / "ws" / ".context" / "state" / "pr-review"
        self.state_dir.mkdir(parents=True)
        self.write_footer("")
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        self.log = self.tmp / "gh.log"

    def write_footer(self, footer):
        self.state_dir.joinpath("config.json").write_text(json.dumps({
            "footer": footer, "auto_approve": {"mode": "off"}, "submitted_retention_days": 14}))

    def env(self):
        return {
            **{k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")},
            "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"), "WORKSPACE_GITHUB_LOGIN": "tester",
            "STUB_LOG": str(self.log),
            "STUB_PR_JSON": json.dumps({"head": {"sha": HEAD}, "base": {"sha": BASE}, "state": "open",
                                         "user": {"login": "author"}}),
            "STUB_FILES_JSON": json.dumps([{"filename": "a.txt"}]),
            "STUB_GRAPHQL_JSON": MATCHING_THREAD_GRAPHQL,
        }

    def run_script(self, script, payload):
        req = self.tmp / "req.json"
        req.write_text(json.dumps(payload))
        return subprocess.run(["bash", str(script), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                               "--request", str(req)], env=self.env(), capture_output=True, text=True, timeout=30)

    def gh_calls(self):
        return self.log.read_text() if self.log.exists() else ""

    def test_both_scripts_refuse_a_token_and_an_attribution_line_before_any_gh_read(self):
        for text, rule in ((f"use {TOKEN} here", "secret"), (f"done\n\n{ATTRIBUTION}", "attribution")):
            for script, payload in (
                    (SUBMIT, {"event": "COMMENT", "body": text, "comments": []}),
                    (REPLY, {"replies": [{"thread_id": "PRRT_x", "body": text, "resolve": False}]})):
                with self.subTest(script=script.name, rule=rule):
                    self.log.unlink(missing_ok=True)
                    r = self.run_script(script, payload)
                    self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                    self.assertIn(f"block {rule}", r.stderr)
                    self.assertEqual(self.gh_calls(), "")  # refused before any gh read
                    self.assertNotIn(TOKEN, r.stdout + r.stderr)  # the token is never printed
                    if rule == "secret":
                        self.assertIn("GitHub token", r.stderr)  # its kind only

    def test_a_clean_request_still_previews(self):
        for script, payload in ((SUBMIT, {"event": "COMMENT", "body": "see #12", "comments": []}),
                                (REPLY, {"replies": [{"thread_id": "PRRT_x", "body": "fixed in #12", "resolve": False}]})):
            with self.subTest(script=script.name):
                r = self.run_script(script, payload)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("digest:", r.stdout)

    def test_a_config_footer_with_an_attribution_line_is_refused(self):
        self.write_footer(f"thanks\n{ATTRIBUTION}")
        r = self.run_script(SUBMIT, {"event": "COMMENT", "body": "looks right", "comments": []})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("block attribution config footer line 2:", r.stderr)
        self.assertEqual(self.gh_calls(), "")

    def test_a_refusal_names_the_rule_the_index_and_the_matched_text(self):
        store = "." + "context/notes.md"  # assembled: no path-shaped literal in the source
        r = self.run_script(SUBMIT, {"event": "COMMENT", "body": "", "comments": [
            {"path": "a.txt", "line": 1, "body": "fine"},
            {"path": "a.txt", "line": 2, "body": f"first line\nsee {store}"}]})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("block local-path comments[1] line 2: .context/", r.stderr)
        r = self.run_script(REPLY, {"replies": [
            {"thread_id": "PRRT_x", "body": "ok", "resolve": False},
            {"thread_id": "PRRT_x", "body": f"see {store}", "resolve": False}]})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("block local-path replies[1] line 1: .context/", r.stderr)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class BodyRule(unittest.TestCase):
    """#777: review-writing.md § Body, enforced by submit-review.sh — the `--auto` approve is a scope line only
    (exit 2 on an inline comment, a long body or attribution wording), `preview` warns on a body over about 300
    characters beside inline comments or "Not checked" next to a CI word, and every path refuses "Checked and fine"."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-bodyrule-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state_dir = self.tmp / "ws" / ".context" / "state" / "pr-review"
        self.state_dir.mkdir(parents=True)
        self.state_dir.joinpath("config.json").write_text(json.dumps({
            "footer": "", "auto_approve": {"mode": "live"}, "submitted_retention_days": 14,
        }))
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)

    def env(self):
        return {
            **{k: v for k, v in os.environ.items() if k not in ("CONTEXT_ROOT", "PR_REVIEW_HOME")},
            "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "CONTEXT_ROOT": str(self.tmp / "ws" / ".context"), "WORKSPACE_GITHUB_LOGIN": "tester",
            "STUB_LOG": str(self.tmp / "gh.log"),
            "STUB_PR_JSON": json.dumps({"head": {"sha": HEAD}, "base": {"sha": BASE}, "state": "open",
                                         "user": {"login": "author"}}),
            "STUB_FILES_JSON": json.dumps([{"filename": "a.txt"}]),
            "STUB_GRAPHQL_JSON": EMPTY_THREADS_GRAPHQL,
        }

    def run_submit(self, payload, *flags):
        req = self.tmp / "req.json"
        req.write_text(json.dumps(payload))
        return subprocess.run(["bash", str(SUBMIT), "preview", "--repo", REPO, "--pr", PR, "--head", HEAD,
                               "--request", str(req), *flags], env=self.env(), capture_output=True, text=True, timeout=30)

    def test_auto_refuses_one_inline_comment(self):
        r = self.run_submit({"event": "APPROVE", "body": "Checked: docs only.",
                             "comments": [{"path": "a.txt", "line": 1, "body": "q?"}]}, "--auto")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("inline comment", r.stderr)
        self.assertIn("review-writing.md", r.stderr)

    def test_auto_refuses_a_five_line_body(self):
        r = self.run_submit({"event": "APPROVE", "body": "a\nb\nc\nd\ne", "comments": []}, "--auto")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("a body over 3 lines", r.stderr)

    def test_auto_refuses_a_body_over_300_characters(self):
        r = self.run_submit({"event": "APPROVE", "body": "x" * 301, "comments": []}, "--auto")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("300 characters", r.stderr)

    def test_auto_refuses_attribution_wording(self):
        for word in ("auto-approved by the bot", "Checked by a Bot.", "Auto approved.", "Approved by the review bot",
                     "AI-generated summary: docs only."):
            r = self.run_submit({"event": "APPROVE", "body": word, "comments": []}, "--auto")
            self.assertEqual(r.returncode, 2, word + r.stdout + r.stderr)
            self.assertIn("attribution wording", r.stderr)

    def test_auto_keeps_a_scope_line_that_only_looks_like_attribution(self):
        for body in ("Checked: auto-changelog 2.4.0 to 2.4.1, patch bump, lockfile consistent.",
                     "Checked: docs/bot/README.md typo fix only.", "Checked: automated tests green on the head.",
                     "Checked: robot reviewer config, docs only.", "Checked: the botsetup script, comment fix only."):
            r = self.run_submit({"event": "APPROVE", "body": body, "comments": []}, "--auto")
            self.assertNotIn("--auto refuses the request", r.stderr, body)

    def test_auto_edges_three_lines_and_300_characters_pass_the_shape_check(self):
        for body in ("a\nb\nc", "x" * 300):
            r = self.run_submit({"event": "APPROVE", "body": body, "comments": []}, "--auto")
            self.assertNotIn("--auto refuses the request", r.stderr, repr(body[:10]))

    def test_auto_edges_four_lines_and_301_characters_exit_2(self):
        for body, part in (("a\nb\nc\nd", "over 3 lines"), ("x" * 301, "300 characters")):
            r = self.run_submit({"event": "APPROVE", "body": body, "comments": []}, "--auto")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn(part, r.stderr)

    def test_preview_warns_on_a_body_over_300_characters_beside_inline_comments(self):
        comments = [{"path": "a.txt", "line": 1, "body": "why?"}]
        r = self.run_submit({"event": "COMMENT", "body": "x" * 301, "comments": comments})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("warning: a body of 301 characters", r.stderr)
        self.assertIn("review-writing.md", r.stderr)
        r = self.run_submit({"event": "COMMENT", "body": "x" * 300, "comments": comments})
        self.assertNotIn("warning:", r.stderr)

    def test_preview_warns_on_not_checked_next_to_a_ci_phrase(self):
        comments = [{"path": "a.txt", "line": 1, "body": "why?"}]
        for body in ("Not checked: CI is still pending.", "The build is red. Not checked.", "Not  checked: CI",
                     "Not checked:\n- CI pending", "Not checked: e2e", "Not checked: lint", "Not checked: the workflow run"):
            r = self.run_submit({"event": "COMMENT", "body": body, "comments": comments})
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('"Not checked" next to a CI phrase', r.stderr, body)

    def test_preview_does_not_warn_on_not_checked_beside_the_words_check_and_build(self):
        comments = [{"path": "a.txt", "line": 1, "body": "why?"}]
        for body in ("Not checked: whether the backfill is idempotent; please check it.",
                     "Not checked: check constraints on the new table", "Not checked: the dbt build output on the backfill",
                     "Not checked: grants on prod."):
            r = self.run_submit({"event": "COMMENT", "body": body, "comments": comments})
            self.assertNotIn("warning:", r.stderr, body)

    def test_preview_warns_on_not_checked_ci_without_inline_comments(self):
        r = self.run_submit({"event": "COMMENT", "body": "Not checked: CI is pending.", "comments": []})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('"Not checked" next to a CI phrase', r.stderr)

    def test_preview_is_quiet_for_an_empty_body_and_for_a_body_without_comments(self):
        r = self.run_submit({"event": "COMMENT", "body": "", "comments": [{"path": "a.txt", "line": 1, "body": "why?"}]})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("warning:", r.stderr)
        r = self.run_submit({"event": "COMMENT", "body": "x" * 400, "comments": []})
        self.assertNotIn("warning:", r.stderr)

    def test_a_plain_preview_refuses_checked_and_fine_in_the_body_only(self):
        r = self.run_submit({"event": "COMMENT", "body": "Checked and fine: the schema.",
                             "comments": [{"path": "a.txt", "line": 1, "body": "why?"}]})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("review-writing.md", r.stderr)
        r = self.run_submit({"event": "COMMENT", "body": "",
                             "comments": [{"path": "a.txt", "line": 1, "body": 'the old text said "Checked and fine" here; why?'}]})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_plain_submit_refuses_checked_and_fine(self):
        req = self.tmp / "req2.json"
        req.write_text(json.dumps({"event": "COMMENT", "body": "checked AND fine", "comments": [{"path": "a.txt", "line": 1, "body": "q?"}]}))
        r = subprocess.run(["bash", str(SUBMIT), "submit", "--repo", REPO, "--pr", PR, "--head", HEAD, "--request", str(req),
                            "--confirm", "0" * 64], env=self.env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("review-writing.md", r.stderr)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class BodyMode(unittest.TestCase):
    """#969: `submit-review.sh body` runs the post's body rules offline (no gh, no config, no write)."""

    def run_body(self, body, event, comments=()):
        tmp = Path(tempfile.mkdtemp(prefix="kit-body-mode.")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        req = tmp / "r.json"
        req.write_text(json.dumps({"body": body, "comments": list(comments)}))
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp), "TMPDIR": str(tmp)}  # no CONTEXT_ROOT, no gh stub: it must need none
        r = subprocess.run(["bash", str(SUBMIT), "body", "--request", str(req), "--event", event],
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(sorted(p.name for p in tmp.iterdir()), ["r.json"], "the mode writes nothing")
        return r

    def test_each_wording_rule_exits_2_with_its_line(self):
        inline = [{"path": "a.py", "line": 2, "body": "c"}]
        for body, event, comments, cause in (("auto-approved by a bot", "APPROVE", (), "attribution wording"),
                                             ("a\nb\nc\nd", "APPROVE", (), "a body over 3 lines"),
                                             ("", "COMMENT", (), "empty COMMENT review"),
                                             ("Checked and fine", "COMMENT", (), "Checked and fine"),
                                             ("Not checked: the pipeline", "COMMENT", (), "Not checked"),
                                             ("x" * 301, "COMMENT", inline, "beside 1 inline comment")):
            with self.subTest(cause=cause):
                r = self.run_body(body, event, comments)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn(cause, r.stderr)

    def test_an_empty_body_is_refused_for_an_approve_too(self):
        r = self.run_body("", "APPROVE")  # the approve gate can refuse (exit 8): the post then falls back to a COMMENT of this body
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("empty COMMENT review", r.stderr)

    def test_a_clean_body_and_a_comment_with_approve_only_wording_pass(self):
        self.assertEqual(self.run_body("Checked: a.py.", "APPROVE").returncode, 0)
        self.assertEqual(self.run_body("auto-approved by a bot", "COMMENT").returncode, 0)

    def test_a_bad_call_is_a_usage_error(self):
        r = subprocess.run(["bash", str(SUBMIT), "body", "--request"], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class SubmittedDigestGuard(unittest.TestCase):
    """A digest dir left by an earlier submit refuses the same submit again, whether or not that earlier
    submit left a `claimed` file in it — nothing is posted a second time."""

    setUp = TrackerKeyLint.setUp
    write_env_config = TrackerKeyLint.write_env_config
    base_env = TrackerKeyLint.base_env
    write_request = TrackerKeyLint.write_request

    def refused(self, script, payload, lock_prefix, extra_env=None):
        self.write_env_config(kind="github", key_regex="")
        env = {**self.base_env(), **(extra_env or {})}
        args = ["--repo", REPO, "--pr", PR, "--head", HEAD, "--request", self.write_request("req.json", payload)]
        r = subprocess.run(["bash", str(script), "preview", *args], env=env, capture_output=True, text=True,
                           timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        digest = next(line.split()[1] for line in r.stdout.splitlines() if line.startswith("digest: "))
        (self.state_dir / ".submitted" / f"{lock_prefix}{digest}").mkdir(parents=True)
        Path(env["STUB_LOG"]).write_text("")
        r = subprocess.run(["bash", str(script), "submit", *args, "--confirm", digest], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 5, r.stdout + r.stderr)
        self.assertIn("already submitted", r.stderr)
        return Path(env["STUB_LOG"]).read_text()

    def test_submit_review_refuses_a_digest_dir_without_a_claimed_file(self):
        log = self.refused(SUBMIT, {"event": "COMMENT", "body": "looks fine", "comments": []}, "")
        self.assertNotIn("POST", log)

    def test_reply_threads_refuses_a_digest_dir_without_a_claimed_file(self):
        log = self.refused(REPLY, {"replies": [{"thread_id": "PRRT_x", "body": "done", "resolve": False}]},
                           "reply-", {"STUB_GRAPHQL_JSON": MATCHING_THREAD_GRAPHQL})
        self.assertNotIn("addPullRequestReviewThreadReply", log)


if __name__ == "__main__":
    unittest.main()
