"""skills/self-assessment/ledger.py — the update-ledger builder: placeholder detection, the `--page`
existence check, and the two `self_assessment.report` modes for a week file's missing report block.
Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import argparse
import importlib.util
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
sys.path.insert(0, str(KIT / "context-db" / "bin"))

import kb  # noqa: E402
import kit_profile  # noqa: E402

LEDGER_PATH = KIT / "skills" / "self-assessment" / "ledger.py"


def load_ledger():
    spec = importlib.util.spec_from_file_location("ledger", LEDGER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


LEDGER = load_ledger()

WEEK_FILE_WEEK = """---
title: Weekly update
type: self-assessment
domain: self-assessment
status: archived
updated: 2027-01-11
---

# Weekly update

## Shipped
- shipped a thing (evidence link)

## Learnings
- learned a thing
"""

LATTICE_WEEK = """---
title: Weekly update
type: self-assessment
domain: self-assessment
status: archived
updated: 2027-01-11
---

# Weekly update

## Shipped
- shipped a thing (evidence link)

## Report update

**What I worked on**
- shipped a thing (evidence link)

**Next week**
- do another thing
"""


class BlankStore(unittest.TestCase):
    """A test never reads the machine's store: kit_profile is pointed at a throw-away blank one (and the
    lru caches cleared) so `make_card`'s store-driven default mode is exercised without touching this
    machine's real env store."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env = Path(self.tmp.name) / "reference" / "env"
        self._saved = (kit_profile.ENV_DIR, kb.ENV)
        kit_profile.ENV_DIR = env
        kb.ENV = env
        kit_profile.env_config.cache_clear()
        kit_profile.load.cache_clear()
        kb.init_blank()

    def tearDown(self):
        kit_profile.ENV_DIR, kb.ENV = self._saved
        kit_profile.env_config.cache_clear()
        kit_profile.load.cache_clear()
        self.tmp.cleanup()

    def write_week(self, name: str, text: str) -> Path:
        p = Path(self.tmp.name) / name
        p.write_text(text, encoding="utf-8")
        return p


class MissingReportBlock(BlankStore):
    """`self_assessment.report` decides what a missing `## … update` heading means: expected (and
    harmless) in `week-file` mode, a real bug everywhere else."""

    def test_week_file_mode_falls_back_to_the_file_s_own_sections(self):
        week = self.write_week("2027-W01.md", WEEK_FILE_WEEK)
        err = io.StringIO()
        with redirect_stderr(err):
            card = LEDGER.make_card(week, mode="week-file")
        self.assertIn("week-file mode", err.getvalue())
        headings = [s["heading"] for s in card["sections"]]
        self.assertEqual(headings, ["Shipped", "Learnings"])

    def test_lattice_mode_errors_naming_the_heading(self):
        week = self.write_week("2027-W02.md", WEEK_FILE_WEEK)
        with self.assertRaises(SystemExit) as cm:
            LEDGER.make_card(week, mode="lattice")
        self.assertIn("## … update", str(cm.exception))
        self.assertIn("lattice", str(cm.exception))

    def test_lattice_mode_with_the_block_present_still_works(self):
        week = self.write_week("2027-W03.md", LATTICE_WEEK)
        card = LEDGER.make_card(week, mode="lattice")
        headings = [s["heading"] for s in card["sections"]]
        self.assertEqual(headings, ["What I worked on", "Next week"])

    def test_default_mode_comes_from_the_store(self):
        kb.save_config({**kb.load_config(), "self_assessment": {**kb.load_config().get("self_assessment", {}), "report": "week-file"}})
        kit_profile.env_config.cache_clear()
        kit_profile.load.cache_clear()
        week = self.write_week("2027-W04.md", WEEK_FILE_WEEK)
        err = io.StringIO()
        with redirect_stderr(err):
            card = LEDGER.make_card(week)  # no --mode: reads self_assessment.report
        self.assertIn("week-file mode", err.getvalue())
        self.assertEqual([s["heading"] for s in card["sections"]], ["Shipped", "Learnings"])

    def test_a_scaffold_comment_never_becomes_a_bullet(self):
        # the week-file fallback parses the file's own `## ` sections; a section left with the
        # scaffold's multi-line HTML comment (never filled in) must not turn into bullet text.
        week = self.write_week("2027-W05.md", (
            "---\ntitle: Weekly update\ntype: self-assessment\ndomain: self-assessment\n"
            "status: archived\nupdated: 2027-01-25\n---\n\n# Weekly update\n\n"
            "## Scope / Sources\n"
            "<!-- Quote self_assessment.scope verbatim, then list which self_assessment.sources were\n"
            "     swept this week and which were skipped and why. -->\n\n"
            "## Shipped\n- shipped a thing (evidence link)\n"
        ))
        err = io.StringIO()
        with redirect_stderr(err):
            card = LEDGER.make_card(week, mode="week-file")
        headings = [s["heading"] for s in card["sections"]]
        self.assertEqual(headings, ["Shipped"])  # "Scope / Sources" had no real content, so it's dropped
        for s in card["sections"]:
            for b in s["bullets"]:
                self.assertNotIn("Quote self_assessment.scope", b)


