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
