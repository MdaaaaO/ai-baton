"""session_stats.py + transcripts.py on a synthetic transcript (usage de-dup, tool mix, PRs, subagents, pricing,
the rendered line/block). Stdlib unittest. Run: make -C .claude/context-db test."""
from __future__ import annotations
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))

import session_stats as ss  # noqa: E402
import transcripts  # noqa: E402


def usage(i=1000, cw=0, cr=0, out=100, cw_1h=None):
    """`cw_1h`, when given, splits the `cw` cache-write tokens into a 1h-TTL part and a 5m-TTL
    remainder, mirroring the real API's `cache_creation` breakdown (whose two fields sum to the
    top-level `cache_creation_input_tokens`)."""
    u = {"input_tokens": i, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr, "output_tokens": out}
    if cw_1h is not None:
        u["cache_creation"] = {"ephemeral_5m_input_tokens": cw - cw_1h, "ephemeral_1h_input_tokens": cw_1h}
    return u


def write_transcript(dirpath: Path, name: str, lines: list) -> Path:
    """A standalone `<name>.jsonl` under `dirpath` (no subagents dir) — for tests that need their
    own isolated transcript rather than the shared `LINES` fixture."""
    path = dirpath / f"{name}.jsonl"
    path.write_text("\n".join(l if isinstance(l, str) else json.dumps(l) for l in lines) + "\n", encoding="utf-8")
    return path


def assistant(rid: str, ts: str, content=None, model="claude-opus-5-5", u=None):
    return {"type": "assistant", "requestId": rid, "timestamp": ts,
            "message": {"id": f"msg_{rid}", "model": model, "usage": u or usage(), "content": content or [{"type": "text", "text": "ok"}]}}


def tool(name: str, **inp):
    return {"type": "tool_use", "name": name, "input": inp}


def result_record(tool_use_id: str, is_error: bool, text: str = "") -> dict:
    return {"type": "user", "timestamp": "2026-09-28T09:00:02Z", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tool_use_id, "is_error": is_error, "content": text}]}}


# the price page's table in its own column order: input, cache write 5m, cache write 1h, cache read, output ($/Mtok)
PRICE_PAGE = {
    "claude-fable-5-2 claude-mythos-5-2": (8, 10, 16, 0.20, 40),
    "claude-fable-5-1 claude-mythos-5-1": (10, 12.50, 20, 0.25, 50),
    "claude-fable-5 claude-mythos-5": (10, 12.50, 20, 1, 50),
    "claude-opus-5-5": (4, 5, 8, 0.20, 20),
    "claude-opus-5 claude-opus-4-8 claude-opus-4-7 claude-opus-4-6 claude-opus-4-5": (5, 6.25, 10, 0.50, 25),
    "claude-opus-4-1 claude-opus-4-0 claude-opus-4": (15, 18.75, 30, 1.50, 75),
    "claude-sonnet-5-5": (2, 2.50, 4, 0.10, 10),
    "claude-sonnet-5": (2, 2.50, 4, 0.20, 10),
    "claude-sonnet-4-6 claude-sonnet-4-5 claude-sonnet-4-0 claude-sonnet-4": (3, 3.75, 6, 0.30, 15),
    "claude-haiku-5-5": (0.10, 0.125, 0.20, 0.01, 0.50),
    "claude-haiku-4-5": (1, 1.25, 2, 0.10, 5),
}


LINES = [
    {"type": "user", "timestamp": "2026-09-26T10:00:00Z", "message": {"content": "start the work"}},
    assistant("r1", "2026-09-26T10:00:05Z", [tool("Bash", command="gh pr create --title x"), tool("Read", file_path="a")]),
    assistant("r1", "2026-09-26T10:00:05Z"),  # the same request written twice: one turn, not two
    {"type": "user", "timestamp": "2026-09-26T10:01:00Z", "message": {"content": [{"type": "tool_result", "content": "done"}]}},
    assistant("r2", "2026-09-26T10:30:00Z", [tool("Agent", prompt="x"), tool("Bash", command="see https://github.com/acme/repo/pull/42")],
              model="claude-sonnet-4-6", u=usage(i=0, cr=10_000, cw=2_000, out=50)),
    {"type": "pr-link", "prRepository": "acme/repo", "prNumber": 7, "timestamp": "2026-09-26T10:31:00Z"},
    {"type": "assistant", "isCompactSummary": True, "timestamp": "2026-09-26T11:00:00Z", "message": {}},
    "this line is not json",
    {"type": "user", "timestamp": "2026-09-26T12:00:00Z", "message": {"content": "<system-reminder>ignored</system-reminder>"}},
]


