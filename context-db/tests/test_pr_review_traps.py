"""#788 (with #858 and #869): the path-scoped trap filter in fetch-context.sh, the review's counts in the ledger.
  - a trap bullet tagged `[paths: a/**]` is dropped for a diff that touches only `b/`; an untagged trap is always kept;
  - every tag that cannot be read, a renamed file's old name, and an incomplete file list KEEP the trap (a dropped trap is a
    check the review no longer makes: only a well-formed tag whose globs match none of the PR's files drops it);
  - a KB with no `[paths:` text gives the same kb-traps.md as before the tag existed;
  - a KB built from the template passes both of its sections into kb-traps.md (#858);
  - ledger-append.sh writes `traps_hit` and `kb_added` and refuses a bad count; a ledger with `kb_flush` rows and one without
    are read alike by row-state.py.
Reuses the stub-gh harness of test_pr_review_scripts.py. Stdlib unittest. Run: make -C .claude/context-db test T=test_pr_review_traps."""
from __future__ import annotations
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import test_pr_review_scripts as S

KIT = S.KIT
TEMPLATE = KIT / "context-db" / "_templates" / "pr-review.md"
ROW_STATE = KIT / "skills" / "pr-scan" / "row-state.py"
LEDGER_APPEND = KIT / "skills" / "pr-review" / "scripts" / "ledger-append.sh"


