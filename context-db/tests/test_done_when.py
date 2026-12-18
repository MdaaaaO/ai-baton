"""done_when.py — a ticket's `## Done when` block (stable DW-<n> ids with a `· check:`), which of them a PR body
covers (per ticket, through the `(<key>)` qualifier, when one PR closes several), and the probe that runs the
command checks — of a GitHub issue only when its author can push to the repository. Pure text plus throwaway temp
dirs and a stand-in `gh`; no env store touched.
Run: make -C .claude/context-db test."""
from __future__ import annotations
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "bin"
KIT = BIN.parents[1]
sys.path.insert(0, str(BIN))

import done_when as dw  # noqa: E402

TICKET = """\
## What

Something.

## Done when

- [ ] DW-1 the parser lists ids · check: unit tests
- [ ] DW-2 the gate refuses a gap · check: `make gate`
- [x] DW-3 a criterion with a · inside it · check: an observation on the board

<!-- Add one area: label. -->
"""

CMD = "`pytest -q` → `12 passed`"


def body(verified: str = "", limit: str | None = None) -> str:
    out = "## Summary\n\nThings.\n\n## Verified\n" + verified + "\n"
    if limit is not None:
        out += "\n## One honest limit\n" + limit + "\n"
    return out + "\nsession `kit-test`\n"


def run(*args: str, stdin: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(BIN / "done_when.py"), *args], input=stdin, capture_output=True,
                          text=True, env=env)


def store_env(root: Path, ci_command=None) -> dict:
    """An env whose store is `root`: with `ci_command`, its config.json sets `swarm.ci_command`; without, no config."""
    if ci_command is not None:
        (root / "reference" / "env").mkdir(parents=True, exist_ok=True)
        (root / "reference" / "env" / "config.json").write_text(json.dumps({"swarm": {"ci_command": ci_command}}),
                                                                encoding="utf-8")
    return {**os.environ, "CONTEXT_ROOT": str(root)}


