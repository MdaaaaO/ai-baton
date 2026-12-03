"""tracker_post.py (#795): the check exit contract, the guard, the duplicate skip, the edit read-back, and the
tracker skills' one-line citation instead of the public-text-check exit codes. Stub checkers and a stub `gh`.
Stdlib unittest."""
from __future__ import annotations
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / "bin"
SKILLS = Path(__file__).resolve().parents[2] / "skills"
sys.path.insert(0, str(BIN))

import tracker_post as tp  # noqa: E402

REPO = "widget-forge/catalog"

# a stub `gh`: state in $STUB_STATE (json); `issue edit` applies only when state["apply_edit"] is true
GH_STUB = r'''#!/usr/bin/env python3
import json, os, sys
p = os.environ["STUB_STATE"]
s = json.load(open(p))
a = sys.argv[1:]
s.setdefault("calls", []).append(a)
def save():
    json.dump(s, open(p, "w"))
if a[:2] == ["api", "user"]:
    print(s["login"])
elif a[:2] == ["issue", "view"]:
    print(json.dumps({k: s["issue"][k] for k in a[a.index("--json") + 1].split(",")}))
elif a[:2] == ["issue", "comment"]:
    print("https://example.test/c/new")
elif a[:2] == ["issue", "edit"] and s.get("apply_edit"):
    i = s["issue"]
    for n, t in enumerate(a):
        if t == "--add-label": i["labels"].append({"name": a[n + 1]})
        if t == "--title": i["title"] = a[n + 1]
save()
'''


def checker(code: int, out: str = "") -> list[str]:
    return [sys.executable, "-c", f"import sys; print({out!r}); sys.exit({code})"]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        gh = d / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)
        self.state = d / "state.json"
        self.file = d / "body.md"
        self.file.write_text("Next step: ship it\n")
        env = patch.dict(os.environ, {"PATH": f"{d}{os.pathsep}{os.environ['PATH']}", "STUB_STATE": str(self.state)})
        env.start()
        self.addCleanup(env.stop)
        k = patch.object(tp, "_kind", return_value="github")
        k.start()
        self.addCleanup(k.stop)
        self.set_state()

    def set_state(self, **kw):
        s = {"login": "me", "apply_edit": False,
             "issue": {"state": "OPEN", "assignees": [], "title": "feat: thing (#9)", "labels": [], "body": "old",
                       "comments": []}}
        s["issue"].update(kw.pop("issue", {}))
        s.update(kw)
        self.state.write_text(json.dumps(s))

    def calls(self):
        return json.loads(self.state.read_text()).get("calls", [])

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = tp.main(list(argv))
        return rc, out.getvalue(), err.getvalue()


TICK_STUB = r'''#!/usr/bin/env python3
import json, os, sys
p = os.environ["STUB_STATE"]
s = json.load(open(p))
a = sys.argv[1:]
s.setdefault("calls", []).append(a)
if a[:2] == ["pr", "view"]:
    print(json.dumps({"body": s["pr_body"], "state": s.get("pr_state", "MERGED"),
                      "mergedAt": s.get("merged_at", "2026-12-02T10:00:00Z")}))
elif a[:2] == ["issue", "view"]:
    s["views"] = s.get("views", 0) + (a[2] == "50")
    if s.get("race") and a[2] == "50" and s["views"] == 2:
        s["bodies"]["50"] += "- [ ] #99 raced in\\n"
    print(json.dumps({"body": s["bodies"][a[2]], "state": s.get("child_state", "CLOSED")}))
elif a[:2] == ["issue", "edit"]:
    s["bodies"][a[2]] = open(a[a.index("--body-file") + 1]).read()
json.dump(s, open(p, "w"))
'''


