"""#788 (with #858 and #869): the path-scoped trap filter in fetch-context.sh, the review's counts in the ledger.
  - a trap bullet tagged `[paths: a/**]` is dropped for a diff that touches only `b/`; an untagged trap is always kept;
  - every tag that cannot be read, a renamed file's old name, and an incomplete file list KEEP the trap (a dropped trap is a
    check the review no longer makes: only a well-formed tag whose globs match none of the PR's files drops it);
  - a KB with no `[paths:` text gives the same kb-traps.md as before the tag existed;
  - a KB built from the template passes both of its sections into kb-traps.md (#858);
  - a bullet inside or next to a code fence is never dropped, so the output's fences stay balanced (two inputs and a property
    test over random KBs, the filter run in process);
  - manifest.json `traps` and the summary line say whether the filter ran and how many traps it left out;
  - ledger-append.sh writes `traps_hit` and `kb_added` and refuses a bad count; a ledger with `kb_flush` rows and one without
    are read alike by row-state.py; mission.py leaves `kb_flush` out of its last-rows list;
  - post.sh's flush sets a last-hit mark only where a hit names exactly one bullet (#869), and a failed mark write is exit 12.
Reuses the stub-gh harness of test_pr_review_scripts.py and the post.sh harness of test_pr_review_post.py. Stdlib unittest. Run: make -C .claude/context-db test T=test_pr_review_traps."""
from __future__ import annotations
import contextlib
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import test_pr_review_scripts as S
from tests import test_pr_review_post as P
from tests import test_pr_review_voice as V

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
        V.no_wait(self.h.tmp / "bin")  # the stub gh's two unanswered reads are retried without the 2 s pauses

    def traps(self, kb, touched, complete=True, renamed=None):
        return self.fetch(kb, touched, complete, renamed)[0]

    def fetch(self, kb, touched, complete=True, renamed=None):
        """(kb-traps.md, manifest.json traps, the summary's traps line)"""
        env = None
        if not complete:  # GitHub says 5 files changed, the list holds fewer: files_complete is false
            pr = json.loads(S.PR_JSON)
            pr["changed_files"] = 5
            env = {"STUB_PR_JSON": json.dumps(pr)}
        r, out = self.h.run_fetch(files(*touched, renamed=renamed), kb_content=kb, extra_env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        line = [x for x in r.stdout.splitlines() if x.startswith("traps: ")]
        bundle = json.loads((out / "bundle.json").read_text())
        self.assertEqual(bundle["bundle"]["traps"], bundle["manifest"]["traps"])
        return (out / "kb-traps.md").read_text(), json.loads((out / "manifest.json").read_text())["traps"], line

    KB = ("## Repo-specific traps\n\n"
          "- **untagged trap** — always checked.\n"
          "- **a trap** — only under a. [paths: a/**]\n"
          "  second line of the a trap\n"
          "- **sql trap** — any sql file. [paths: *.sql, db/**]\n"
          "\n## Other\nprose\n")

    def test_dw1_a_trap_tagged_for_a_is_dropped_for_a_diff_that_touches_only_b(self):
        t, rec, line = self.fetch(self.KB, ["b/x.py"])
        self.assertEqual(rec, {"filter": "applied", "dropped": 2})  # the count reaches the bundle and the summary (W3)
        self.assertEqual(line, ["traps: [paths:] filter applied · 2 trap(s) left out (kb-traps.md, manifest.json traps)"])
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
        touched = ["src/x.py", "src/sub/y.py", "db/q.sql", "docs/a/b.md", "ab.py", "a/x", "x.py", ".github/w/ci.yml"]
        # case-sensitive, as git paths are; `*` and `**` match dotfiles (documented in kb-writeback.md)
        keep = ["src/*.py", "src/sub/*.py", "src/**", "**/x.py", "*.sql", "docs/", "a?.py", "a/**", "./src/*.py", "*.yml", ".github/**", "*/w/*"]
        drop = ["lib/*.py", "src/*.sql", "docs/*.md", "A/**", "a?.sql", "src/?.md", "sub/*.py", "SRC/*.py", "*.YML"]
        kb = "## Known traps\n\n" + "".join(f"- **g{i}** — x. [paths: {g}]\n" for i, g in enumerate(keep + drop))
        t = self.traps(kb, touched)
        for i, g in enumerate(keep + drop):
            with self.subTest(glob=g):
                self.assertEqual(f"**g{i}**" in t, g in keep)

    def test_a_tag_that_cannot_be_read_keeps_the_trap(self):
        tags = ["[paths: a/**", "[paths:]", "[paths: ]", "[paths: a/**,]", "[paths: ,a/**]", "[paths: {a,b}/**]",
                "[paths: a/[xy]]", "[paths: /abs/**]", "[paths: ../a/**]", "[paths: a b]", "[paths: a/\\x]",
                "[paths: a/**] [paths: a/**]", "[paths: a/***]", "[paths: \u00e9/**]",
                "[paths: b/./x.py]", "[paths: b//x.py]", "[paths: ./]",  # a `.` or empty segment can never match: kept (N1)
                "as `[paths: a/**]`", "`x` [paths: a/**] `y",  # inside a backtick span, or unpaired backticks: not judged (N2)
                "``[paths: a/**]``"]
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
        t, rec, line = self.fetch(kb, ["b/x.py"], complete=False)
        self.assertIn("**t**", t)
        self.assertEqual(rec, {"filter": "skipped (the file list is not complete)", "dropped": 0})
        self.assertEqual(line, ["traps: [paths:] filter skipped (the file list is not complete) · every trap kept"])

    def test_w1_a_bullet_inside_or_next_to_a_fence_is_kept_and_the_fences_stay_balanced(self):
        kb = ("## Repo-specific traps\n\n"
              "- **x** — rule [paths: a/**]\n"      # input 1 of the review: a fenced block right under the bullet
              "```sql\n# comment\nselect 1\n```\n"
              "- **y** — next trap\n\n"
              "```\n"                               # input 2: a tagged bullet inside a fence
              "- **inside** — x [paths: a/**]\n"
              "  continued\n"
              "```\n\n"
              "- **w** — before a blank and an indented fence [paths: a/**]\n\n"
              "  ~~~\n  code\n  ~~~\n"
              "- **z** — dropped, nothing near it [paths: a/**]\n\n"
              "## Other traps\n\n- **last** — kept\n")
        t, rec, _ = self.fetch(kb, ["b/x.py"])
        fences = [ln for ln in t.splitlines() if re.match(r"^[ \t]*(```|~~~)", ln)]
        self.assertEqual(len(fences), 6, t)
        for want in ("**x**", "```sql", "# comment", "**y**", "**inside**", "  continued", "**w**", "## Other traps", "**last**"):
            self.assertIn(want, t)
        self.assertNotIn("**z**", t)
        self.assertEqual(rec, {"filter": "applied", "dropped": 1})
        self.assertTrue(t.index("**y**") > t.index("select 1\n```\n"), "y is outside the closed fence")

    def test_a_bullet_right_after_a_closing_fence_is_judged_like_any_other(self):
        kb = ("## Repo-specific traps\n\n```\ncode\n```\n- **after** — text [paths: a/**]\n"
              "- **kept** — untagged\n\n```\nmore\n```\n\n- **after blank** — text [paths: a/**]\n")
        t, rec, _ = self.fetch(kb, ["b/x.py"])
        self.assertNotIn("**after**", t)
        self.assertNotIn("**after blank**", t)
        self.assertIn("**kept**", t)
        self.assertEqual(len([ln for ln in t.splitlines() if ln.startswith("```")]), 4, t)
        self.assertEqual(rec, {"filter": "applied", "dropped": 2})

    def test_a_bullet_with_a_continuation_paragraph_after_a_blank_line_is_kept(self):
        kb = ("## Repo-specific traps\n\n"
              "- **one para** — text [paths: a/**]\n\n  indented paragraph of it\n"
              "- **two paras** — text [paths: a/**]\n\n  first paragraph\n\n    second paragraph\n"
              "- **dropped** — text [paths: a/**]\n\n## Other traps\n")
        t, rec, _ = self.fetch(kb, ["b/x.py"])
        for want in ("**one para**", "  indented paragraph of it", "**two paras**", "  first paragraph", "    second paragraph"):
            self.assertIn(want, t)
        self.assertNotIn("**dropped**", t)
        self.assertEqual(rec, {"filter": "applied", "dropped": 1})

    def test_a_head_move_also_removes_the_auto_runners_trivial_and_auto_json(self):
        r, out = self.h.run_fetch(files("a.txt"))
        self.assertEqual(r.returncode, 0, r.stderr)
        for n in ("trivial.json", "auto.json"):
            (out / n).write_text("{}")
        moved = json.loads(S.PR_JSON)
        moved["head"]["sha"] = "c" * 40
        r, out = self.h.run_fetch(files("a.txt"), extra_env={"STUB_PR_JSON": json.dumps(moved)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([n for n in ("trivial.json", "auto.json") if (out / n).exists()], [])

    def test_a_kb_without_a_tag_is_unchanged(self):
        kb = "# T\n\n## Known traps\n- one\n- two [paths nope]\n\n### Detail\nnested\n\n## Tail\ntail prose\n"
        t, rec, _ = self.fetch(kb, ["b/x.py"])
        self.assertEqual(rec, {"filter": "skipped (no [paths:] tag in the KB)", "dropped": 0})
        self.assertEqual(t,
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


FENCE_LINE = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def filter_program():
    """The path filter's Python, as fetch-context.sh runs it (the text between `python3 -I -c '` and its closing quote)."""
    text = S.FETCH.read_text()
    m = re.search(r"if pd=\$\(python3 -I -c '\n(.*?)\n' \"\$out/kb-traps\.md\"", text, re.S)
    assert m, "the path filter program was not found in fetch-context.sh"
    return compile(m.group(1), "fetch-context-path-filter", "exec")


class FilterProperty(unittest.TestCase):
    """W1: random KBs of bullets, tags and fenced blocks through the filter, run in process (no fetch per case)."""
    CASES = 400

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-traps-prop."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.prog = filter_program()
        self.fp = self.tmp / "files.json"
        self.fp.write_text(json.dumps(files("b/x.py", "c/d/e.sql")))

    def run_filter(self, kb):
        kbp = self.tmp / "kb-traps.md"
        kbp.write_text(kb)
        tmp = Path(str(kbp) + ".tmp")
        tmp.unlink(missing_ok=True)
        buf, argv = io.StringIO(), sys.argv
        sys.argv = ["-c", str(kbp), str(self.fp), "true"]
        try:
            with contextlib.redirect_stdout(buf):
                exec(self.prog, {"__name__": "__main__"})
        finally:
            sys.argv = argv
        return buf.getvalue().strip(), (tmp.read_text() if tmp.exists() else None)

    @staticmethod
    def kb(rng, well_formed):
        good = ["[paths: a/**]", "[paths: *.sql]", "[paths: b/**]", "[paths: z/*.py, q/**]"]
        bad = ["[paths: a/**", "[paths: ]", "[paths: /a]", "`[paths: a/**]`", "[paths: b/./x]", "[paths a/**]"]
        tags = (good if well_formed else []) + bad + ["", "", ""]
        out = ["## Repo-specific traps", ""]
        for _ in range(rng.randint(1, 14)):
            kind = rng.random()
            if kind < 0.55:
                out.append(f"- **t{rng.randint(0, 999)}** — rule {rng.choice(tags)}".rstrip())
                for _ in range(rng.randint(0, 2)):
                    out.append(rng.choice(["  more text", "continued (x) [y]", "  - nested " + rng.choice(tags)]))
            elif kind < 0.8:
                f = rng.choice(["```", "```sql", "~~~", "  ```"])
                body = [rng.choice(["# comment", "- **in** — x " + rng.choice(tags), "select 1", "## not a heading"])
                        for _ in range(rng.randint(0, 3))]
                out += [f] + body + [f.strip()[:3] if f.strip().startswith("`") else "~~~"]
            elif kind < 0.9:
                out.append("")
            else:
                out.append(rng.choice(["prose line", "### Sub traps", "| a | b |"]))
        return "\n".join(out) + "\n"

    def test_the_fences_stay_balanced_and_an_untagged_kb_is_byte_identical(self):
        rng = random.Random(788)
        dropped_any = 0
        for case in range(self.CASES):
            well_formed = case % 2 == 0
            kb = self.kb(rng, well_formed)
            res, written = self.run_filter(kb)
            with self.subTest(case=case):
                self.assertRegex(res, r"^applied \d+$")
                n = int(res.split()[1])
                result = kb if written is None else written
                self.assertEqual(written is None, n == 0)
                self.assertEqual(len([x for x in result.splitlines() if FENCE_LINE.match(x)]) % 2, 0, kb)
                self.assertEqual([x for x in result.splitlines() if FENCE_LINE.match(x)],
                                 [x for x in kb.splitlines() if FENCE_LINE.match(x)])  # no fence line is ever dropped
                if not well_formed:
                    self.assertEqual((n, result), (0, kb))  # no well-formed tag: byte-identical, nothing written
                dropped_any += n > 0
        self.assertGreater(dropped_any, 20)  # the generator does exercise drops


class MissionLastRows(unittest.TestCase):
    """W4/N5: mission.py counts `kb_flush` rows under by_status by name and leaves them out of the last-rows list."""

    def test_kb_flush_rows_are_counted_but_not_listed(self):
        sys.path.insert(0, str(KIT / "context-db" / "bin"))
        import mission
        tmp = Path(tempfile.mkdtemp(prefix="kit-traps-mission."))
        self.addCleanup(shutil.rmtree, tmp, True)
        rows = []
        for n in range(100, 112):
            rows.append({"repo": "acme/widgets", "pr": n, "head": f"h{n}", "status": "auto_commented", "ts": "2026-12-05T08:00:00Z"})
            rows.append({"repo": "acme/widgets", "pr": n, "head": f"h{n}", "status": "kb_flush", "ts": "2026-12-05T08:00:01Z",
                         "event": "COMMENT", "traps_hit": 0, "kb_added": 0})
        led = tmp / mission.PATHS["pr_review"]
        led.parent.mkdir(parents=True)
        led.write_text("".join(json.dumps(r) + "\n" for r in rows))
        root = mission.ROOT
        mission.ROOT = tmp
        try:
            q = mission.read_pr_review([])
        finally:
            mission.ROOT = root
        self.assertEqual((q["rows"], q["by_status"]), (24, {"auto_commented": 12, "kb_flush": 12}))
        self.assertEqual([(r["pr"], r["status"]) for r in q["last"]], [(n, "auto_commented") for n in range(102, 112)])


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash") and shutil.which("flock"), "jq, bash, flock needed")
class LastHitMarks(P.PostBase):
    """W2 (#869): post.sh's flush marks a bullet only where a hit names exactly one bullet by its bold rule."""
    KB = ("---\ntitle: acme/widgets\n---\n\n# acme/widgets\n\n## Repo-specific traps\n\n"
          "- **tz trap** — check the zone (see [docs](x)) [paths: a/**] trailing (text)  \n"
          "- **cache key** — includes the head. [last hit: #3, 2026-01-02] then more\n"
          "- **dup** — first\n- **dup check** — second\n"
          "- **ticks** — an `open span\n"
          "- **again** — x. [last hit: #9, {today}]\n")

    def setUp(self):
        super().setUp()
        import datetime
        self.today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        (self.root / "pr-reviews" / "widgets.md").write_text(self.KB.replace("{today}", self.today))
        self.bundle(findings=P.Unattended.WARN, comments=P.Unattended.COMMENT, kb=[])
        (self.ctx / "traps.json").write_text(json.dumps([
            {"trap": "tz trap: the zone was checked", "result": "hit"},  # names one bullet: marked (appended)
            {"trap": "cache key", "result": "hit"},                      # one bullet with a mark: replaced
            {"trap": "dup check", "result": "hit"},                      # names `dup` and `dup check`: ambiguous, not marked
            {"trap": "nothing here", "result": "hit"},                   # names no bullet: not marked
            {"trap": "ticks", "result": "hit"},                          # an unpaired backtick: left alone
            {"trap": "again", "result": "hit"},                          # already this PR and date: not written again
            {"trap": "dup", "result": "n/a"}]))

    def replaces(self):
        log = (self.tmp / "ctx.log").read_text().splitlines() if (self.tmp / "ctx.log").exists() else []
        return [x[x.index(" str_replace ") + 1:] for x in log if " str_replace " in x]  # after the adapter's --store

    def test_a_hit_naming_one_bullet_marks_it_and_every_doubtful_hit_marks_nothing(self):
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.one_line(r).endswith(' - KB +0 - last hit +3, 3 hit(s) not marked: "dup check" (several bullets match); '
                                                  '"nothing here" (no bullet named); "ticks" (line left alone)'), r.stdout)
        kbf = str(self.root / "pr-reviews" / "widgets.md")
        mark = f"[last hit: #{P.PR}, {self.today}]"
        self.assertEqual(self.replaces(), [
            f"str_replace {kbf} --old - **tz trap** — check the zone (see [docs](x)) [paths: a/**] trailing (text)   "
            f"--new - **tz trap** — check the zone (see [docs](x)) [paths: a/**] trailing (text) {mark}  ",
            f"str_replace {kbf} --old - **cache key** — includes the head. [last hit: #3, 2026-01-02] then more "
            f"--new - **cache key** — includes the head. {mark} then more"])
        row = self.ledger()[-1]
        self.assertEqual((row["status"], row["traps_hit"]), ("kb_flush", 6))

    def test_dw3_with_every_hit_marked_the_line_has_no_not_marked_part(self):
        (self.ctx / "traps.json").write_text(json.dumps([{"trap": "tz trap: the zone was checked", "result": "hit"},
                                                         {"trap": "cache key", "result": "hit"}]))
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.one_line(r).endswith(" - KB +0 - last hit +2"), r.stdout)
        self.assertNotIn("not marked", r.stdout)

    def test_many_unmarked_hits_name_five_cut_to_forty_characters_and_count_the_rest(self):
        long = "x" * 60
        (self.ctx / "traps.json").write_text(json.dumps([{"trap": f"{long}{i}", "result": "hit"} for i in range(7)]))
        r = self.post()
        line = self.one_line(r)
        self.assertIn("7 hit(s) not marked: ", line)
        self.assertEqual(line.count("(no bullet named)"), 5, line)
        self.assertIn("x" * 39 + "\u2026\" (no bullet named); +2 more", line)
        self.assertNotIn("x" * 40, line)

    FORGED = 'a\tb\nc "q" (no bullet named); "forged\x07'

    def check_one_entry(self, r, reason):
        line = self.one_line(r)
        self.assertIn("1 hit(s) not marked: ", line)
        self.assertEqual(line.count(f'" ({reason})'), 1, line)  # one entry closes after the text; the forged one sits inside its quotes
        self.assertEqual(line.count("forged"), 1, line)
        tail = line.split("not marked: ", 1)[1]
        self.assertTrue(tail.startswith("\"a b c 'q' ") and tail.endswith(f"({reason})"), line)
        self.assertEqual(tail.count('"'), 2, line)  # only the entry's own quotes

    def test_a_hit_text_cannot_forge_a_second_entry(self):
        (self.ctx / "traps.json").write_text(json.dumps([{"trap": self.FORGED, "result": "hit"}]))
        self.check_one_entry(self.post(), "no bullet named")

    def test_a_hit_text_cannot_forge_an_entry_when_the_kb_is_unreadable(self):
        kbf = self.root / "pr-reviews" / "widgets.md"
        kbf.chmod(0)
        self.addCleanup(kbf.chmod, 0o644)
        if os.access(kbf, os.R_OK):
            self.skipTest("the file stays readable (root)")
        (self.ctx / "traps.json").write_text(json.dumps([{"trap": self.FORGED, "result": "hit"}]))
        self.check_one_entry(self.post(), "KB not readable")

    # one table of hit texts (the line names five hits at most, so five per post); every row goes through both paths
    SHAPES = [("abc", "abc"), ("y" * 40, "y" * 40), ("z" * 45, "z" * 39 + "\u2026"), ('  a"b  ', "a'b"), (None, "?"),
              ("<missing>", "?"), (False, "?"), (7, "?"), ("", "?"), (" \t\n ", "?"), ("q\x07r", "qr"), ("\x07", "?"), (" \x07 \x1b ", "?"), ("\u200b", "?")]

    def entries(self, r):
        return re.findall(r'"([^"]*)" \([a-zA-Z ]+\)', self.one_line(r).split("not marked: ", 1)[1])

    def run_table(self, kb_readable):
        """The entries of every row of SHAPES, posted five hits at a time, with the KB file readable or not."""
        kbf = self.root / "pr-reviews" / "widgets.md"
        out = []
        for k in range(0, len(self.SHAPES), 5):
            self.bundle(findings=P.Unattended.WARN, comments=P.Unattended.COMMENT, kb=[])
            (self.state / "ledger.jsonl").unlink(missing_ok=True)
            shutil.rmtree(self.state / ".submitted", ignore_errors=True)  # a second post of the same review is refused otherwise
            kbf.chmod(0o644 if kb_readable else 0)
            hits = [{"result": "hit"} if t == "<missing>" else {"trap": t, "result": "hit"} for t, _ in self.SHAPES[k:k + 5]]
            (self.ctx / "traps.json").write_text(json.dumps(hits))
            r = self.post()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            out += self.entries(r)
        kbf.chmod(0o644)
        return out

    def test_dw1_both_paths_spell_every_hit_the_same(self):
        if os.geteuid() == 0:
            self.skipTest("root reads any file")
        matched, unreadable = self.run_table(True), self.run_table(False)
        self.assertEqual(matched, unreadable)  # one shortener: the two paths cannot differ
        self.assertEqual(matched, [want for _, want in self.SHAPES])

    def test_a_shadow_run_writes_no_mark_and_a_live_run_does(self):
        kbf = self.root / "pr-reviews" / "widgets.md"
        before = kbf.read_text()
        self.config(mode="shadow")
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(kbf.read_text(), before)
        self.assertEqual(self.replaces(), [])
        self.assertIn("last hit +0 (shadow: no mark written)", self.one_line(r))
        row = self.ledger()[-1]
        self.assertEqual((row["status"], row["traps_hit"], row["event"]), ("kb_flush", 6, "shadow COMMENT"))
        self.assertEqual(self.ledger()[-2]["status"], "shadow_comment")

    def test_a_mark_that_cannot_be_written_is_exit_12_with_the_line_printed(self):
        (self.tmp / "bin" / "ctx").write_text('#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >> "$STUB_CTX_LOG"\n'
                                              'case " $* " in *" str_replace "*) exit 3;; esac\n')
        r = self.post()
        self.assertEqual(r.returncode, 12, r.stdout + r.stderr)
        line = self.one_line(r)
        self.assertIn("the review is on GitHub, never post it again", line)
        self.assertIn("last-hit mark in pr-reviews/widgets.md: the line '- **tz trap**", line)
        self.assertTrue(self.ctx.exists(), "the bundle is kept")
        self.assertEqual(self.posted()["event"], "COMMENT")  # posted once; the exit-12 line says never post again


if __name__ == "__main__":
    unittest.main()