class Parse(unittest.TestCase):
    def test_lists_every_id_in_file_order(self):
        crits, problems = dw.parse_ticket(TICKET)
        self.assertEqual(problems, [])
        self.assertEqual([c.id for c in crits], ["DW-1", "DW-2", "DW-3"])

    def test_splits_criterion_and_check_on_the_last_check_marker(self):
        crits, _ = dw.parse_ticket(TICKET)
        self.assertEqual(crits[2].text, "a criterion with a · inside it")
        self.assertEqual(crits[2].check, "an observation on the board")

    def test_only_a_whole_backticked_check_is_a_command(self):
        crits, _ = dw.parse_ticket(TICKET)
        self.assertIsNone(crits[0].command)
        self.assertEqual(crits[1].command, "make gate")
        self.assertIsNone(crits[2].command)

    def test_a_ticket_without_the_block_has_no_criteria(self):
        self.assertEqual(dw.parse_ticket("## What\n\n- [ ] DW-1 x · check: y\n"), ([], []))

    def test_a_block_of_plain_checkboxes_predates_the_ids(self):
        self.assertEqual(dw.parse_ticket("## Done when\n\n- [ ] one thing\n- [ ] another\n"), ([], []))

    def test_a_legacy_checkbox_beside_id_lines_is_a_problem(self):
        _, problems = dw.parse_ticket("## Done when\n\n- [ ] DW-1 a · check: b\n- [ ] plain old line\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("plain old line", problems[0])

    def test_an_escaped_checkbox_reads_like_a_plain_one(self):
        plain, _ = dw.parse_ticket("## Done when\n\n- [ ] DW-1 a · check: `b`\n- [x] DW-2 c · check: d\n")
        esc, problems = dw.parse_ticket("## Done when\n\n* \\[ \\] DW-1 a · check: `b`\n* \\[x\\] DW-2 c · check: d\n")
        self.assertEqual(problems, [])
        self.assertEqual([(c.id, c.text, c.check, c.command) for c in esc],
                         [(c.id, c.text, c.check, c.command) for c in plain])

    def test_a_plain_escaped_checkbox_beside_id_lines_is_a_problem(self):
        _, problems = dw.parse_ticket("## Done when\n\n* \\[ \\] DW-1 a · check: b\n* \\[ \\] plain old line\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("plain old line", problems[0])

    def test_an_id_without_a_check_is_a_problem(self):
        _, problems = dw.parse_ticket("## Done when\n\n- [ ] DW-1 criterion with no check\n")
        self.assertEqual(len(problems), 1)

    def test_a_repeated_id_is_a_problem(self):
        crits, problems = dw.parse_ticket("## Done when\n\n- [ ] DW-1 a · check: b\n- [ ] DW-1 c · check: d\n")
        self.assertEqual(len(crits), 1)
        self.assertIn("DW-1 is defined twice", problems[0])

    def test_reads_a_later_done_when_section_from_a_comment(self):
        text = TICKET + "\n---\n2026-10-23 update\n\n## Done when\n\n- [ ] DW-4 added later · check: unit tests\n"
        crits, problems = dw.parse_ticket(text)
        self.assertEqual(problems, [])
        self.assertEqual([c.id for c in crits][-1], "DW-4")

    def test_a_heading_inside_a_code_fence_is_not_a_section(self):
        text = "```\n## Done when\n- [ ] DW-1 a · check: b\n```\n"
        self.assertEqual(dw.parse_ticket(text), ([], []))


class Coverage(unittest.TestCase):
    def setUp(self):
        self.crits, _ = dw.parse_ticket(TICKET)

    def gap(self, text: str):
        return dw.coverage(self.crits, text)

    def test_every_id_verified_with_evidence_is_covered(self):
        b = body(f"- DW-1 · {CMD}\n- DW-2 · https://example.com/run/1\n- DW-3 · #42 merged")
        self.assertEqual(self.gap(b), ([], [], []))

    def test_an_unverified_id_is_a_gap(self):
        b = body(f"- DW-1 · {CMD}")
        self.assertEqual(self.gap(b)[0], ["DW-2", "DW-3"])

    def test_a_pr_that_verifies_a_non_criterion_leaves_the_real_one_a_gap(self):
        b = body(f"- the linter is clean · {CMD}\n- DW-1 · {CMD}\n- DW-3 · {CMD}")
        self.assertEqual(self.gap(b)[0], ["DW-2"])

    def test_a_bare_claim_does_not_cover(self):
        b = body(f"- DW-1 · it works\n- DW-2 · {CMD}\n- DW-3 · {CMD}")
        self.assertEqual(self.gap(b)[0], ["DW-1"])

    def test_one_line_may_name_several_ids(self):
        b = body(f"- DW-1, DW-2 · {CMD}\nDW-3 · {CMD}")
        self.assertEqual(self.gap(b), ([], [], []))

    def test_a_gap_answered_in_the_limit_section_counts_as_covered_with_a_limit(self):
        b = body(f"- DW-1 · {CMD}\n- DW-3 · {CMD}", limit="DW-2 · only checkable at the first real close")
        self.assertEqual(self.gap(b), ([], ["DW-2"], []))

    def test_a_limit_line_without_a_reason_does_not_cover(self):
        b = body(f"- DW-1 · {CMD}\n- DW-3 · {CMD}", limit="DW-2 ·")
        self.assertEqual(self.gap(b)[0], ["DW-2"])

    def test_a_limit_that_only_mentions_the_id_in_prose_does_not_cover(self):
        b = body(f"- DW-1 · {CMD}\n- DW-3 · {CMD}", limit="Not checked: DW-2 needs a live run.")
        self.assertEqual(self.gap(b)[0], ["DW-2"])

    def test_an_id_in_a_verified_line_that_lacks_evidence_is_not_rescued_by_the_limit_section_of_another_id(self):
        b = body(f"- DW-1 · {CMD}", limit="DW-3 · later")
        self.assertEqual(self.gap(b), (["DW-2"], ["DW-3"], []))

    def test_ids_inside_a_fenced_verified_tail_are_ignored(self):
        b = body("Command: `make ci`\nExit: `0`\n\n```\nDW-1 · `x` → `y`\nDW-2 · `x` → `y`\nDW-3 · `x` → `y`\n```")
        self.assertEqual(self.gap(b)[0], ["DW-1", "DW-2", "DW-3"])

    def test_an_id_the_ticket_never_defined_is_reported_and_changes_nothing(self):
        b = body(f"- DW-1 · {CMD}\n- DW-2 · {CMD}\n- DW-3 · {CMD}\n- DW-9 · {CMD}")
        self.assertEqual(self.gap(b), ([], [], ["DW-9"]))

    def test_a_body_with_no_verified_section_leaves_every_id_a_gap(self):
        self.assertEqual(self.gap("## Summary\n\nnothing\n\nsession `x`\n")[0], ["DW-1", "DW-2", "DW-3"])

    def test_the_section_ends_at_the_footer_and_at_the_next_heading(self):
        b = f"## Verified\n- DW-1 · {CMD}\n\n## Not in this PR\n- DW-2 · {CMD}\n\nsession `x`\n"
        self.assertEqual(self.gap(b)[0], ["DW-2", "DW-3"])

    # one PR closing two tickets whose ids collide: each line names its ticket, `DW-1 (#654) · …`
    TWO = f"- DW-1 (#654) · {CMD}\n- DW-1 (#650) · {CMD}\n- DW-2 (#650) · {CMD}\n- DW-3 · {CMD}"

    def test_a_line_qualified_with_this_key_covers_and_another_key_is_skipped(self):
        self.assertEqual(dw.coverage(self.crits, body(self.TWO), key="#654"), (["DW-2"], [], []))
        self.assertEqual(dw.coverage(self.crits, body(self.TWO), key="#650"), ([], [], []))

    def test_without_a_key_a_qualified_line_covers_like_an_unqualified_one(self):
        self.assertEqual(self.gap(body(self.TWO)), ([], [], []))

    def test_a_qualified_limit_line_follows_the_key_too(self):
        b = body(f"- DW-1 · {CMD}\n- DW-3 · {CMD}", limit="DW-2 (#650) · only checkable at the first real close")
        self.assertEqual(dw.coverage(self.crits, b, key="#654"), (["DW-2"], [], []))
        self.assertEqual(dw.coverage(self.crits, b, key="#650"), ([], ["DW-2"], []))

    def test_the_key_in_the_qualifier_is_never_evidence(self):
        b = body(f"- DW-1 (#654) · it works\n- DW-2 · {CMD}\n- DW-3 · {CMD}")
        self.assertEqual(dw.coverage(self.crits, b, key="#654")[0], ["DW-1"])
        self.assertEqual(self.gap(b)[0], ["DW-1"])

    def test_an_undefined_id_qualified_with_another_key_is_not_reported(self):
        b = body(f"- DW-1 · {CMD}\n- DW-2 · {CMD}\n- DW-3 · {CMD}\n- DW-9 (#650) · {CMD}")
        self.assertEqual(dw.coverage(self.crits, b, key="#654"), ([], [], []))
        self.assertEqual(self.gap(b), ([], [], ["DW-9"]))

    def test_a_jira_shaped_key_qualifies_too(self):
        b = body(f"- DW-1, DW-2 (KEY-123) · {CMD}\n- DW-3 (KEY-456) · {CMD}")
        self.assertEqual(dw.coverage(self.crits, b, key="KEY-123")[0], ["DW-3"])
        self.assertEqual(dw.coverage(self.crits, b, key="KEY-456")[0], ["DW-1", "DW-2"])

    def test_keys_in_lists_every_key_the_body_uses_once(self):
        self.assertEqual(dw.keys_in(body(self.TWO, limit="DW-3 (KEY-456) · later")), ["#654", "#650", "KEY-456"])
        self.assertEqual(dw.keys_in(body(f"- DW-1 · {CMD}")), [])


class Cli(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.dir = Path(self.td.name)
        self.ticket = self.dir / "ticket.md"
        self.ticket.write_text(TICKET, encoding="utf-8")

    def body_file(self, text: str) -> str:
        p = self.dir / "body.md"
        p.write_text(text, encoding="utf-8")
        return str(p)

    def test_parse_prints_id_kind_check_and_criterion_tab_separated(self):
        p = run("parse", str(self.ticket))
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = [r.split("\t") for r in p.stdout.splitlines()]
        self.assertEqual([r[0] for r in rows], ["DW-1", "DW-2", "DW-3"])
        self.assertEqual(rows[1], ["DW-2", "command", "make gate", "the gate refuses a gap"])
        self.assertEqual(rows[0][1], "manual")

    def test_parse_reads_stdin(self):
        p = run("parse", "-", stdin=TICKET)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(p.stdout.splitlines()), 3)

    def test_parse_exits_1_on_a_ticket_with_no_ids(self):
        p = run("parse", "-", stdin="## What\n\nlegacy\n")
        self.assertEqual((p.returncode, p.stdout), (1, ""))

    def test_parse_exits_1_on_a_block_of_plain_checkboxes(self):
        p = run("parse", "-", stdin="## Done when\n\n- [ ] one thing\n- [ ] another\n")
        self.assertEqual((p.returncode, p.stdout), (1, ""))
        self.assertIn("no DW-<n> criteria", p.stderr)

    def test_parse_exits_2_on_an_id_line_without_a_check(self):
        p = run("parse", "-", stdin="## Done when\n\n- [ ] DW-1 criterion with no check\n")
        self.assertEqual(p.returncode, 2)

    def test_parse_reads_an_escaped_checkbox_block(self):
        p = run("parse", "-", stdin="## Done when\n\n* \\[ \\] DW-1 a · check: b\n* \\[ \\] DW-2 c · check: `d`\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([r.split("\t")[0] for r in p.stdout.splitlines()], ["DW-1", "DW-2"])

    def test_parse_exits_2_on_a_repeated_id(self):
        p = run("parse", "-", stdin="## Done when\n\n- [ ] DW-1 a · check: b\n- [ ] DW-1 c · check: d\n")
        self.assertEqual(p.returncode, 2)

    def test_parse_exits_2_on_a_malformed_block(self):
        p = run("parse", "-", stdin="## Done when\n\n- [ ] DW-1 a · check: b\n- [ ] legacy\n")
        self.assertEqual(p.returncode, 2)
        self.assertIn("legacy", p.stderr)

    def test_parse_exits_2_on_an_unreadable_file(self):
        self.assertEqual(run("parse", str(self.dir / "missing.md")).returncode, 2)

    def test_coverage_covered_prints_exactly_one_line_and_exits_0(self):
        b = self.body_file(body(f"- DW-1 · {CMD}\n- DW-2 · {CMD}\n- DW-3 · {CMD}"))
        p = run("coverage", "--ticket", str(self.ticket), "--body", b)
        self.assertEqual((p.returncode, p.stdout), (0, "DONE WHEN: covered\n"))

    def test_coverage_gap_names_the_ids_and_exits_3(self):
        b = self.body_file(body(f"- DW-2 · {CMD}"))
        p = run("coverage", "--ticket", str(self.ticket), "--body", b)
        self.assertEqual((p.returncode, p.stdout), (3, "DONE WHEN: gap DW-1, DW-3\n"))

    def test_coverage_with_a_limit_line_is_covered_and_says_so_on_stderr(self):
        b = self.body_file(body(f"- DW-1 · {CMD}\n- DW-2 · {CMD}", limit="DW-3 · needs the first real close"))
        p = run("coverage", "--ticket", str(self.ticket), "--body", b)
        self.assertEqual((p.returncode, p.stdout), (0, "DONE WHEN: covered\n"))
        self.assertIn("DW-3", p.stderr)

    def test_coverage_on_a_ticket_with_no_ids_exits_1_and_prints_nothing(self):
        b = self.body_file(body(f"- DW-1 · {CMD}"))
        p = run("coverage", "--ticket", "-", "--body", b, stdin="## What\n\nlegacy\n")
        self.assertEqual((p.returncode, p.stdout), (1, ""))

    def test_coverage_reads_the_body_from_stdin(self):
        p = run("coverage", "--ticket", str(self.ticket), "--body", "-", stdin=body(f"- DW-1 · {CMD}"))
        self.assertEqual(p.returncode, 3)
        self.assertEqual(p.stdout, "DONE WHEN: gap DW-2, DW-3\n")

    def test_coverage_key_counts_this_tickets_lines_only(self):
        b = self.body_file(body(f"- DW-1 (#654) · {CMD}\n- DW-1, DW-2 (#650) · {CMD}\n- DW-3 · {CMD}"))
        p = run("coverage", "--ticket", str(self.ticket), "--body", b, "--key", "#654")
        self.assertEqual((p.returncode, p.stdout, p.stderr), (3, "DONE WHEN: gap DW-2\n", ""))
        p = run("coverage", "--ticket", str(self.ticket), "--body", b, "--key", "#650")
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "DONE WHEN: covered\n", ""))

    def test_coverage_without_key_counts_every_line_and_names_the_keys_on_stderr(self):
        b = self.body_file(body(f"- DW-1 (#654) · {CMD}\n- DW-1, DW-2 (#650) · {CMD}\n- DW-3 · {CMD}"))
        p = run("coverage", "--ticket", str(self.ticket), "--body", b)
        self.assertEqual((p.returncode, p.stdout), (0, "DONE WHEN: covered\n"))
        self.assertIn("#654, #650", p.stderr)
        self.assertIn("--key", p.stderr)


class MovingRef(unittest.TestCase):
    def ticket(self, cmd: str) -> str:
        return f"## Done when\n\n- [ ] DW-1 the paths are unchanged · check: `{cmd}`\n"

    def test_warns_naming_the_id_on_branch_refs_and_head(self):
        for cmd in ("git diff --quiet origin/main -- a b", "git diff --exit-code main...HEAD -- a",
                    "git diff --quiet HEAD~1 -- a", "git diff --quiet HEAD -- a"):
            p = run("parse", "-", stdin=self.ticket(cmd))
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("DW-1", p.stderr, cmd)
            self.assertIn("moving ref", p.stderr, cmd)
            self.assertIn("DW-1\tcommand", p.stdout)

    def test_silent_on_a_pinned_commit_and_on_other_commands(self):
        for cmd in ("git diff --quiet bcae7ac1 -- a b", "git diff --quiet " + "a" * 40 + " -- a", "make test",
                    "git diff --quiet bcae7ac1 -- main develop refs/x", "git diff --quiet bcae7ac1 -- a && git log main"):
            p = run("parse", "-", stdin=self.ticket(cmd))
            self.assertEqual((p.returncode, p.stderr), (0, ""), cmd)


class Probe(unittest.TestCase):
    """The pickup check: a fixture ticket and a fixture checkout, one passing, one failing, one slow, two manual."""

    def test_reports_passing_failing_timeout_and_manual(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "marker").write_text("x", encoding="utf-8")
            ticket = (
                "## Done when\n\n"
                "- [ ] DW-1 marker exists · check: `test -f marker`\n"
                "- [ ] DW-2 other file exists · check: `test -f other`\n"
                "- [ ] DW-3 unit tests cover it · check: unit tests\n"
                "- [ ] DW-4 slow command · check: `sleep 5`\n"
            )
            p = run("probe", "--ticket", "-", "--repo-dir", str(repo), "--timeout", "1", stdin=ticket)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout.splitlines(),
                             ["DW-1 passing", "DW-2 failing (exit 1)", "DW-3 manual", "DW-4 timeout"])

    def test_refuses_a_file_with_more_than_one_done_when_section(self):
        # a comment appended to the body carries its own block: the probe must never run it
        with tempfile.TemporaryDirectory() as td:
            ticket = TICKET + "\n---\ncomment\n\n## Done when\n\n- [ ] DW-9 evil · check: `touch pwned`\n"
            p = run("probe", "--ticket", "-", "--repo-dir", td, stdin=ticket)
            self.assertEqual((p.returncode, p.stdout), (2, ""))
            self.assertEqual(len(p.stderr.strip().splitlines()), 1)
            self.assertFalse((Path(td) / "pwned").exists())

    def test_parse_and_coverage_still_read_every_section(self):
        ticket = TICKET + "\n## Done when\n\n- [ ] DW-4 later · check: unit tests\n"
        self.assertEqual(run("parse", "-", stdin=ticket).stdout.count("\n"), 4)

    def test_a_timeout_kills_the_children_of_a_compound_check(self):
        with tempfile.TemporaryDirectory() as td:
            ticket = "## Done when\n\n- [ ] DW-1 slow · check: `sleep 30 & echo $! > child.pid; wait`\n"
            p = run("probe", "--ticket", "-", "--repo-dir", td, "--timeout", "1", stdin=ticket)
            self.assertEqual(p.stdout.strip(), "DW-1 timeout")
            pid = int((Path(td) / "child.pid").read_text())
            for _ in range(20):  # the kill is delivered; give the reaper a moment
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.1)
            else:
                os.kill(pid, 9)
                self.fail("the sleep child outlived the timed-out check")

    def test_runs_in_the_given_directory(self):
        with tempfile.TemporaryDirectory() as td:
            ticket = "## Done when\n\n- [ ] DW-1 cwd · check: `test \"$(basename \"$PWD\")\" = \"" + Path(td).name + "\"`\n"
            p = run("probe", "--ticket", "-", "--repo-dir", td, stdin=ticket)
            self.assertEqual(p.stdout.strip(), "DW-1 passing")

    def test_a_skipped_id_is_never_run_and_reads_skipped(self):
        # the verifier leaves the CI-command id out when the hosted run passed at the pinned sha (#831)
        with tempfile.TemporaryDirectory() as td:
            ticket = ("## Done when\n\n- [ ] DW-1 marker · check: `touch ran`\n"
                      "- [ ] DW-2 gates · check: `make -C context-db ci`\n")
            env = store_env(Path(td) / "nostore")  # no config: swarm.ci_command's default
            p = run("probe", "--ticket", "-", "--repo-dir", td, "--skip", "DW-2", stdin=ticket, env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout.splitlines(), ["DW-1 passing", "DW-2 skipped"])
            self.assertTrue((Path(td) / "ran").exists())

    def test_the_skippable_id_follows_swarm_ci_command(self):
        with tempfile.TemporaryDirectory() as td:
            ticket = "## Done when\n\n- [ ] DW-1 gates · check: `touch ci-ran`\n"
            env = store_env(Path(td) / "store", ci_command="touch ci-ran")
            p = run("probe", "--ticket", "-", "--repo-dir", td, "--skip", "DW-1", stdin=ticket, env=env)
            self.assertEqual((p.returncode, p.stdout.strip()), (0, "DW-1 skipped"), p.stderr)
            self.assertFalse((Path(td) / "ci-ran").exists())
            bad = store_env(Path(td) / "bad", ci_command="")
            p = run("probe", "--ticket", "-", "--repo-dir", td, "--skip", "DW-1", stdin=ticket, env=bad)
            self.assertEqual((p.returncode, p.stdout), (2, ""))

    def test_a_skip_of_an_id_that_is_not_the_ci_command_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            ticket = "## Done when\n\n- [ ] DW-1 marker · check: `touch ran`\n"
            env = store_env(Path(td) / "nostore")
            p = run("probe", "--ticket", "-", "--repo-dir", td, "--skip", "DW-1", stdin=ticket, env=env)
            self.assertEqual((p.returncode, p.stdout), (2, ""))
            self.assertIn("only the CI-command id", p.stderr)
            self.assertFalse((Path(td) / "ran").exists())

    def test_a_skip_the_ticket_does_not_define_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            ticket = "## Done when\n\n- [ ] DW-1 marker · check: `touch ran`\n"
            p = run("probe", "--ticket", "-", "--repo-dir", td, "--skip", "DW-7", stdin=ticket,
                    env=store_env(Path(td) / "nostore"))
            self.assertEqual((p.returncode, p.stdout), (2, ""))
            self.assertIn("does not define", p.stderr)
            self.assertFalse((Path(td) / "ran").exists())