class OldCardsAreNotReJudged(BlankStore):
    """The local-path list widened (#799: the bare `scratchpad`, `/tmp/`, `~/`, `.claude/`). A card published before
    that is never re-judged by a later build, which would otherwise fail and unlink the output every time; a card
    the build just composed is still checked."""

    PATHY = "- reworked the scratch" + "pad flow\n- logs went to /" + "tmp/x\n"

    def week_text(self, first: str) -> str:
        return ("---\ntitle: Weekly update\ntype: self-assessment\ndomain: self-assessment\nstatus: archived\n"
                "updated: 2027-01-11\n---\n\n# Weekly update\n\n## Shipped\n" + first
                + "\n## Learnings\n- learned a thing\n\n## Next\n- do a thing\n")

    def build(self, page_cards: list[dict], week: Path) -> Path:
        import argparse
        import json
        page = Path(self.tmp.name) / "page.html"
        page.write_text('<html><body><script id="data" type="application/json">' + json.dumps(page_cards)
                        + "</script></body></html>", encoding="utf-8")
        out = Path(self.tmp.name) / "out.html"
        out.write_text("stale", encoding="utf-8")
        args = argparse.Namespace(page=str(page), init=False, week=[str(week)], out=str(out), tag="",
                                  mode="week-file", title="", eyebrow="", report_url="")
        with redirect_stderr(io.StringIO()):
            LEDGER.build(args)
        return out

    def test_an_old_card_with_a_widened_shape_does_not_fail_a_later_build(self):
        with redirect_stderr(io.StringIO()):
            old = LEDGER.make_card(self.write_week("2027-W01.md", self.week_text(self.PATHY)), mode="week-file")
        out = self.build([old], self.write_week("2027-W02.md", self.week_text("- shipped a thing\n")))
        self.assertTrue(out.is_file())
        self.assertNotEqual(out.read_text(encoding="utf-8"), "stale")

    def test_a_new_card_with_the_same_text_still_fails_and_leaves_no_output(self):
        with redirect_stderr(io.StringIO()):
            old = LEDGER.make_card(self.write_week("2027-W01.md", self.week_text("- shipped a thing\n")),
                                   mode="week-file")
        with self.assertRaises(SystemExit) as cm:
            self.build([old], self.write_week("2027-W02.md", self.week_text(self.PATHY)))
        self.assertIn("check failed", str(cm.exception))
        self.assertFalse((Path(self.tmp.name) / "out.html").exists())


class PlaceholderCheck(unittest.TestCase):
    """`check_html` used to look for one token (`{{`, the page's own unfilled template placeholder);
    a template placeholder that leaked into a week file's bullets (`<…>`, an ellipsis, `TBD`/`TODO`)
    passed straight through into the published ledger."""

    def page(self, cards: list[dict]) -> str:
        import json
        # same escape `build()` applies: `</` -> `<\/` so a bullet quoting "</script>" can't
        # terminate the data block early.
        payload = json.dumps(cards).replace("</", "<\\/")
        return (
            '<html><body><script id="data" type="application/json">'
            + payload
            + "</script></body></html>"
        )

    def card(self, bullet: str) -> dict:
        return {
            "id": "W09", "year": 2027, "dates": "x",
            "sections": [
                {"heading": "A", "bullets": [bullet]},
                {"heading": "B", "bullets": ["fine"]},
                {"heading": "C", "bullets": ["fine"]},
            ],
        }

    def test_angle_bracket_placeholder_is_flagged(self):
        problems = LEDGER.check_html(self.page([self.card("<one sentence describing the win>")]))
        self.assertTrue(any("placeholder" in p for p in problems), problems)

    def test_every_real_template_hint_is_still_flagged(self):
        # the narrowed regex from the previous round missed these — `…`, capitals, digits, an
        # apostrophe and a dot all fall outside `[a-z ,/:-]`. Broadened back to `<[^<>]+>` with
        # exclusions only for the specific allowed shapes (generic type / comparison / HTML tag).
        for bullet in (
            "<one sentence…>",
            "<Evidence link>",
            "<step 1's Monday>",
            "<1-2 sentences>",
            "<saved index.html>",
        ):
            problems = LEDGER.check_html(self.page([self.card(bullet)]))
            self.assertTrue(any("placeholder" in p for p in problems), (bullet, problems))

    def test_ellipsis_placeholder_is_flagged(self):
        problems = LEDGER.check_html(self.page([self.card("shipped the thing …")]))
        self.assertTrue(any("placeholder" in p for p in problems), problems)

    def test_tbd_and_todo_are_flagged(self):
        for bullet in ("TBD", "TODO: fill this in"):
            problems = LEDGER.check_html(self.page([self.card(bullet)]))
            self.assertTrue(any("placeholder" in p for p in problems), (bullet, problems))

    def test_a_mid_sentence_ellipsis_is_prose_not_a_placeholder(self):
        problems = LEDGER.check_html(self.page([self.card("waited on CI… then merged it")]))
        self.assertFalse(any("placeholder" in p for p in problems), problems)

    def test_ordinary_bullet_is_not_flagged(self):
        problems = LEDGER.check_html(self.page([self.card("shipped a thing (evidence link)")]))
        self.assertEqual([p for p in problems if "placeholder" in p], [])

    def test_legitimate_angle_bracket_bullets_are_not_flagged(self):
        for bullet in (
            "added Option<T> to the parser",
            "p99 < 200ms and > 50ms after the fix",
            "a bullet quoting </script> literally",
        ):
            problems = LEDGER.check_html(self.page([self.card(bullet)]))
            self.assertEqual([p for p in problems if "placeholder" in p], [], (bullet, problems))

    def test_an_old_published_card_with_such_a_bullet_never_blocks_a_later_build(self):
        # check_html is re-run over the WHOLE merged page on every build; an already-published card
        # is never re-audited for placeholders — only the id(s) `new_ids` names (the cards this run
        # just composed) are checked, so a historical bullet can never block every later build.
        old = self.card("added Option<T> to the parser")
        old["id"], old["year"] = "W01", 2027
        new = self.card("shipped a thing (evidence link)")
        new["id"], new["year"] = "W02", 2027
        problems = LEDGER.check_html(self.page([old, new]), new_ids={(2027, "W02")})
        self.assertEqual([p for p in problems if "placeholder" in p], [], problems)

    # `check_html` flagged any `{{` in the page; it now flags only the template's own placeholders, so a card
    # that quotes a mustache snippet is prose, while a left-over `{{RANGE}}` still blocks the build.
    def test_a_bullet_quoting_double_braces_is_not_a_leftover_placeholder(self):
        problems = LEDGER.check_html(self.page([self.card("rendered {{ user.name }} and {{unknown}} in the new email template")]))
        self.assertEqual(problems, [])

    def test_every_template_placeholder_still_blocks(self):
        import re
        template = (KIT / "skills" / "self-assessment" / "ledger-template.html").read_text(encoding="utf-8")
        tokens = sorted(set(re.findall(r"\{\{[A-Za-z_]+\}\}", template)))
        self.assertTrue(tokens)
        for token in tokens:
            page = self.page([self.card("fine")]).replace("</body>", f"<p>{token}</p></body>")
            problems = LEDGER.check_html(page)
            self.assertTrue(any(token in p for p in problems), (token, problems))


