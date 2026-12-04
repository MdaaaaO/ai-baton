"""kit-health checks the pr-review config's enums (#776): `auto_approve.mode`, `auto_comment.mode`,
`auto_comment.approve_on_clean` (a string, or an object whose `.mode` counts) and `auto_comment.on_stop`.
A value outside its set is reported, never read as off. Temp CONTEXT_ROOT only. Stdlib unittest."""
from __future__ import annotations
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SCRIPT = KIT / "skills" / "kit-health" / "kit-health.py"


def load():
    spec = importlib.util.spec_from_file_location("kit_health_enums_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


class ConfigEnums(unittest.TestCase):
    def test_the_kits_own_example_is_clean(self):
        cfg = json.loads((KIT / "pr-review" / "config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(load().config_enum_errors(cfg), [])

    def test_each_enum_key_reports_an_unknown_value(self):
        kh = load()
        for key, cfg in (("auto_approve.mode", {"auto_approve": {"mode": "bogus"}}),
                         ("auto_comment.mode", {"auto_comment": {"mode": "on"}}),
                         ("auto_comment.approve_on_clean", {"auto_comment": {"approve_on_clean": "bogus"}}),
                         ("auto_comment.approve_on_clean", {"auto_comment": {"approve_on_clean": {"mode": "x"}}}),
                         ("auto_comment.on_stop", {"auto_comment": {"on_stop": "ignore"}})):
            with self.subTest(cfg=cfg):
                found = kh.config_enum_errors(cfg)
                self.assertEqual(len(found), 1, found)
                self.assertIn(key, found[0])

    def test_valid_values_and_an_object_with_a_valid_mode_pass(self):
        cfg = {"auto_approve": {"mode": "shadow"}, "auto_comment": {"mode": "live", "on_stop": "hold",
                                                                     "approve_on_clean": {"mode": "live"}}}
        self.assertEqual(load().config_enum_errors(cfg), [])
        self.assertEqual(load().config_enum_errors({}), [])

    def test_null_false_and_a_null_mode_read_as_off_like_the_script(self):
        kh = load()
        for v in (None, False, {"mode": None}, {"mode": False}, {}):
            with self.subTest(v=v):
                self.assertEqual(kh.config_enum_errors({"auto_comment": {"approve_on_clean": v}}), [])
        for v in (0, True, ["live"], {"mode": 3}, ""):
            with self.subTest(v=v):
                self.assertEqual(len(kh.config_enum_errors({"auto_comment": {"approve_on_clean": v}})), 1)

    def test_the_retry_window_must_be_a_positive_number(self):
        kh = load()
        for ok in (6, 0.5, 24):
            self.assertEqual(kh.config_enum_errors({"auto_comment": {"approve_pending_hours": ok}}), [])
        for bad in (0, -1, "6", True, None.__class__.__name__):
            found = kh.config_enum_errors({"auto_comment": {"approve_pending_hours": bad}})
            self.assertEqual(len(found), 1, bad)
            self.assertIn("approve_pending_hours", found[0])

    def test_the_full_run_section_prints_red_for_an_unknown_enum_value(self):
        kh = load()
        with tempfile.TemporaryDirectory(prefix="kit-enums-test.") as tmp:
            d = Path(tmp) / ".context" / "state" / "pr-review"
            d.mkdir(parents=True)
            (d / "config.json").write_text(json.dumps({"auto_comment": {"approve_on_clean": "bogus"}}))
            old = kh.CTX
            kh.CTX = Path(tmp) / ".context"
            try:
                r = kh.Report()
                kh.pr_review_config_check(r)
            finally:
                kh.CTX = old
        text = "\n".join(r.lines)
        self.assertEqual(r.counts[kh.ERR], 1, text)
        self.assertIn("unknown enum value", text)
        self.assertIn("auto_comment.approve_on_clean", text)

    def test_lint_config_with_no_config_exits_0_with_a_line(self):
        with tempfile.TemporaryDirectory(prefix="kit-enums-test.") as tmp:
            (Path(tmp) / ".context").mkdir()
            env = {**os.environ, "CONTEXT_ROOT": str(Path(tmp) / ".context")}
            r = subprocess.run([sys.executable, str(SCRIPT), "--lint-config"], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("no pr-review config", r.stdout)

    def run_lint(self, cfg):
        with tempfile.TemporaryDirectory(prefix="kit-enums-test.") as tmp:
            d = Path(tmp) / ".context" / "state" / "pr-review"
            d.mkdir(parents=True)
            (d / "config.json").write_text(json.dumps(cfg))
            env = {**os.environ, "CONTEXT_ROOT": str(Path(tmp) / ".context")}
            return subprocess.run([sys.executable, str(SCRIPT), "--lint-config"], env=env, capture_output=True,
                                  text=True, timeout=60)

    def test_lint_config_reports_an_unknown_enum_value_and_exits_2(self):
        r = self.run_lint({"auto_comment": {"approve_on_clean": "bogus"}})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("unknown enum value", r.stdout)
        self.assertIn("auto_comment.approve_on_clean", r.stdout)

    def test_lint_config_is_quiet_on_a_good_config(self):
        r = self.run_lint({"auto_comment": {"mode": "off", "approve_on_clean": {"mode": "shadow"}}})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("unknown enum value", r.stdout)

    def test_walk_auto_dive_is_an_enum(self):
        kh = load()
        for v in ("none", "warn", "all"):
            with self.subTest(v=v):
                self.assertEqual(kh.config_enum_errors({"walk": {"auto_dive": v}}), [])
        found = kh.config_enum_errors({"walk": {"auto_dive": "some"}})
        self.assertEqual(len(found), 1, found)
        self.assertIn("walk.auto_dive", found[0])

    def test_a_placeholder_in_a_live_gate_warns_once_each_and_off_is_quiet(self):
        kh = load()
        day = kh.dt.date(2026, 12, 3)
        cfg = {"auto_approve": {"mode": "shadow", "decided": "<YYYY-MM-DD>", "shadow_review_due": "<YYYY-MM-DD>",
                                "require_bot_review": ["<org>/<repo-a>", "acme/real"]}}
        self.assertEqual(len(kh.config_placeholder_warnings(cfg, day)), 3, kh.config_placeholder_warnings(cfg, day))
        cfg["auto_approve"]["mode"] = "live"
        self.assertEqual(len(kh.config_placeholder_warnings(cfg, day)), 3)
        cfg["auto_approve"]["mode"] = "off"
        self.assertEqual(kh.config_placeholder_warnings(cfg, day), [])
        self.assertEqual(kh.config_placeholder_warnings({}, day), [])

    def test_a_past_shadow_review_due_warns_and_a_future_one_does_not(self):
        kh = load()
        day = kh.dt.date(2026, 12, 3)
        def cfg(due, mode="shadow"):
            return {"auto_approve": {"mode": mode, "decided": "2026-01-01", "shadow_review_due": due}}
        past = kh.config_placeholder_warnings(cfg("2026-12-02"), day)
        self.assertEqual(len(past), 1, past)
        self.assertIn("past", past[0])
        self.assertEqual(kh.config_placeholder_warnings(cfg("2026-12-03"), day), [])
        self.assertEqual(kh.config_placeholder_warnings(cfg("2027-01-01"), day), [])
        self.assertEqual(kh.config_placeholder_warnings(cfg("2026-12-02", "off"), day), [])

    def test_the_full_run_section_warns_on_the_kits_own_example(self):
        kh = load()
        with tempfile.TemporaryDirectory(prefix="kit-enums-test.") as tmp:
            d = Path(tmp) / ".context" / "state" / "pr-review"
            d.mkdir(parents=True)
            (d / "config.json").write_text((KIT / "pr-review" / "config.example.json").read_text(encoding="utf-8"))
            old = kh.CTX
            kh.CTX = Path(tmp) / ".context"
            try:
                r = kh.Report()
                kh.pr_review_config_check(r)
            finally:
                kh.CTX = old
        text = "\n".join(r.lines)
        self.assertEqual(text.count("is still the placeholder"), 2, text)
        self.assertIn("require_bot_review", text)


if __name__ == "__main__":
    unittest.main()