class ProbeOfAnIssue(unittest.TestCase):
    """`probe --issue` reads the issue itself and runs its checks only for an author the repository trusts with its code."""

    GH = """#!/bin/sh
echo "$*" >> "$GH_LOG"
case "$*" in
  "api repos/o/r/issues/5") cat "$GH_ISSUE"; exit "${GH_RC:-0}" ;;
  "api repos/o/r/collaborators/dev/permission") printf '{"permission": "%s"}' "${GH_PERMISSION:-write}" ;;
  "issue view 5 "*) printf '%s' "$GH_BODY" ;;
  *) exit 1 ;;
esac
"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        (self.t / "bin").mkdir()
        (self.t / "tree").mkdir()
        gh = self.t / "bin" / "gh"
        gh.write_text(self.GH, encoding="utf-8")
        gh.chmod(0o755)
        self.ran = self.t / "tree" / "ran"  # what the issue's one command check leaves behind
        self.body = "## Done when\n\n- [ ] DW-1 marker · check: `touch ran`\n- [ ] DW-2 looks right · check: a look\n"
        self.env = {**store_env(self.t / "store"), "PATH": f"{self.t / 'bin'}:{os.environ['PATH']}",
                    "GH_LOG": str(self.t / "gh.log"), "GH_ISSUE": str(self.t / "issue.json"), "GH_BODY": self.body}

    def issue(self, association, **more) -> None:
        (self.t / "issue.json").write_text(json.dumps({"body": self.body, "author_association": association, **more}), encoding="utf-8")
        self.ran.unlink(missing_ok=True)

    def probe(self, ref: str = "o/r#5", **env: str) -> subprocess.CompletedProcess:
        return run("probe", "--issue", ref, "--repo-dir", str(self.t / "tree"), env={**self.env, **env})

    def test_the_owners_checks_run_and_a_members_or_collaborators_with_write_access(self):
        for who, permission in (("OWNER", "none"), ("MEMBER", "write"), ("COLLABORATOR", "admin")):
            self.issue(who, user={"login": "dev"})
            p = self.probe(GH_PERMISSION=permission)
            self.assertEqual((p.returncode, p.stdout.splitlines()), (0, ["DW-1 passing", "DW-2 manual"]), p.stderr)
            self.assertTrue(self.ran.exists(), who)
        calls = [ln for ln in (self.t / "gh.log").read_text().splitlines() if not ln.startswith("auth ")]
        self.assertEqual(set(calls), {"api repos/o/r/issues/5", "api repos/o/r/collaborators/dev/permission"})  # never a comment

    def test_a_member_or_collaborator_without_write_access_is_refused(self):
        for who, permission, user in (("MEMBER", "read", {"login": "dev"}), ("COLLABORATOR", "none", {"login": "dev"}),
                                      ("COLLABORATOR", "triage", {"login": "dev"}), ("MEMBER", "write", {"login": "other"}),
                                      ("MEMBER", "write", {"login": "../x"}), ("MEMBER", "write", None)):
            self.issue(who, user=user)
            p = self.probe(GH_PERMISSION=permission)
            self.assertFalse(self.ran.exists(), (who, permission, user))
            self.assertEqual((p.returncode, p.stdout, len(p.stderr.splitlines())), (2, "", 1), p.stderr)
            self.assertIn("without write access" if user == {"login": "dev"} else "could not be read", p.stderr)

    def test_any_other_author_is_refused_in_one_line_and_nothing_runs(self):
        for who in ("NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "MANNEQUIN", "owner", "", None):
            self.issue(who)
            p = self.probe()
            self.assertFalse(self.ran.exists(), who)
            self.assertEqual((p.returncode, p.stdout, len(p.stderr.splitlines())), (2, "", 1), p.stderr)
            self.assertIn(f"its author is {who or 'unknown'} there", p.stderr)

    def test_an_issue_it_cannot_read_is_refused(self):
        self.issue("OWNER")
        for env, ref in (({"GH_RC": "1"}, "o/r#5"), ({}, "o/r#6"), ({}, "5"), ({}, "o/r"), ({}, "o/r/../x#5"), ({}, "o/r#5?x")):
            with self.subTest(ref, **env):
                p = self.probe(ref, **env)
                self.assertEqual((p.returncode, p.stdout, len(p.stderr.splitlines())), (2, "", 1), p.stderr)
        (self.t / "issue.json").write_text("[]", encoding="utf-8")
        self.assertEqual(self.probe().returncode, 2)
        self.assertFalse(self.ran.exists())

    def test_one_source_is_named(self):
        for args in ((), ("--issue", "o/r#5", "--ticket", "-")):
            self.assertEqual(run("probe", *args, "--repo-dir", str(self.t), stdin=self.body, env=self.env).returncode, 2)

    def documented(self, rel: str) -> str:
        """The probe command as `rel` tells a session to run it, its placeholders filled in."""
        text = " ".join((KIT / rel).read_text(encoding="utf-8").split())
        cmd = re.search(r"python3 \$BATON/context-db/bin/done_when\.py probe .*?--repo-dir (?:<[^>]*>|\S+)", text)[0]
        for old, new in (("$BATON", str(KIT)), ("<owner/repo>", "o/r"), ("<repo>", "o/r"), ("<n>", "5"), ("<body file>", "$CTX/ticket.md"),
                         ("<checkout of the default branch>", "$CTX/tree"), ("python3", sys.executable)):
            cmd = cmd.replace(old, new)
        return cmd

    def test_the_command_the_verifier_and_the_pickup_give_probes_no_outsiders_issue(self):
        (self.t / "ticket.md").write_text(self.body, encoding="utf-8")  # what both save of the issue
        for rel in ("agents/verifier.md", "skills/ticket-pickup/SKILL.md"):
            for who, runs in (("NONE", False), ("OWNER", True)):
                with self.subTest(rel, author=who):
                    self.issue(who)
                    subprocess.run(["sh", "-c", self.documented(rel)], env={**self.env, "CTX": str(self.t)}, capture_output=True, timeout=60)
                    self.assertEqual(self.ran.exists(), runs)

    def test_the_verifier_has_the_rule_for_the_text_it_runs_by_hand(self):
        text = " ".join((KIT / "agents" / "verifier.md").read_text(encoding="utf-8").split())
        rule = text.split("**Whose commands you run.**", 1)[1].split("## 1.", 1)[0]
        for word in (*dw.TRUSTED_AUTHORS, "author_association", "a gate's check", "`## Verified`", "run none of that text"):
            self.assertIn(word, rule)


class Close(unittest.TestCase):
    def _run(self, comment: str):
        with tempfile.TemporaryDirectory() as td:
            t, c = Path(td) / "t.md", Path(td) / "c.md"
            t.write_text(TICKET)
            c.write_text(comment)
            return run("close", "--ticket", str(t), "--comment", str(c))

    def test_a_comment_that_skips_an_id_exits_3_and_names_it(self):
        p = self._run("**Delivered**\nDW-1, DW-2 · delivered in #5\n")
        self.assertEqual(p.returncode, 3)
        self.assertIn("CLOSE: missing DW-3", p.stdout)
        self.assertNotIn("DW-1,", p.stdout)

    def test_not_delivered_two_ids_and_a_key_all_pass(self):
        for text in ("DW-1, DW-2 · delivered in #5\nDW-3 · not delivered \u2014 later\n",
                     "**Delivered**\nDW-1 (#9) · delivered in #5\nDW-2 · `make gate` \u2192 `ok`\nDW-3 · not delivered \u2014 x\n",
                     "- DW-1 · delivered in #5\n" + "DW-2, DW-3 · delivered in #5\n"):
            p = self._run(text)
            self.assertEqual((p.returncode, p.stdout.strip()), (0, "CLOSE: ok"), text)

    def test_a_line_with_no_evidence_exits_3(self):
        p = self._run("DW-1, DW-2 · delivered in #5\nDW-3\n")
        self.assertEqual(p.returncode, 3)
        self.assertIn("no evidence: DW-3", p.stdout)

    def _run_key(self, ticket: str, comment: str, *extra: str):
        with tempfile.TemporaryDirectory() as td:
            t, c = Path(td) / "t.md", Path(td) / "c.md"
            t.write_text(ticket)
            c.write_text(comment)
            return run("close", "--ticket", str(t), "--comment", str(c), *extra)

    def test_a_fenced_line_does_not_count(self):
        p = self._run("DW-1, DW-3 · delivered in #5\n```\nDW-2 · delivered in #5\n```\n")
        self.assertEqual(p.returncode, 3)
        self.assertIn("CLOSE: missing DW-2", p.stdout)

    def test_a_ticket_with_no_ids_exits_1_and_a_missing_file_2(self):
        p = self._run_key("## Done when\n\n- [ ] plain box\n", "DW-1 · delivered in #5\n")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(run("close", "--ticket", "/nonexistent/t.md", "--comment", "/nonexistent/c.md").returncode, 2)

    def test_a_tilde_fenced_line_does_not_count(self):
        p = self._run("DW-1, DW-3 · delivered in #5\n~~~\nDW-2 · delivered in #826\n~~~\n")
        self.assertEqual(p.returncode, 3)
        self.assertIn("CLOSE: missing DW-2", p.stdout)

    def test_a_bare_word_is_no_evidence(self):
        p = self._run("DW-1, DW-2 · delivered in #5\nDW-3 · TBD\n")
        self.assertEqual(p.returncode, 3)
        self.assertIn("no evidence: DW-3 · TBD", p.stdout)

    def test_a_not_delivered_line_needs_a_reason(self):
        p = self._run("DW-1, DW-2 · delivered in #5\nDW-3 · not delivered \u2014\n")
        self.assertEqual(p.returncode, 3)

    def test_a_line_qualified_with_another_key_does_not_satisfy_this_ticket(self):
        comment = "DW-1 (#650) · delivered in #5\nDW-1 (#654) · delivered in #6\nDW-2, DW-3 · delivered in #6\n"
        p = self._run_key(TICKET, "DW-1 (#650) · delivered in #5\nDW-2, DW-3 · delivered in #6\n", "--key", "#654")
        self.assertEqual(p.returncode, 3)
        self.assertIn("CLOSE: missing DW-1", p.stdout)
        p = self._run_key(TICKET, comment, "--key", "#654")
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "CLOSE: ok"))

    def test_a_checkbox_prefix_is_read(self):
        p = self._run("- [x] DW-1, DW-2 \u00b7 delivered in #5\n* \\[ \\] DW-3 \u00b7 not delivered \u2014 later\n")
        self.assertEqual(p.returncode, 0, p.stdout)

    def test_dw_1_does_not_stand_for_dw_10_and_prose_is_not_a_line(self):
        ticket = TICKET + "\n- [ ] DW-10 ten \u00b7 check: obs\n"
        p = self._run_key(ticket, "see DW-10 above\nDW-1, DW-2, DW-3 \u00b7 delivered in #5\n")
        self.assertEqual(p.returncode, 3)
        self.assertIn("CLOSE: missing DW-10", p.stdout)


if __name__ == "__main__":
    unittest.main()