class Tick(Base):
    def setUp(self):
        super().setUp()
        (Path(self.tmp.name) / "gh").write_text(TICK_STUB)

    def tick_state(self, pr_body, parent, child="Parent: #50\n"):
        self.state.write_text(json.dumps({"pr_body": pr_body, "bodies": {"12": child, "50": parent}}))

    def bodies(self):
        return json.loads(self.state.read_text())["bodies"]

    def run_tick(self):
        return self.run_main("tick", "--repo", REPO, "--pr", "7")

    def test_a_tick_for_12_changes_only_the_12_line(self):
        parent = "- [ ] #123 other\n- [ ] #12 this\n- [ ] #1234 more\n"
        self.tick_state("Closes #12\n", parent)
        rc, out, _ = self.run_tick()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.bodies()["50"], "- [ ] #123 other\n- [x] #12 this\n- [ ] #1234 more\n")
        self.assertNotIn("LAST CHILD", out)

    def test_the_child_comes_from_the_pr_closes_line_and_none_is_refused(self):
        self.tick_state("Fixes the thing\n", "- [ ] #12 this\n")
        rc, _, err = self.run_tick()
        self.assertEqual(rc, 5)
        self.assertIn("Closes", err)
        self.assertEqual(self.bodies()["50"], "- [ ] #12 this\n")
        self.assertFalse([c for c in self.calls() if c[:2] == ["issue", "edit"]])

    def test_the_last_open_box_prints_last_child_and_closes_nothing(self):
        self.tick_state("Closes #12\n", "- [x] #11 done\n- [ ] #12 this\n")
        rc, out, _ = self.run_tick()
        self.assertEqual(rc, 0)
        self.assertIn("LAST CHILD", out)
        self.assertFalse([c for c in self.calls() if "close" in c[:2] or c[:2] == ["issue", "close"]])

    def test_the_parent_line_may_sit_mid_line_after_links(self):
        self.tick_state("Closes #12\n", "- [ ] #12 this\n", "**Links** \u2014 Parent: #50 \u00b7 Related: #9\n")
        rc, out, _ = self.run_tick()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.bodies()["50"], "- [x] #12 this\n")

    def run_no_pr(self, *extra):
        return self.run_main("tick", "--repo", REPO, "--no-pr", *extra)

    def test_no_pr_ticks_the_box_of_a_closed_child(self):
        self.tick_state("", "- [ ] #11 a\n- [ ] #12 this\n")
        rc, out, err = self.run_no_pr("--child", "12")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.bodies()["50"], "- [ ] #11 a\n- [x] #12 this\n")
        self.assertFalse([c for c in self.calls() if c[:2] == ["pr", "view"]])

    def test_no_pr_on_the_last_box_prints_last_child(self):
        self.tick_state("", "- [x] #11 a\n- [ ] #12 this\n")
        self.assertIn("LAST CHILD", self.run_no_pr("--child", "12")[1])

    def test_no_pr_refuses_an_open_child(self):
        self.tick_state("", "- [ ] #12 this\n")
        s = json.loads(self.state.read_text())
        s["child_state"] = "OPEN"
        self.state.write_text(json.dumps(s))
        rc, _, err = self.run_no_pr("--child", "12")
        self.assertEqual(rc, 5)
        self.assertIn("not closed", err)
        self.assertFalse([c for c in self.calls() if c[:2] == ["issue", "edit"]])

    def test_pr_and_no_pr_exclude_each_other_and_one_is_required(self):
        self.tick_state("Closes #12\n", "- [ ] #12 this\n")
        self.assertEqual(self.run_main("tick", "--repo", REPO, "--pr", "7", "--no-pr", "--child", "12")[0], 2)
        self.assertEqual(self.run_main("tick", "--repo", REPO)[0], 2)
        self.assertEqual(self.run_no_pr()[0], 2)
        self.assertEqual(self.calls(), [])

    def test_a_lower_case_parent_reference_is_read(self):
        self.tick_state("Closes #12\n", "- [ ] #12 this\n", "parent: #50\n")
        self.assertEqual(self.run_tick()[0], 0)

    def test_two_differing_parents_are_refused(self):
        self.tick_state("Closes #12\n", "- [ ] #12 this\n", "Parent: #50\nsee also Parent: #51\n")
        self.assertEqual(self.run_tick()[0], 5)

    def test_an_escaped_box_is_ticked_and_an_escaped_open_sibling_blocks_last_child(self):
        self.tick_state("Closes #12\n", "- [ ] #11 a\n* \\[ \\] #12 this\n* \\[ \\] #13 b\n")
        rc, out, _ = self.run_tick()
        self.assertEqual(rc, 0, out)
        self.assertIn("* \\[x\\] #12 this", self.bodies()["50"])
        self.assertNotIn("LAST CHILD", out)
        self.tick_state("Closes #12\n", "* \\[ \\] #12 this\n* \\[ \\] #13 b\n")
        self.assertNotIn("LAST CHILD", self.run_tick()[1])

    def test_every_closing_keyword_form_names_the_child(self):
        for body in ("fixes #12", "Resolved: #12", "text, CLOSED #12 here", f"closes {REPO}#12",
                     f"Fix https://github.com/{REPO}/issues/12"):
            self.tick_state(body + "\n", "- [ ] #12 this\n")
            rc, out, err = self.run_tick()
            self.assertEqual(rc, 0, (body, err))

    def test_a_fenced_quoted_or_foreign_reference_is_no_child(self):
        for body in ("```\nCloses #12\n```", "> Closes #12", "Closes other/repo#12", "Related #12"):
            self.tick_state(body + "\n", "- [ ] #12 this\n")
            self.assertEqual(self.run_tick()[0], 5, body)

    def test_an_unmerged_pr_is_refused(self):
        self.tick_state("Closes #12\n", "- [ ] #12 this\n")
        s = json.loads(self.state.read_text())
        s.update(pr_state="OPEN", merged_at=None)
        self.state.write_text(json.dumps(s))
        rc, _, err = self.run_tick()
        self.assertEqual(rc, 5)
        self.assertIn("not merged", err)
        self.assertFalse([c for c in self.calls() if c[:2] == ["issue", "edit"]])

    def test_a_parent_changed_since_the_read_is_not_overwritten(self):
        self.tick_state("Closes #12\n", "- [ ] #12 this\n")
        s = json.loads(self.state.read_text())
        s["race"] = True
        self.state.write_text(json.dumps(s))
        rc, _, err = self.run_tick()
        self.assertEqual(rc, 7)
        self.assertIn("changed since", err)
        self.assertFalse([c for c in self.calls() if c[:2] == ["issue", "edit"]])

    def test_no_matching_open_line_is_refused(self):
        self.tick_state("Closes #12\n", "- [ ] #123 other\n")
        rc, _, _ = self.run_tick()
        self.assertEqual(rc, 5)


