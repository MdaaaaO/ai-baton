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


if __name__ == "__main__":
    unittest.main()