class Transcript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        proj = Path(self.tmp.name) / ".claude" / "projects" / "-home-x"
        proj.mkdir(parents=True)
        self.path = proj / "sess-1.jsonl"
        self.path.write_text("\n".join(l if isinstance(l, str) else json.dumps(l) for l in LINES) + "\n", encoding="utf-8")
        sub = proj / "sess-1" / "subagents"
        sub.mkdir(parents=True)
        # the same request written twice (a multi-content-block message splits into several identical-usage
        # lines) — one turn, not two, whichever of the two lines de-dup keeps.
        (sub / "agent-a.jsonl").write_text(json.dumps(assistant("s1", "2026-09-26T10:31:00Z", model="claude-haiku-4-5", u=usage(i=1_000_000))) + "\n"
                                           + json.dumps(assistant("s1", "2026-09-26T10:31:00Z", model="claude-haiku-4-5", u=usage(i=1_000_000))) + "\n",
                                           encoding="utf-8")
        (sub / "agent-b.jsonl").write_text("garbage\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_usage_records_dedupe_across_files_and_skip_junk(self):
        seen: set[str] = set()
        recs = list(transcripts.usage_records(str(self.path), seen))
        self.assertEqual([r[3] for r in recs], ["r1", "r2"])
        self.assertEqual(transcripts.tokens(recs[1][2]), (0, 2_000, 10_000, 50))
        self.assertEqual(list(transcripts.usage_records(str(self.path), seen)), [])  # already seen
        self.assertEqual(list(transcripts.usage_records("/nonexistent.jsonl")), [])
        self.assertEqual(len(transcripts.subagent_files(str(self.path))), 2)
        home = self.tmp.name
        self.assertEqual(transcripts.find_transcript("sess-1", home), str(self.path))
        self.assertIsNone(transcripts.find_transcript("nope", home))
        self.assertEqual(len(transcripts.all_transcripts(home)), 3)

    def test_collect(self):
        s = ss.collect(str(self.path))
        self.assertEqual(s["turns"], 2)
        self.assertEqual(s["prompts"], 1)  # the tool_result and the <system-reminder> lines are not prompts
        self.assertEqual(s["tokens"], {"input": 1000, "cache_write": 2000, "cache_read": 10000, "output": 150, "thinking": 0})
        self.assertEqual(s["context"], {"peak": 12000, "avg": 6500})
        self.assertEqual(s["compactions"], 1)
        self.assertEqual(s["tool_calls"], 4)
        self.assertEqual(dict(s["tools_top"])["Bash"], 2)
        self.assertEqual(s["subagents"], 1)
        self.assertEqual(s["prs_opened"], 1)
        self.assertEqual(s["prs_touched"], [("acme/repo", "42"), ("acme/repo", "7")])
        self.assertEqual(s["models"], {"claude-opus-5-5": 1, "claude-sonnet-4-6": 1})
        self.assertEqual(s["wall_hours"], 2.0)  # 10:00 → 12:00 (the last timestamped line, whatever its type)
        # spend: opus 1000 in + 100 out = 0.004 + 0.002; sonnet 2000 cw + 10000 cr + 50 out = 0.0075 + 0.003 + 0.00075
        self.assertAlmostEqual(s["spend_usd_est"], 0.02, places=2)
        sub = s["subagents_cost"]
        self.assertEqual((sub["files"], sub["turns"]), (2, 1))
        self.assertEqual(sub["models"], {"claude-haiku-4-5": 1})
        self.assertAlmostEqual(sub["spend_usd_est"], 1.0 + 0.0005, places=3)  # haiku: 1M in at $1 + 100 out
        self.assertAlmostEqual(s["spend_total_usd_est"], s["spend_usd_est"] + sub["spend_usd_est"], places=2)

    def test_render_line_and_block(self):
        s = ss.collect(str(self.path))
        line = ss.fmt_line(s)
        self.assertNotIn("|", line)
        self.assertNotIn("\n", line)
        self.assertIn("2 turns · 2.0h · ctx peak 12k avg 6k", line)
        self.assertIn("2 PRs (1 opened)", line)
        block = ss.fmt_block(s)
        self.assertIn("| Stat | Value |", block)
        self.assertIn("| Subagents | 2 transcripts · 1 API turns", block)
        self.assertEqual(s["unpriced_models"], [])
        self.assertNotIn("no price row", block)

    def test_prices(self):
        with unittest.mock.patch.object(ss.profile, "get", return_value={}):  # hermetic: never this machine's config
            ss.config_prices.cache_clear()
            self.addCleanup(ss.config_prices.cache_clear)
            self._check_prices()

    def _check_prices(self):
        self.assertRegex(ss.PRICED_AT, r"^\d{4}-\d{2}-\d{2}$")
        for ids, (p_in, cw_5m, cw_1h, cr, out) in PRICE_PAGE.items():
            for model in ids.split():
                dotted = re.sub(r"(\d)-(\d)$", r"\1.\2", model)
                for spelling in (model, f"{model}-20260601", f"{model}@20260601", f"{model}[1m]", f"{model}-1m",
                                 f"us.anthropic.{model}-v1:0", f"anthropic/{dotted}"):
                    self.assertEqual(ss.price_for(spelling), (p_in, cw_5m, cr, out, cw_1h), spelling)
        self.assertEqual(ss.price_for("claude-haiku-5-5", 100_000), (0.1, 0.125, 0.01, 0.5, 0.2))
        self.assertEqual(ss.price_for("claude-haiku-5-5", 100_001), (0.5, 0.625, 0.05, 2.5, 1.0))
        self.assertEqual(ss.price_for("claude-sonnet-5-5", 900_000), ss.price_for("claude-sonnet-5-5"))  # one level only
        self.assertEqual(ss.DEFAULT_PRICES, ss.price_for("claude-opus-5-5"))
        no_row = ["anthropic/claude-opus-5.6", "claude-3-7-sonnet-20250219", "claude-fable-5-3-20270101", "claude-next-9",
                  "claude-opus-4-10", "claude-opus-5-6"]
        self.assertEqual(ss.unpriced(no_row), no_row)  # a later point release is not priced as the last one
        for model in (None, *no_row):
            self.assertEqual(ss.price_for(model), ss.DEFAULT_PRICES, model)
        os.environ["SESSION_STATS_PRICES"] = "1,2,3,4,9"
        try:
            self.assertEqual(ss.prices(), (1.0, 2.0, 3.0, 4.0, 9.0))
            self.assertEqual(ss.price_for("mythos"), (1.0, 2.0, 3.0, 4.0, 9.0))
            # a 4-number override (the pre-1h-TTL format) still works: the 1h rate defaults to 2x input
            os.environ["SESSION_STATS_PRICES"] = "1,2,3,4"
            self.assertEqual(ss.prices(), (1.0, 2.0, 3.0, 4.0, 2.0))
            os.environ["SESSION_STATS_PRICES"] = "bad"
            self.assertEqual(ss.prices(), ss.DEFAULT_PRICES)
        finally:
            del os.environ["SESSION_STATS_PRICES"]

    def _with_config(self, prices_cfg):
        """`profile.get` answering `cost.prices` with `prices_cfg` (None = the key is absent)."""
        def get(path, default=None):
            return default if path != "cost.prices" or prices_cfg is None else prices_cfg
        ss.config_prices.cache_clear()  # memoised per process: a new config must be re-read
        self.addCleanup(ss.config_prices.cache_clear)
        return unittest.mock.patch.object(ss.profile, "get", side_effect=get)

    def test_prices_come_from_the_env_config(self):
        cfg = {"priced_at": "2026-10-01", "default": [10, 12.5, 1, 50, 20],
               "models": {"sonnet": [2, 2.5, 0.2, 10, 4], "Mythos": [20, 25, 2, 100, 40]}}
        with self._with_config(cfg), unittest.mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SESSION_STATS_PRICES", None)
            self.assertEqual(ss.prices(), (10.0, 12.5, 1.0, 50.0, 20.0))
            self.assertEqual(ss.price_for("claude-opus-4"), (10.0, 12.5, 1.0, 50.0, 20.0))
            self.assertEqual(ss.price_for("claude-sonnet-4"), (2.0, 2.5, 0.2, 10.0, 4.0))   # config row beats the built-in one
            self.assertEqual(ss.price_for("claude-mythos-1"), (20.0, 25.0, 2.0, 100.0, 40.0))  # a model the built-in table lacks
            self.assertEqual(ss.price_for("claude-haiku-4-5"), (1.0, 1.25, 0.1, 5.0, 2.0))    # unpriced by the config: built-in row
            self.assertEqual(ss.priced_at(), "2026-10-01")
            self.assertEqual(ss._cost({"input_tokens": 1_000_000}, "claude-opus-4"), 10.0)

    def test_absent_or_malformed_config_falls_back_to_the_built_in_table(self):
        for cfg in (None, {}, "nope", {"default": [1, 2, 3], "models": {"sonnet": ["a", 1, 1, 1]}},
                    {"default": [True, 1, 1, 1, 1], "models": "x"}):
            with self._with_config(cfg):
                os.environ.pop("SESSION_STATS_PRICES", None)
                self.assertEqual(ss.prices(), ss.DEFAULT_PRICES, cfg)
                self.assertEqual(ss.price_for("claude-sonnet-4"), (3.0, 3.75, 0.3, 15.0, 6.0), cfg)
                self.assertEqual(ss.price_for("claude-fable-5-1"), (10.0, 12.5, 0.25, 50.0, 20.0), cfg)  # its own row, not the default one
        with self._with_config(None):
            self.assertEqual(ss.priced_at(), ss.PRICED_AT)

    def test_a_copy_of_the_old_template_is_named_on_stderr(self):
        for default, lines in (([15.0, 18.75, 1.5, 75.0, 30.0], 1), ([15, 18.75, 1.5, 75], 1), ([10, 12.5, 1, 50, 20], 0), (None, 0)):
            err = io.StringIO()
            with self._with_config({"default": default}), contextlib.redirect_stderr(err):
                ss.prices(), ss.price_for("claude-fable-5-2")  # read twice, said once
            self.assertEqual(err.getvalue().count("old template's block"), lines, default)

    def test_a_config_row_is_a_substring_and_the_first_match_wins(self):
        longer, shorter = ("opus-5-5", [4, 5, 0.2, 20, 8]), ("opus-5", [5, 6.25, 0.5, 25, 10])
        for rows in ((longer, shorter), (shorter, longer)):
            with self._with_config({"models": dict(rows)}):
                self.assertEqual(ss.price_for("claude-opus-5-5"), tuple(rows[0][1]), rows)

    def test_priced_at_is_the_date_of_the_default_row_in_use(self):
        good = [10, 12.5, 1, 50, 20]
        env = {"SESSION_STATS_PRICES": "1,2,3,4,9"}
        with self._with_config({"priced_at": "2026-10-01", "default": good}), \
                unittest.mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SESSION_STATS_PRICES", None)
            self.assertEqual(ss.priced_at(), "2026-10-01")
        with self._with_config({"priced_at": "2026-10-01", "default": good}), unittest.mock.patch.dict(os.environ, env):
            self.assertEqual(ss.priced_at(), "")  # the env override won: its numbers are not the dated table's
        for cfg in ({"priced_at": "2026-10-01", "default": [1, 2, 3]},           # malformed default: built-in row in use
                    {"priced_at": "2026-10-01", "models": {"sonnet": [1, 2, 3, 4]}}):  # no default row at all
            with self._with_config(cfg), unittest.mock.patch.dict(os.environ, {}, clear=False), \
                    contextlib.redirect_stderr(io.StringIO()):
                os.environ.pop("SESSION_STATS_PRICES", None)
                self.assertEqual(ss.priced_at(), ss.PRICED_AT, cfg)
                self.assertEqual(ss.prices(), ss.DEFAULT_PRICES, cfg)

    def test_a_dropped_malformed_row_is_named_once_on_stderr(self):
        cfg = {"default": [1, 2, 3], "models": {"sonnet": ["a", 1, 1, 1], "haiku": [1, 1, 1, 1], "": [1, 1, 1, 1]}}
        err = io.StringIO()
        with self._with_config(cfg), contextlib.redirect_stderr(err):
            ss.config_prices(); ss.config_prices(); ss.price_for("claude-sonnet-4")  # memoised: read, and reported, once
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(any("cost.prices.default" in l for l in lines))
        self.assertTrue(any("cost.prices.models.sonnet" in l for l in lines))
        err = io.StringIO()
        with self._with_config({"default": [10, 12.5, 1, 50, 20]}), contextlib.redirect_stderr(err):
            ss.config_prices()
        self.assertEqual(err.getvalue(), "")  # a clean (or absent) config says nothing

    def test_config_prices_is_memoised_per_process(self):
        with self._with_config({"default": [10, 12.5, 1, 50, 20]}) as get:
            ss.config_prices(); ss.config_prices(); ss.price_for("opus"); ss.price_for("sonnet")
            self.assertEqual(get.call_count, 1)

    def test_env_override_beats_the_config_default(self):
        cfg = {"default": [10, 12.5, 1, 50, 20], "models": {"sonnet": [2, 2.5, 0.2, 10, 4]}}
        with self._with_config(cfg), unittest.mock.patch.dict(os.environ, {"SESSION_STATS_PRICES": "1,2,3,4,9"}):
            self.assertEqual(ss.prices(), (1.0, 2.0, 3.0, 4.0, 9.0))
            self.assertEqual(ss.price_for("mythos"), (1.0, 2.0, 3.0, 4.0, 9.0))
            self.assertEqual(ss.price_for("claude-fable-5-2"), (1.0, 2.0, 3.0, 4.0, 9.0))  # a default the workspace sets beats a built-in row
            self.assertEqual(ss.price_for("claude-sonnet-4"), (2.0, 2.5, 0.2, 10.0, 4.0))  # the override only moves the default row
        with self._with_config(cfg), unittest.mock.patch.dict(os.environ, {"SESSION_STATS_PRICES": "bad"}):
            self.assertEqual(ss.prices(), (10.0, 12.5, 1.0, 50.0, 20.0))  # an unusable override falls through to the config

    def test_four_number_config_row_gets_the_2x_input_one_hour_rate(self):
        with self._with_config({"default": [7, 8, 9, 10]}):
            os.environ.pop("SESSION_STATS_PRICES", None)
            self.assertEqual(ss.prices(), (7.0, 8.0, 9.0, 10.0, 14.0))

    def test_cache_write_1h_priced_separately_from_5m(self):
        """A cache write against the 1-hour TTL must cost the 1h rate, not the 5-minute one — the bug
        (#133) billed every cache write at the 5m rate regardless of `cache_creation`'s TTL breakdown."""
        # Opus 5.5: cache-write-5m 5, cache-write-1h 8 ($/Mtok)
        u_5m_only = usage(i=0, cw=1_000_000, cr=0, out=0)  # no cache_creation breakdown: legacy shape
        self.assertAlmostEqual(ss._cost(u_5m_only, "claude-opus-5-5"), 5.0, places=6)
        u_1h_only = usage(i=0, cw=1_000_000, cr=0, out=0, cw_1h=1_000_000)  # all of it against the 1h TTL
        self.assertAlmostEqual(ss._cost(u_1h_only, "claude-opus-5-5"), 8.0, places=6)
        u_split = usage(i=0, cw=1_000_000, cr=0, out=0, cw_1h=400_000)  # 600k at 5m + 400k at 1h
        self.assertAlmostEqual(ss._cost(u_split, "claude-opus-5-5"), 0.6 * 5.0 + 0.4 * 8.0, places=6)

    def test_haiku_5_5_is_priced_per_request_by_its_whole_prompt(self):
        """The level follows each request's own prompt, cache reads and writes counted, never the session's sum."""
        short, long = usage(i=1_000, cw=9_000, cr=90_000, out=1_000_000), usage(i=1_000, cw=9_000, cr=90_001, out=1_000_000)
        self.assertAlmostEqual(ss._cost(short, "claude-haiku-5-5"), 0.0001 + 0.001125 + 0.0009 + 0.5, places=9)
        self.assertAlmostEqual(ss._cost(long, "claude-haiku-5-5"), 0.0005 + 0.005625 + 0.00450005 + 2.5, places=9)
        with tempfile.TemporaryDirectory() as d:
            path = write_transcript(Path(d), "haiku", [
                assistant("h1", "2026-09-26T09:00:00Z", model="claude-haiku-5-5", u=short),
                assistant("h2", "2026-09-26T09:01:00Z", model="claude-haiku-5-5", u=short),
                assistant("h3", "2026-09-26T09:02:00Z", model="claude-haiku-5-5", u=long)])
            self.assertEqual(ss.collect(str(path))["spend_usd_est"], 3.51)

    def test_a_model_without_a_row_counts_at_the_default_and_is_named_once(self):
        u = usage(i=1_000_000, out=0)
        with tempfile.TemporaryDirectory() as d:
            path = write_transcript(Path(d), "new", [
                assistant("n1", "2026-09-26T09:00:00Z", model="claude-next-9", u=u),
                assistant("n2", "2026-09-26T09:01:00Z", model="claude-next-9", u=u),
                assistant("n3", "2026-09-26T09:02:00Z", model="<synthetic>", u=usage(i=0, out=0)),
                assistant("n4", "2026-09-26T09:03:00Z", model="", u=usage(i=0, out=0)),
                assistant("n5", "2026-09-26T09:04:00Z", u=u)])
            sub = Path(d) / "new" / "subagents"
            sub.mkdir(parents=True)
            write_transcript(sub, "agent-a", [assistant("s1", "2026-09-26T09:05:00Z", model="claude-opus-5-6", u=u)])
            s = ss.collect(str(path))
        self.assertEqual(s["unpriced_models"], ["claude-next-9", "claude-opus-5-6"])
        self.assertEqual((s["spend_usd_est"], s["spend_total_usd_est"]), (12.0, 16.0))  # every one at Opus 5.5's 4 $/Mtok in
        block = ss.fmt_block(s)
        self.assertIn("no price row for claude-next-9, claude-opus-5-6: counted at the default $4.0/5.0/0.2/20.0 per Mtok", block)
        self.assertEqual(block.count("claude-next-9"), 1)
        self.assertNotIn("synthetic", block)

    def test_a_copy_of_the_config_templates_rows_changes_nothing(self):
        """The example shows rows of the built-in table and no `default`: that one would price every Opus, Fable and Mythos
        model alike and name none of them."""
        shown = json.loads((BIN.parents[1] / "environment-template" / "config.json").read_text(encoding="utf-8"))["cost"]["prices"]
        def priced(cfg):
            with self._with_config(cfg):
                return {m: (ss.price_for(m), ss.unpriced([m])) for m in [*" ".join(PRICE_PAGE).split(), "claude-opus-5-6", "claude-next-9"]}
        self.assertEqual(priced(shown), priced(None))

    def test_usage_records_last_wins_on_streamed_chunks(self):
        """A streamed request writes several assistant lines under one requestId as the response
        grows; only the LAST carries the final output_tokens (#133 — the first used to win, so
        output tokens were undercounted for every streamed turn)."""
        with tempfile.TemporaryDirectory() as d:
            path = write_transcript(Path(d), "stream", [
                assistant("rs", "2026-09-26T09:00:00Z", u=usage(i=500, out=20)),
                assistant("rs", "2026-09-26T09:00:01Z", u=usage(i=500, out=55)),
                assistant("rs", "2026-09-26T09:00:02Z", u=usage(i=500, out=90)),
            ])
            recs = list(transcripts.usage_records(str(path)))
            self.assertEqual([r[3] for r in recs], ["rs"])
            self.assertEqual(transcripts.tokens(recs[0][2]), (500, 0, 0, 90))

    def test_collect_streamed_usage_takes_last_chunk(self):
        with tempfile.TemporaryDirectory() as d:
            path = write_transcript(Path(d), "stream2", [
                {"type": "user", "timestamp": "2026-09-26T09:00:00Z", "message": {"content": "go"}},
                assistant("rs2", "2026-09-26T09:00:00Z", u=usage(i=500, out=20)),
                assistant("rs2", "2026-09-26T09:00:01Z", u=usage(i=500, out=55)),
                assistant("rs2", "2026-09-26T09:00:02Z", u=usage(i=500, out=90)),
            ])
            s = ss.collect(str(path))
            self.assertEqual(s["turns"], 1)  # one API request, however many chunks it streamed as
            self.assertEqual(s["tokens"]["output"], 90)  # the final chunk's count, not the first or the sum

    def test_collect_streamed_chunks_do_not_double_count_running_totals(self):
        """Each new line for an already-seen request id must back out that request's previous
        contribution before adding the new one — summing every chunk instead (the bug a naive
        single-pass rewrite could reintroduce) would inflate tokens/spend/context by chunk count."""
        with tempfile.TemporaryDirectory() as d:
            path = write_transcript(Path(d), "stream3", [
                assistant("rs3", "2026-09-26T09:00:00Z", u=usage(i=200, out=10)),
                assistant("rs3", "2026-09-26T09:00:01Z", u=usage(i=200, out=40)),
            ])
            s = ss.collect(str(path))
            self.assertEqual(s["turns"], 1)
            self.assertEqual(s["tokens"], {"input": 200, "cache_write": 0, "cache_read": 0, "output": 40, "thinking": 0})
            self.assertEqual(s["context"], {"peak": 200, "avg": 200})  # not 400: the first chunk's ctx was backed out

    def test_split_hint_fires_over_threshold_with_a_full_window(self):
        """The hint fires once the avg context over the configured window reaches the
        configured threshold, with a full window of turns behind it."""
        with tempfile.TemporaryDirectory() as d:
            path = write_transcript(Path(d), "split-over", [
                assistant("h1", "2026-09-26T09:00:00Z", u=usage(i=200_000, out=10)),
                assistant("h2", "2026-09-26T09:05:00Z", u=usage(i=200_000, out=10)),
            ])
            with unittest.mock.patch.dict(os.environ, {"SESSION_STATS_SPLIT_WINDOW": "2",
                                                         "SESSION_STATS_SPLIT_THRESHOLD": "100000"}):
                s = ss.collect(str(path))
                self.assertEqual(s["recent_prefix"], {"avg": 200_000, "window": 2, "turns": 2, "threshold": 100_000})
                hint = ss.split_hint(s)
                self.assertIsNotNone(hint)
                self.assertIn("split hint", hint)
                self.assertIn("200k", hint)
                self.assertIn(hint, ss.fmt_line(s))
                self.assertIn(hint, ss.fmt_block(s))

    def test_split_hint_absent_under_threshold(self):
        """A light prefix over the same full window never gets the hint."""
        with tempfile.TemporaryDirectory() as d:
            path = write_transcript(Path(d), "split-under", [
                assistant("l1", "2026-09-26T09:00:00Z", u=usage(i=1_000, out=10)),
                assistant("l2", "2026-09-26T09:05:00Z", u=usage(i=1_000, out=10)),
            ])
            with unittest.mock.patch.dict(os.environ, {"SESSION_STATS_SPLIT_WINDOW": "2",
                                                         "SESSION_STATS_SPLIT_THRESHOLD": "100000"}):
                s = ss.collect(str(path))
                self.assertIsNone(ss.split_hint(s))
                self.assertNotIn("split hint", ss.fmt_line(s))
                self.assertNotIn("split hint", ss.fmt_block(s))

    def test_split_hint_absent_before_a_full_window(self):
        """A fat prefix that hasn't lasted a full window yet does not fire — one busy turn is not
        a trend. Window 5, only 2 turns recorded, both already over threshold."""
        with tempfile.TemporaryDirectory() as d:
            path = write_transcript(Path(d), "split-short", [
                assistant("w1", "2026-09-26T09:00:00Z", u=usage(i=200_000, out=10)),
                assistant("w2", "2026-09-26T09:05:00Z", u=usage(i=200_000, out=10)),
            ])
            with unittest.mock.patch.dict(os.environ, {"SESSION_STATS_SPLIT_WINDOW": "5",
                                                         "SESSION_STATS_SPLIT_THRESHOLD": "100000"}):
                s = ss.collect(str(path))
                self.assertEqual(s["recent_prefix"]["turns"], 2)
                self.assertIsNone(ss.split_hint(s))

    def test_split_hint_none_on_missing_or_malformed_recent_prefix(self):
        """A stats dict with no `recent_prefix` (or a malformed one) must never read as a zero-turn,
        zero-threshold match — `split_hint({})` used to return a hint string for "0 turns ≥ 0"."""
        self.assertIsNone(ss.split_hint({}))
        self.assertIsNone(ss.split_hint({"recent_prefix": None}))
        self.assertIsNone(ss.split_hint({"recent_prefix": "nope"}))
        self.assertIsNone(ss.split_hint({"recent_prefix": {"avg": 0, "window": 0, "turns": 0, "threshold": 0}}))

    def test_split_hint_resets_after_a_compaction(self):
        """An auto-compact shrinks the real prefix; turns from before it must drop out of the window so
        the hint doesn't keep firing on a stale average, then fire again once a fresh full window refills."""
        fat = [assistant(f"f{i}", f"2026-09-26T09:0{i}:00Z", u=usage(i=1_000_000, out=10)) for i in range(3)]
        compaction = [{"type": "assistant", "isCompactSummary": True, "timestamp": "2026-09-26T09:10:00Z", "message": {}}]
        small = [assistant("s0", "2026-09-26T09:11:00Z", u=usage(i=1, out=10))]
        env = {"SESSION_STATS_SPLIT_WINDOW": "3", "SESSION_STATS_SPLIT_THRESHOLD": "100000"}
        with tempfile.TemporaryDirectory() as d:
            path = write_transcript(Path(d), "split-reset", fat + compaction + small)
            with unittest.mock.patch.dict(os.environ, env):
                s = ss.collect(str(path))
                # only the one post-compaction turn counts, not the 3 stale fat turns before it
                self.assertEqual(s["recent_prefix"]["turns"], 1)
                self.assertIsNone(ss.split_hint(s))

        refill = [assistant(f"g{i}", f"2026-09-26T09:2{i}:00Z", u=usage(i=1_000_000, out=10)) for i in range(3)]
        with tempfile.TemporaryDirectory() as d:
            path = write_transcript(Path(d), "split-reset-refill", fat + compaction + small + refill)
            with unittest.mock.patch.dict(os.environ, env):
                s = ss.collect(str(path))
                hint = ss.split_hint(s)
                self.assertIsNotNone(hint)
                self.assertIn("split hint", hint)

    def test_split_threshold_and_window_env_overrides(self):
        with unittest.mock.patch.dict(os.environ, {"SESSION_STATS_SPLIT_THRESHOLD": "9000", "SESSION_STATS_SPLIT_WINDOW": "7"}):
            self.assertEqual(ss.split_threshold(), 9000)
            self.assertEqual(ss.split_window(), 7)
        for bad in ("not-a-number", "0", "-5"):
            with unittest.mock.patch.dict(os.environ, {"SESSION_STATS_SPLIT_THRESHOLD": bad, "SESSION_STATS_SPLIT_WINDOW": bad}):
                self.assertEqual(ss.split_threshold(), ss.SPLIT_THRESHOLD_DEFAULT, bad)
                self.assertEqual(ss.split_window(), ss.SPLIT_WINDOW_DEFAULT, bad)
        self.assertEqual(ss.split_window(), ss.SPLIT_WINDOW_DEFAULT)

    def test_collect_reads_transcript_in_one_pass(self):
        """collect() must open the transcript exactly once (#133 — the previous fix read it twice:
        `transcripts.usage_records(path)` up front to get each request's last usage line, then a
        second `with open(path)` loop for turns/tools; a request appended between the two reads had
        its tool_use counted from the second read but was absent from the first read's usage snapshot,
        so heartbeat.sh — which runs this against a still-growing transcript — silently dropped that
        turn's tokens/spend from the count). A single open means no such window exists."""
        opens = []
        real_open = open

        def counting_open(file, *a, **k):
            if str(file) == str(self.path):
                opens.append(1)
            return real_open(file, *a, **k)

        with unittest.mock.patch("builtins.open", counting_open):
            ss.collect(str(self.path))
        self.assertEqual(len(opens), 1)

    def test_gh_write_regex_table(self):
        """One anchored regex covers every `gh` write verb (#133 — the old GH_WRITE_RE/PR_CREATE_RE
        pair missed `gh issue`, a subshell, and a wrapped line, while also false-hitting a word that
        merely ends in "gh")."""
        cases = [
            ("gh api \\\n  -X POST /repos/o/r/issues", True, False),   # -X on a continuation line (`\` + newline)
            ("gh api repos/o/r/issues\ncurl -X POST http://x", False, False),  # a newline ends the gh command
            ('$(gh pr create --title "x")', True, True),            # inside a subshell
            ("gh issue comment 5 --body hi", True, False),          # `gh issue` was not covered at all
            ("gh pr view 12", False, False),                        # read-only: not a write
            ("weigh pr create everything", False, False),           # "gh" ending a longer word: no false hit
            ("gh pr ready 12 --undo", True, False),               # ready / close / reopen change a PR: writes
            ("gh pr close 12", True, False),
            # #133 — the endpoint (or other flags) between `api` and `-X POST`, the form GitHub CLI's
            # own docs use, must still count as a write.
            ("gh api repos/o/r/issues -f title=x -X POST", True, False),
            # a `-X POST` in an unrelated command chained after a read-only `gh api` call must not
            # be miscounted as that call's write.
            ("gh api repos/o/r/issues; curl -X POST http://example.com", False, False),
        ]
        for cmd, want_write, want_open in cases:
            with self.subTest(cmd=cmd):
                m = ss.GH_WRITE_RE.search(cmd)
                self.assertEqual(m is not None, want_write)
                if m:
                    self.assertEqual(m.group("pr_verb") == "create", want_open)

    def test_git_commit_push_regex_table(self):
        """GIT_COMMIT_RE / GIT_PUSH_RE are segment-anchored (after `^`, `&&`, `;`, `||`, `|`), not
        `cmd.startswith(...)` — so a chained `cd <dir> && git commit` or a `git -C <dir> commit` still
        counts, same as the plain form (#53 nit); `echo git commit …` or `git status` must not."""
        cases = [
            ("git commit -m 'msg'", True, False),
            ("cd /tmp/work && git commit -m 'msg'", True, False),
            ("git -C /tmp/work commit -m 'msg'", True, False),
            ("git push -u origin feat/x", False, True),
            ("cd /tmp/work && git push -u origin feat/x", False, True),
            ("git -C /tmp/work push -u origin feat/x", False, True),
            ("echo git commit is great", False, False),      # "git commit" as plain text, not invoked
            ("git status", False, False),
            ("gh pr create --body \"$(cat <<'EOF'\nfirst line\ngit commit is not run here\nEOF\n)\"", False, False),  # a body line, not a segment
        ]
        for cmd, want_commit, want_push in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(ss.GIT_COMMIT_RE.search(cmd) is not None, want_commit)
                self.assertEqual(ss.GIT_PUSH_RE.search(cmd) is not None, want_push)

    def test_k_and_stats_for(self):
        self.assertEqual([ss._k(n) for n in (5, 1500, 2_500_000)], ["5", "2k", "2.5M"])
        saved = os.environ.pop("CLAUDE_CODE_SESSION_ID", None)  # the test may itself run inside a Claude session
        try:
            self.assertIsNone(ss.stats_for(""))
            self.assertIsNone(ss.stats_for("no-such-session"))
        finally:
            if saved is not None:
                os.environ["CLAUDE_CODE_SESSION_ID"] = saved


class TicketCounters(unittest.TestCase):
    """The created / comments / transitions counters count the GitHub-tracker Bash shapes beside the Jira-shaped
    MCP tools, from one canned transcript line per shape."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def counts(self, *blocks):
        path = write_transcript(self.dir, "sess-tk", [
            {"type": "user", "timestamp": "2026-09-28T09:00:00Z", "message": {"content": "go"}},
            assistant("t1", "2026-09-28T09:00:01Z", list(blocks)),
        ])
        t = ss.collect(str(path))["tracker"]
        return t["created"], t["comments"], t["transitions"]

    def bash(self, cmd):
        return self.counts(tool("Bash", command=cmd))

    def test_gh_issue_create(self):
        self.assertEqual(self.bash("gh issue create -R example/repo --title x --body-file b.md"), (1, 0, 0))

    def test_gh_issue_comment(self):
        self.assertEqual(self.bash("gh issue comment 12 -R example/repo --body-file b.md"), (0, 1, 0))

    def test_gh_issue_close(self):
        self.assertEqual(self.bash("gh issue close 12 -R example/repo --reason completed"), (0, 0, 1))

    def test_gh_issue_reopen(self):
        self.assertEqual(self.bash("gh issue reopen 12 -R example/repo"), (0, 0, 1))

    def test_gh_issue_edit_label_or_milestone_is_a_transition(self):
        self.assertEqual(self.bash("gh issue edit 12 -R example/repo --add-label in-progress"), (0, 0, 1))
        self.assertEqual(self.bash("gh issue edit 12 --milestone v1"), (0, 0, 1))

    def test_gh_issue_edit_without_a_state_flag_is_not_a_transition(self):
        self.assertEqual(self.bash("gh issue edit 12 --title y"), (0, 0, 0))

    def test_remove_label_and_remove_milestone_are_transitions(self):
        self.assertEqual(self.bash("gh issue edit 12 --remove-label blocked"), (0, 0, 1))
        self.assertEqual(self.bash("gh issue edit 12 --remove-milestone"), (0, 0, 1))

    def test_repo_flag_before_the_number(self):
        self.assertEqual(self.bash("gh issue comment -R example/repo 12 --body x"), (0, 1, 0))
        self.assertEqual(self.bash("gh issue close --repo example/repo 12"), (0, 0, 1))
        self.assertEqual(self.bash("gh issue reopen -R example/repo 12"), (0, 0, 1))
        self.assertEqual(self.bash("gh issue edit -R example/repo 12 --add-label x"), (0, 0, 1))

    def test_gh_api_labels_with_method_equals_is_a_transition(self):
        self.assertEqual(self.bash("gh api --method=POST repos/example/repo/issues/12/labels -f 'labels[]=x'"), (0, 0, 1))
        self.assertEqual(self.bash("gh api repos/example/repo/issues/12/labels"), (0, 0, 0))  # a read

    def test_a_quoted_mention_is_not_a_write(self):
        for cmd in ("git commit -m 'fix: gh issue close 12'",
                    "gh pr create --title x --body 'see gh issue comment 9 for context'",
                    "echo gh issue create",
                    "git commit -m 'gh api repos/o/r/issues -X POST'"):
            with self.subTest(cmd=cmd):
                self.assertEqual(ss.ticket_writes(cmd), set())
                self.assertEqual(self.bash(cmd), (0, 0, 0))

    def test_a_command_start_after_a_separator_or_env_prefix_counts(self):
        for cmd in ("cd x && gh issue close 3", "echo hi; gh issue close 3", "(gh issue close 3)",
                    "echo $(gh issue close 3)", "true\ngh issue close 3", "GH_TOKEN=x gh issue close 3",
                    "  gh issue close 3"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.bash(cmd), (0, 0, 1))

    def test_counters_and_activity_agree_for_every_shape(self):
        shapes = {
            "gh issue create --title x": "created",
            "gh issue comment 12 --body x": "comment",
            "gh issue comment -R o/r 12 --body x": "comment",
            "gh issue close 12": "transition",
            "gh issue reopen 12": "transition",
            "gh issue edit 12 --add-label x": "transition",
            "gh issue edit 12 --remove-label x": "transition",
            "gh issue edit 12 --milestone v1": "transition",
            "gh issue edit 12 --remove-milestone": "transition",
            "gh api repos/o/r/issues -X POST -f title=x": "created",
            "gh api repos/o/r/issues/12/comments -f body=x": "comment",
            "gh api repos/o/r/issues/12 -X PATCH -f state=closed": "transition",
            "gh api --method=POST repos/o/r/issues/12/labels -f 'labels[]=x'": "transition",
        }
        counter = {"created": 0, "comment": 1, "transition": 2}
        for cmd, kind in shapes.items():
            with self.subTest(cmd=cmd):
                want = [0, 0, 0]
                want[counter[kind]] = 1
                self.assertEqual(self.bash(cmd), tuple(want))
                path = write_transcript(self.dir, "sess-ev", [assistant("t3", "2026-09-28T09:00:01Z", [tool("Bash", command=cmd)])])
                groups = ss.collect_activity(str(path))
                self.assertEqual([g["header"] for g in groups], ["Tickets"])
                self.assertEqual(groups[0]["count"], 1)

    def test_gh_api_issue_create(self):
        self.assertEqual(self.bash("gh api repos/example/repo/issues -X POST -f title=x"), (1, 0, 0))
        self.assertEqual(self.bash("gh api repos/example/repo/issues -f title=x"), (1, 0, 0))  # a body flag implies POST

    def test_gh_api_issue_comment(self):
        self.assertEqual(self.bash("gh api repos/example/repo/issues/12/comments -f body=hi"), (0, 1, 0))
        self.assertEqual(self.bash("gh api -X POST repos/example/repo/issues/12/comments --input body.json"), (0, 1, 0))

    def test_gh_api_issue_patch_is_a_transition(self):
        self.assertEqual(self.bash("gh api repos/example/repo/issues/12 -X PATCH -f state=closed"), (0, 0, 1))

    def test_reads_and_other_writes_are_not_counted(self):
        for cmd in ("gh issue view 12", "gh issue list", "gh pr comment 5 --body x", "gh pr close 5",
                    "gh api repos/example/repo/issues/12/comments",         # a read (GET)
                    "gh api repos/example/repo/issues/12",
                    "gh api repos/example/repo/pulls -X POST -f title=x",
                    "gh api repos/example/repo/issues; curl -X POST http://example.com/issues"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.bash(cmd), (0, 0, 0))

    def test_chained_commands_count_each_kind_once_per_call(self):
        cmd = "gh issue create --title x && gh issue comment 3 --body y && gh issue comment 4 --body z"
        self.assertEqual(self.bash(cmd), (1, 1, 0))

    def test_several_calls_add_up_and_agree_with_the_activity_listing(self):
        blocks = [tool("Bash", command="gh issue create --title x"), tool("Bash", command="gh issue comment 5 --body y"),
                  tool("Bash", command="gh issue close 5")]
        self.assertEqual(self.counts(*blocks), (1, 1, 1))
        path = write_transcript(self.dir, "sess-agree", [assistant("t2", "2026-09-28T09:00:01Z", blocks)])
        s = ss.collect(str(path))
        self.assertIn("1 created, 1 comments, 1 transitions", ss.fmt_line(s))
        self.assertIn("1 created · 1 comments · 1 transitions", ss.fmt_block(s))
        rendered = "\n".join(ss.fmt_activity(ss.collect_activity(str(path))))
        self.assertIn("- created", rendered)
        self.assertIn("- commented #5", rendered)

    def test_jira_mcp_tools_still_count(self):
        with unittest.mock.patch.object(ss, "TRACKER_CREATE", "createIssue"), \
             unittest.mock.patch.object(ss, "TRACKER_COMMENT", "addComment"), \
             unittest.mock.patch.object(ss, "TRACKER_TRANSITION", "transitionIssue"):
            got = self.counts(tool("mcp__tracker__createIssue", summary="x"), tool("mcp__tracker__addComment", body="y"),
                              tool("mcp__tracker__addComment", body="z"), tool("mcp__tracker__transitionIssue", id="1"))
        self.assertEqual(got, (1, 2, 1))


class Activity(unittest.TestCase):
    """session_stats.py --activity / collect_activity + fmt_activity: what a session did, grouped
    (files/commits/PRs/tickets/drafts/compactions), derived from the transcript at flush time — never
    hooks, never a staging file, never command arguments or tool output (#53)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo_a = base / "repo-a"
        self.repo_b = base / "repo-b"
        (self.repo_a / ".git").mkdir(parents=True)
        (self.repo_b / ".git").mkdir(parents=True)
        self.proj = base / ".claude" / "projects" / "-home-x"
        self.proj.mkdir(parents=True)
        self.secret = "zzz-not-a-real-argument-should-never-appear-99887766"

    def tearDown(self):
        self.tmp.cleanup()

    def _path(self, name: str) -> Path:
        return self.proj / f"{name}.jsonl"

    def _bash_run(self, name: str, cmd: str, is_error, **inp) -> list[str]:
        """is_error None: the transcript holds no result for the call."""
        lines = [
            {"type": "user", "timestamp": "2026-09-28T09:00:00Z", "message": {"content": "go"}},
            assistant("a1", "2026-09-28T09:00:01Z", [{**tool("Bash", command=cmd, **inp), "id": "tu-1"}]),
        ]
        if is_error is not None:
            lines.append(result_record("tu-1", is_error, "Exit code 1" if is_error else "ok"))
        path = write_transcript(self.proj, name, lines)
        return ss.fmt_activity(ss.collect_activity(str(path)))

    def test_failed_pr_merge_gives_no_merged_line(self):
        out = "\n".join(self._bash_run("merge-fail", "pr-merge.sh owner/repo 42", True))
        self.assertNotIn("merged #42", out)
        self.assertIn("merge failed #42", out)

    def test_successful_pr_merge_gives_a_merged_line(self):
        out = "\n".join(self._bash_run("merge-ok", "pr-merge.sh owner/repo 42", False))
        self.assertIn("- merged #42", out)

    def test_merge_with_no_result_is_unconfirmed(self):
        out = "\n".join(self._bash_run("merge-none", "pr-merge.sh owner/repo 42", None))
        self.assertIn("merge unconfirmed #42", out)
        self.assertNotIn("merged #42", out)
        self.assertNotIn("merge failed", out)

    def test_background_merge_is_unconfirmed_not_merged(self):
        out = "\n".join(self._bash_run("merge-bg", "pr-merge.sh owner/repo 42", False, run_in_background=True))
        self.assertIn("merge unconfirmed #42", out)
        self.assertNotIn("merged #42", out)

    def test_create_with_no_result_is_unconfirmed(self):
        out = "\n".join(self._bash_run("create-none", "gh pr create --title x", None))
        self.assertIn("create unconfirmed", out)
        self.assertNotIn("- created", out)

    def test_failed_tracker_post_is_not_counted_or_listed(self):
        cmd = "python3 x/tracker_post.py post 12 --repo o/r --body-file b.md"
        self.assertEqual(self._bash_run("tp-fail", cmd, True), [])
        self.assertIn("- commented #12", self._bash_run("tp-ok", cmd, False))
        self.assertEqual(ss.ticket_writes(cmd, tracker_post=False), set())
        # collect(): the same gate on the counters
        for is_error, want in ((True, 0), (False, 1)):
            lines = [
                {"type": "user", "timestamp": "2026-09-28T09:00:00Z", "message": {"content": "go"}},
                assistant("a1", "2026-09-28T09:00:01Z", [{**tool("Bash", command=cmd), "id": "tu-1"}]),
                result_record("tu-1", is_error, "x"),
            ]
            path = write_transcript(self.proj, f"tp-collect-{is_error}", lines)
            s = ss.collect(str(path))
            self.assertEqual(s["tracker"]["comments"], want)
            self.assertEqual(s["gh_writes"], want)

    def test_failed_pr_create_is_not_listed_as_created(self):
        out = "\n".join(self._bash_run("create-fail", "gh pr create --title x", True))
        self.assertNotIn("- created", out)
        self.assertIn("create failed", out)

    def test_tracker_post_calls_count_as_ticket_comments_and_edits(self):
        for cmd, kind in (("python3 $BATON/context-db/bin/tracker_post.py post 12 --repo o/r --body-file b.md", "comment"),
                          ("python3 $BATON/context-db/bin/tracker_post.py edit 12 --repo o/r --add-label x", "transition"),
                          ("gh issue comment 12 --body x", "comment"),
                          ("gh issue edit 12 --add-label x", "transition")):
            self.assertIn(kind, ss.ticket_writes(cmd), cmd)
        self.assertIn("commented #12", [l for _, l in ss.ticket_events("python3 x/tracker_post.py post 12 --repo o/r")])
        self.assertIn("edited #12", [l for _, l in ss.ticket_events("python3 x/tracker_post.py edit 12 --repo o/r --add-label x")])
        # like bare `gh issue edit`, an edit with no label or milestone flag is no transition
        self.assertEqual(ss.ticket_writes("python3 x/tracker_post.py edit 12 --repo o/r --title t"), set())
        self.assertEqual(ss.ticket_writes("gh issue edit 12 --title t"), set())
        self.assertEqual(ss.ticket_writes("python3 x/tracker_post.py check f.md --repo o/r"), set())
        self.assertEqual(ss.ticket_writes("echo tracker_post.py post 12"), set())

    def test_collect_activity_groups_files_commits_prs_tickets_and_compactions(self):
        lines = [
            {"type": "user", "timestamp": "2026-09-28T09:00:00Z", "message": {"content": "go"}},
            assistant("a1", "2026-09-28T09:00:01Z", [
                tool("Edit", file_path=str(self.repo_a / "src" / "one.py"), old_string="x", new_string="y"),
                tool("Edit", file_path=str(self.repo_b / "two.py"), old_string="x", new_string="y"),
                tool("Bash", command="git commit -m 'wip'"),
                tool("Bash", command=f"git push -u origin feat/53-x --token {self.secret}"),
                {**tool("Bash", command=f"gh pr create --title x --body {self.secret}"), "id": "tu-create"},
                tool("Bash", command=f"gh issue comment 9 --body {self.secret}"),
            ]),
            result_record("tu-create", False),
            {"type": "assistant", "isCompactSummary": True, "timestamp": "2026-09-28T10:15:00Z", "message": {}},
        ]
        path = write_transcript(self.proj, "sess-act", lines)
        groups = ss.collect_activity(str(path))
        rendered = "\n".join(ss.fmt_activity(groups))
        self.assertNotIn(self.secret, rendered)  # never command arguments, even a secret-shaped one
        self.assertIn("Files edited (2)", rendered)
        self.assertIn(f"- repo-a: {os.path.join('src', 'one.py')}", rendered)
        self.assertIn("- repo-b: two.py", rendered)
        self.assertIn("Commits & pushes (2)", rendered)
        self.assertIn("- commit", rendered)
        self.assertIn("- push", rendered)
        self.assertIn("PRs (1)", rendered)
        self.assertIn("- created", rendered)
        self.assertIn("Tickets (1)", rendered)
        self.assertIn("- commented #9", rendered)
        self.assertIn("Compactions (1)", rendered)
        self.assertLessEqual(len(rendered.splitlines()), ss.ACTIVITY_LIMIT)

    def test_no_transcript_line_and_cli_exit_zero(self):
        self.assertIsNone(ss.activity_for("no-such-session-at-all"))
        self.assertEqual(ss.no_transcript_line("abc123"),
                          "session-activity: no transcript for abc123 — flush from memory")
        r = subprocess.run([sys.executable, str(BIN / "session_stats.py"), "--activity",
                             "--session-id", "no-such-session-at-all"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(),
                          "session-activity: no transcript for no-such-session-at-all — flush from memory")

    def test_over_the_limit_truncates_only_the_longest_group_but_keeps_the_true_count(self):
        edits = [tool("Edit", file_path=str(self.repo_a / f"f{i}.py"), old_string="x", new_string="y")
                 for i in range(50)]
        lines = [assistant("a1", "2026-09-28T09:00:01Z", edits)]
        path = write_transcript(self.proj, "sess-act-big", lines)
        groups = ss.collect_activity(str(path))
        self.assertEqual(groups[0]["count"], 50)
        out = ss.fmt_activity(groups)
        self.assertLessEqual(len(out), ss.ACTIVITY_LIMIT)
        self.assertEqual(out[0], "Files edited (50)")  # the header keeps the true count
        self.assertTrue(any(ln.startswith("- … (+") for ln in out))

    def test_over_the_limit_trims_the_next_largest_group_until_it_fits(self):
        """Five equal groups of 10 lines (55 lines total, headers included) used to cap only the single
        largest group, printing 46 lines even though `limit` is 40 — the trim must keep moving to the
        next-largest group until the total actually fits (#53 nit)."""
        groups = [{"header": f"Group {g}", "count": 10, "lines": [f"g{g}-item{i}" for i in range(10)]}
                  for g in range(5)]
        out = ss.fmt_activity(groups)
        self.assertLessEqual(len(out), ss.ACTIVITY_LIMIT)
        blocks: dict[str, list[str]] = {}
        header = None
        for ln in out:
            if ln.startswith("Group "):
                header = ln
                blocks[header] = []
            else:
                blocks[header].append(ln)
        trimmed_any = False
        for g in range(5):
            header = f"Group {g} (10)"
            self.assertIn(header, blocks)  # the header count stays the true 10, trimmed or not
            lines = blocks[header]
            full = [f"- g{g}-item{i}" for i in range(10)]
            if lines != full:
                trimmed_any = True
                self.assertTrue(lines[-1].startswith("- … (+"))
        self.assertTrue(trimmed_any)

    def test_drafts_are_counted_only_never_detailed(self):
        lines = [assistant("a1", "2026-09-28T09:00:01Z", [
            tool("mcp__slack__slack_send_message_draft", channel="c", text="t"),
            tool("mcp__slack__slack_send_message_draft", channel="c", text="t2"),
        ])]
        path = write_transcript(self.proj, "sess-act-drafts", lines)
        groups = ss.collect_activity(str(path))
        out = ss.fmt_activity(groups)
        self.assertEqual(out, ["Drafts (2)"])


if __name__ == "__main__":
    unittest.main()