class CheckContract(Base):
    def run_check(self, ev, pt, ln=None):
        ln = ln or checker(0, "LENGTH: ok")
        with patch.object(tp, "EVIDENCE", ev), patch.object(tp, "PUBLIC_TEXT", pt), patch.object(tp, "LENGTH", ln):
            return self.run_main("check", str(self.file), "--repo", REPO, "--surface", "comment")

    def test_all_clean_is_0_and_prints_the_length_line(self):
        rc, out, _ = self.run_check(checker(0), checker(0))
        self.assertEqual(rc, 0)
        self.assertIn("LENGTH: ok", out)

    def test_evidence_exit_3_is_a_rewrite_1(self):
        self.assertEqual(self.run_check(checker(3), checker(0))[0], 1)

    def test_public_text_hit_is_1(self):
        self.assertEqual(self.run_check(checker(0), checker(1))[0], 1)

    def test_unreadable_is_2_and_beats_a_rewrite(self):
        self.assertEqual(self.run_check(checker(2), checker(0))[0], 2)
        self.assertEqual(self.run_check(checker(3), checker(2))[0], 2)

    def test_store_not_loaded_is_3(self):
        self.assertEqual(self.run_check(checker(0), checker(3))[0], 3)

    def test_length_over_never_changes_the_exit(self):
        rc, out, _ = self.run_check(checker(0), checker(0), checker(0, "LENGTH: over (999 words, budget 80)"))
        self.assertEqual(rc, 0)
        self.assertIn("LENGTH: over", out)

    def test_missing_file_is_2(self):
        with patch.object(tp, "EVIDENCE", checker(0)):
            rc, _, _ = self.run_main("check", "/nonexistent/x.md", "--repo", REPO, "--surface", "comment")
        self.assertEqual(rc, 2)