def files(*names, renamed=None):
    out = [{"filename": n, "status": "modified", "changes": 1, "additions": 1, "deletions": 0} for n in names]
    if renamed:
        new, old = renamed
        out.append({"filename": new, "previous_filename": old, "status": "renamed", "changes": 0, "additions": 0, "deletions": 0})
    return out


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class TrapPaths(unittest.TestCase):
    def setUp(self):
        self.h = S.FetchContextStub("run_fetch")
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)

    def traps(self, kb, touched, complete=True, renamed=None):
        env = None
        if not complete:  # GitHub says 5 files changed, the list holds fewer: files_complete is false
            pr = json.loads(S.PR_JSON)
            pr["changed_files"] = 5
            env = {"STUB_PR_JSON": json.dumps(pr)}
        r, out = self.h.run_fetch(files(*touched, renamed=renamed), kb_content=kb, extra_env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return (out / "kb-traps.md").read_text()

    KB = ("## Repo-specific traps\n\n"
          "- **untagged trap** — always checked.\n"
          "- **a trap** — only under a. [paths: a/**]\n"
          "  second line of the a trap\n"
          "- **sql trap** — any sql file. [paths: *.sql, db/**]\n"
          "\n## Other\nprose\n")

    def test_dw1_a_trap_tagged_for_a_is_dropped_for_a_diff_that_touches_only_b(self):
        t = self.traps(self.KB, ["b/x.py"])
        self.assertNotIn("a trap", t)
        self.assertNotIn("second line of the a trap", t)
        self.assertNotIn("sql trap", t)
        self.assertIn("untagged trap", t)
        self.assertIn("2 trap(s) left out", t)  # the source comment says how many

    def test_a_tagged_trap_is_kept_when_a_glob_matches_a_touched_file(self):
        t = self.traps(self.KB, ["a/deep/x.py", "models/q.sql"])
        for want in ("untagged trap", "a trap", "second line of the a trap", "sql trap"):
            self.assertIn(want, t)
        self.assertNotIn("left out", t)

    def test_dw2_an_untagged_trap_is_always_kept(self):
        for touched in (["b/x.py"], ["README.md"]):
            with self.subTest(touched=touched):
                self.assertIn("untagged trap", self.traps(self.KB, touched))

    def test_glob_meanings(self):
        # one fetch: the touched set holds every path; a glob is kept when it matches one of them
        touched = ["src/x.py", "src/sub/y.py", "db/q.sql", "docs/a/b.md", "ab.py", "a/x", "x.py"]
        keep = ["src/*.py", "src/sub/*.py", "src/**", "**/x.py", "*.sql", "docs/", "a?.py", "a/**", "./src/*.py"]
        drop = ["lib/*.py", "src/*.sql", "docs/*.md", "A/**", "a?.sql", "src/?.md", "sub/*.py"]
        kb = "## Known traps\n\n" + "".join(f"- **g{i}** — x. [paths: {g}]\n" for i, g in enumerate(keep + drop))
        t = self.traps(kb, touched)
        for i, g in enumerate(keep + drop):
            with self.subTest(glob=g):
                self.assertEqual(f"**g{i}**" in t, g in keep)

    def test_a_tag_that_cannot_be_read_keeps_the_trap(self):
        tags = ["[paths: a/**", "[paths:]", "[paths: ]", "[paths: a/**,]", "[paths: ,a/**]", "[paths: {a,b}/**]",
                "[paths: a/[xy]]", "[paths: /abs/**]", "[paths: ../a/**]", "[paths: a b]", "[paths: a/\\x]",
                "[paths: a/**] [paths: a/**]", "[paths: a/***]", "[paths: \u00e9/**]"]
        kb = "## Known traps\n\n" + "".join(f"- **u{i}** — x. {tag}\n" for i, tag in enumerate(tags))
        t = self.traps(kb, ["b/x.py"])
        for i, tag in enumerate(tags):
            with self.subTest(tag=tag):
                self.assertIn(f"**u{i}**", t)

    def test_a_rename_matches_on_its_previous_name(self):
        kb = "## Known traps\n\n- **t** — x. [paths: a/**]\n"
        self.assertIn("**t**", self.traps(kb, ["b/x.py"], renamed=("c/new.py", "a/old.py")))
        self.assertNotIn("**t**", self.traps(kb, ["b/x.py"], renamed=("c/new.py", "d/old.py")))

    def test_an_incomplete_file_list_keeps_every_tagged_trap(self):
        kb = "## Known traps\n\n- **t** — x. [paths: a/**]\n"
        self.assertIn("**t**", self.traps(kb, ["b/x.py"], complete=False))

    def test_a_kb_without_a_tag_is_unchanged(self):
        kb = "# T\n\n## Known traps\n- one\n- two [paths nope]\n\n### Detail\nnested\n\n## Tail\ntail prose\n"
        self.assertEqual(self.traps(kb, ["b/x.py"]),
                         "## Known traps\n- one\n- two [paths nope]\n\n### Detail\nnested\n\n\n"
                         "<!-- source: .context/pr-reviews/proj.md — sections: traps headings + headings matching touched paths -->\n")

    def test_dw6_a_kb_built_from_the_template_passes_both_sections(self):
        kb = (TEMPLATE.read_text().replace("{{TITLE}}", "acme/proj").replace("{{DOMAIN}}", "pr-reviews").replace("{{DATE}}", "2026-12-05")
              .replace("## Repo-specific traps\n", "## Repo-specific traps\n\n- **a repo trap** — x.\n")
              .rstrip("\n") + "\n\n- **a machinery fact** — the required check is `ci`.\n")
        t = self.traps(kb, ["a.txt"])
        self.assertIn("a repo trap", t)
        self.assertIn("a machinery fact", t)
        self.assertNotIn(self.h.NOTE, t)


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash needed")
class LedgerCounts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-traps-ledger."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ledger = self.tmp / "ledger.jsonl"

    def append(self, row):
        return subprocess.run(["bash", str(LEDGER_APPEND), str(self.ledger)], input=json.dumps(row) + "\n",
                              capture_output=True, text=True, timeout=30)

    def test_dw3_ledger_append_writes_traps_hit_and_kb_added(self):
        r = self.append({"repo": "o/r", "pr": 5, "head": "h1", "status": "kb_flush", "traps_hit": 2, "kb_added": 0})
        self.assertEqual(r.returncode, 0, r.stderr)
        row = json.loads(self.ledger.read_text())
        self.assertEqual((row["traps_hit"], row["kb_added"]), (2, 0))

    def test_a_row_without_the_counts_still_appends_and_a_bad_count_is_refused(self):
        self.assertEqual(self.append({"repo": "o/r", "pr": 5, "head": "h1", "status": "reviewed"}).returncode, 0)
        before = self.ledger.read_bytes()
        for bad in ({"traps_hit": -1}, {"traps_hit": "2"}, {"kb_added": 1.5}, {"kb_added": True}, {"traps_hit": [1]}):
            with self.subTest(bad=bad):
                r = self.append({"repo": "o/r", "pr": 5, "head": "h1", "status": "kb_flush", **bad})
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(self.ledger.read_bytes(), before)

    def test_row_state_reads_a_ledger_with_and_without_the_kb_flush_rows_alike(self):
        heads = {601: "a" * 40, 602: "b" * 40}
        queue = [{"repo": "acme/widgets", "pr": p, "head": h, "kind": "new", "auto_comment": {"eligible": False}, "mine": None}
                 for p, h in heads.items()]
        old = [{"repo": "acme/widgets", "pr": 602, "head": heads[602], "status": "held", "ts": "2026-12-05T00:00:00Z", "reason": "body_refused"}]
        new = old + [{"repo": "acme/widgets", "pr": p, "head": h, "status": "kb_flush", "ts": "2026-12-05T00:00:01Z",
                      "traps_hit": 1, "kb_added": 0} for p, h in heads.items()] \
            + [{"repo": "acme/widgets", "pr": 601, "head": heads[601], "status": "kb_flush", "ts": "2026-12-05T00:00:02Z"}]
        queue_f = self.tmp / "queue.json"
        queue_f.write_text(json.dumps(queue))
        res = []
        for name, rows in (("old", old), ("new", new)):
            led = self.tmp / f"{name}.jsonl"
            led.write_text("".join(json.dumps(x) + "\n" for x in rows))
            r = subprocess.run(["python3", str(ROW_STATE), "--queue", str(queue_f), "--ledger", str(led)],
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            res.append([(x["pr"], x["state"], x["section"]) for x in json.loads(r.stdout)])
        self.assertEqual(res[0], res[1])
        self.assertEqual({p: s for p, s, _ in res[1]}, {601: "new", 602: "needs_you"})


if __name__ == "__main__":
    unittest.main()