class MastheadRange(unittest.TestCase):
    """`refresh_masthead` split the week's date range on an en dash only; a hyphen (a hand-typed title, a
    different keyboard) left the whole range in `start` and a mangled `end`."""

    def render(self, first: str, last: str) -> str:
        html = '<div class="mast-meta"><span>old</span></div><i>{{RANGE}}</i>'
        data = [{"id": "W01", "dates": first}, {"id": "W02", "dates": last}]
        return LEDGER.refresh_masthead(html, data)

    def test_en_dash_range(self):
        out = self.render("Mon Jan 4 – Sun Jan 10, 2027", "Mon Jan 11 – Sun Jan 17, 2027")
        self.assertIn("<span>Jan 4 – Jan 17, 2027</span>", out)
        self.assertIn("<i>Jan 4 – Jan 17, 2027</i>", out)

    def test_hyphen_range(self):
        out = self.render("Mon Jan 4 - Sun Jan 10, 2027", "Mon Jan 11 - Sun Jan 17, 2027")
        self.assertIn("<span>Jan 4 – Jan 17, 2027</span>", out)

    def test_mixed_separators(self):
        out = self.render("Mon Jan 4 - Sun Jan 10, 2027", "Mon Jan 11 – Sun Jan 17, 2027")
        self.assertIn("<span>Jan 4 – Jan 17, 2027</span>", out)

    def test_iso_date_range_keeps_its_hyphens(self):
        out = self.render("2026-10-05 – 2026-10-11", "2026-10-12 – 2026-10-18")
        self.assertIn("<span>2026-10-05 – 2026-10-18</span>", out)
        out = self.render("2026-10-05 - 2026-10-11", "2026-10-12 - 2026-10-18")  # spaced hyphen between ISO dates
        self.assertIn("<i>2026-10-05 – 2026-10-18</i>", out)


class PageExistenceCheck(unittest.TestCase):
    """The `--page` argument names a local file the SKILL's step 10 saved from `self_assessment.ledger_url`
    via `Artifact read`; a stale URL must fail with a clear message, not an unguarded `FileNotFoundError`
    at the last step of a long skill run."""

    def test_missing_page_file_exits_cleanly_naming_the_store_key(self):
        args = argparse.Namespace(init=False, page=str(Path(tempfile.mkdtemp()) / "missing-index.html"))
        with self.assertRaises(SystemExit) as cm:
            LEDGER.load_page(args)
        msg = str(cm.exception)
        self.assertNotIn("Traceback", msg)
        self.assertIn("self_assessment.ledger_url", msg)


if __name__ == "__main__":
    unittest.main()