class CheckWithoutRepo(Base):
    def test_no_repo_skips_public_text_and_maps_the_others(self):
        boom = [sys.executable, "-c", "import sys; sys.exit(9)"]
        with patch.object(tp, "EVIDENCE", checker(0)), patch.object(tp, "PUBLIC_TEXT", boom), \
                patch.object(tp, "LENGTH", checker(0, "LENGTH: ok")):
            rc, out, _ = self.run_main("check", str(self.file), "--surface", "comment")
        self.assertEqual(rc, 0)
        self.assertIn("public-text check skipped", out)
        with patch.object(tp, "EVIDENCE", checker(3)), patch.object(tp, "PUBLIC_TEXT", boom), \
                patch.object(tp, "LENGTH", checker(0)):
            self.assertEqual(self.run_main("check", str(self.file), "--surface", "comment")[0], 1)


class Guard(Base):
    def guard(self, purpose, *extra):
        return self.run_main("guard", "9", "--repo", REPO, "--for", purpose, *extra)

    def test_open_ticket_passes(self):
        self.assertEqual(self.guard("comment")[0], 0)

    def test_closed_refused_for_comment_and_claim(self):
        self.set_state(issue={"state": "CLOSED"})
        self.assertEqual(self.guard("comment")[0], 5)
        self.assertEqual(self.guard("claim")[0], 5)

    def test_close_of_a_closed_ticket_says_already_closed(self):
        self.set_state(issue={"state": "CLOSED"})
        rc, out, _ = self.guard("close")
        self.assertEqual((rc, out.strip()), (0, "ALREADY CLOSED"))

    def test_claim_refused_when_assigned_to_another_login(self):
        self.set_state(issue={"assignees": [{"login": "someone"}]})
        self.assertEqual(self.guard("claim")[0], 5)
        self.assertEqual(self.guard("comment")[0], 0)

    def test_claim_ok_when_assigned_to_me(self):
        self.set_state(issue={"assignees": [{"login": "me"}]})
        self.assertEqual(self.guard("claim")[0], 0)

    def test_title_text_required(self):
        self.assertEqual(self.guard("comment", "--title-has", "(#9)")[0], 0)
        self.assertEqual(self.guard("comment", "--title-has", "other thing")[0], 5)

    def test_other_tracker_kind_exits_4(self):
        with patch.object(tp, "_kind", return_value="jira"):
            rc, out, _ = self.guard("comment")
        self.assertEqual((rc, out.strip()), (4, "not applicable: jira"))


class Post(Base):
    def post(self):
        ok = checker(0)
        with patch.object(tp, "EVIDENCE", ok), patch.object(tp, "PUBLIC_TEXT", ok), patch.object(tp, "LENGTH", ok):
            return self.run_main("post", "9", "--repo", REPO, "--body-file", str(self.file))

    def test_duplicate_of_the_logins_last_comment_is_skipped(self):
        self.set_state(issue={"comments": [
            {"author": {"login": "me"}, "body": "Next step: ship it", "url": "https://example.test/c/1"}]})
        rc, out, _ = self.post()
        self.assertEqual(rc, 0)
        self.assertIn("SKIP duplicate https://example.test/c/1", out)
        self.assertFalse([c for c in self.calls() if c[:2] == ["issue", "comment"]])

    def test_a_new_body_is_posted_and_the_url_printed(self):
        self.set_state(issue={"comments": [
            {"author": {"login": "me"}, "body": "older text", "url": "https://example.test/c/1"}]})
        rc, out, _ = self.post()
        self.assertEqual(rc, 0)
        self.assertIn("https://example.test/c/new", out)
        self.assertEqual(len([c for c in self.calls() if c[:2] == ["issue", "comment"]]), 1)

    def test_another_logins_identical_comment_is_no_duplicate(self):
        self.set_state(issue={"comments": [
            {"author": {"login": "other"}, "body": "Next step: ship it", "url": "u"}]})
        self.assertIn("example.test/c/new", self.post()[1])

    def test_post_passes_title_has_to_the_guard(self):
        ok = checker(0)
        with patch.object(tp, "EVIDENCE", ok), patch.object(tp, "PUBLIC_TEXT", ok), patch.object(tp, "LENGTH", ok):
            rc, _, err = self.run_main("post", "9", "--repo", REPO, "--body-file", str(self.file),
                                       "--title-has", "other thing")
        self.assertEqual(rc, 5)
        self.assertIn("lacks", err)
        self.assertFalse([c for c in self.calls() if c[:2] == ["issue", "comment"]])

    def test_closed_ticket_posts_nothing(self):
        self.set_state(issue={"state": "CLOSED"})
        self.assertEqual(self.post()[0], 5)
        self.assertFalse([c for c in self.calls() if c[:2] == ["issue", "comment"]])


class PostOnAClosedTicket(Post):
    def post_for_close(self):
        ok = checker(0)
        with patch.object(tp, "EVIDENCE", ok), patch.object(tp, "PUBLIC_TEXT", ok), patch.object(tp, "LENGTH", ok):
            return self.run_main("post", "9", "--repo", REPO, "--body-file", str(self.file), "--for", "close")

    def posted(self):
        return [c for c in self.calls() if c[:2] == ["issue", "comment"]]

    def test_closed_refused_without_the_flag_posted_with_it(self):
        self.set_state(issue={"state": "CLOSED"})
        self.assertEqual(self.post()[0], 5)
        self.assertFalse(self.posted())
        rc, out, _ = self.post_for_close()
        self.assertEqual(rc, 0)
        self.assertIn("example.test/c/new", out)
        self.assertEqual(len(self.posted()), 1)

    def test_flag_with_the_same_last_comment_skips(self):
        self.set_state(issue={"state": "CLOSED", "comments": [
            {"author": {"login": "me"}, "body": "Next step: ship it", "url": "https://example.test/c/1"}]})
        rc, out, _ = self.post_for_close()
        self.assertEqual(rc, 0)
        self.assertIn("SKIP duplicate", out)
        self.assertFalse(self.posted())

    def test_failed_gh_write_is_6(self):
        self.set_state(issue={"state": "CLOSED"})
        gh = Path(self.tmp.name) / "gh"
        gh.write_text(GH_STUB.replace('print("https://example.test/c/new")', 'sys.exit(1)'))
        self.assertEqual(self.post_for_close()[0], 6)


class Edit(Base):
    def test_edit_that_applies_nothing_exits_non_zero(self):
        rc, _, err = self.run_main("edit", "9", "--repo", REPO, "--add-label", "bug")
        self.assertEqual(rc, 7)
        self.assertIn("label bug", err)

    def test_edit_with_no_change_is_a_bad_call_and_calls_no_gh(self):
        rc, _, err = self.run_main("edit", "9", "--repo", REPO)
        self.assertEqual(rc, 2)
        self.assertEqual(self.calls(), [])

    def test_applied_edit_reads_back_ok(self):
        self.set_state(apply_edit=True)
        rc, out, _ = self.run_main("edit", "9", "--repo", REPO, "--add-label", "bug", "--title", "new title")
        self.assertEqual(rc, 0)
        self.assertIn("read back ok", out)


class Help(Base):
    def test_help_exits_0_and_shows_the_contract(self):
        rc, out, _ = self.run_main("--help")
        self.assertEqual(rc, 0)
        self.assertIn("0 ok (post", out)
        for cmd in ("check", "guard", "post", "edit"):
            rc, out, _ = self.run_main(cmd, "--help")
            self.assertEqual(rc, 0, cmd)
            self.assertIn("exit", out, cmd)

    def test_help_carries_the_whole_exit_table(self):
        out = self.run_main("--help")[1]
        for code in ("4 not applicable", "5 guard refusal", "6 a gh read or write failed", "7 edit read-back"):
            self.assertIn(code, out)

    def test_a_bad_call_still_exits_2(self):
        self.assertEqual(self.run_main("guard")[0], 2)


class SkillsCiteTheScript(unittest.TestCase):
    SIX = ("ticket-update", "ticket-close", "ticket-open", "ticket-carousel", "ticket-pickup", "epic-decompose")

    def test_no_skill_spells_out_the_public_text_check_exit_codes(self):
        for name in self.SIX:
            t = " ".join((SKILLS / name / "SKILL.md").read_text(encoding="utf-8").split())
            for m in re.finditer(r"public-text-check", t):
                window = t[m.start():m.start() + 400]
                self.assertNotRegex(window, r"exit [0-3]", name)

    def test_update_and_close_cite_tracker_post_check(self):
        for name in ("ticket-update", "ticket-close"):
            t = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("tracker_post.py", t, name)


if __name__ == "__main__":
    unittest.main()
