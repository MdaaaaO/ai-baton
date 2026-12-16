"""kit-health reads the pr-review state directory from PR_REVIEW_HOME where it is set (#911).
Stdlib unittest. Run: make -C context-db test."""
from __future__ import annotations
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parents[2]


def load_kit_health():
    spec = importlib.util.spec_from_file_location("kit_health_review_home", KIT / "skills" / "kit-health" / "kit-health.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


class ReviewHome(unittest.TestCase):
    def run_check(self, env: dict, ctx: Path):
        kh = load_kit_health()
        kh.CTX = ctx
        r = kh.Report()
        base = {k: v for k, v in os.environ.items() if k != "PR_REVIEW_HOME"}
        with mock.patch.dict(os.environ, {**base, **env}, clear=True), mock.patch.object(kh.kit_profile, "get", return_value=""):
            kh.pr_review_config_check(r)
            self.home = kh.pr_review_home()
        return kh, r

    def test_set_home_is_the_directory_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = Path(tmp).resolve() / "ctx"
            home = Path(tmp).resolve() / "elsewhere"
            home.mkdir()
            (home / "config.json").write_text("{not json", encoding="utf-8")
            _kh, r = self.run_check({"PR_REVIEW_HOME": str(home)}, ctx)
            self.assertEqual(self.home, home)
            self.assertTrue(any("not valid JSON" in l and "elsewhere" in l for l in r.lines), r.lines)

    def test_set_home_with_a_good_config_reads_it_not_the_workspace_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = Path(tmp).resolve() / "ctx"
            (ctx / "state" / "pr-review").mkdir(parents=True)
            (ctx / "state" / "pr-review" / "config.json").write_text("{not json", encoding="utf-8")
            home = Path(tmp).resolve() / "elsewhere"
            home.mkdir()
            (home / "config.json").write_text(json.dumps({"sweep_repos": []}), encoding="utf-8")
            __kh, r = self.run_check({"PR_REVIEW_HOME": str(home)}, ctx)
            self.assertFalse(any("not valid JSON" in l for l in r.lines), r.lines)

    def test_unset_home_falls_back_to_the_workspace_state_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = Path(tmp).resolve() / "ctx"
            ctx.mkdir()
            _kh, r = self.run_check({}, ctx)
            self.assertEqual(self.home, ctx / "state" / "pr-review")
            self.assertTrue(any("missing" in l for l in r.lines), r.lines)

    def test_empty_and_whitespace_values_follow_the_shell_default_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = Path(tmp).resolve() / "ctx"
            ctx.mkdir()
            self.run_check({"PR_REVIEW_HOME": ""}, ctx)
            self.assertEqual(self.home, ctx / "state" / "pr-review")  # empty: the default, as ${VAR:-default}
            self.run_check({"PR_REVIEW_HOME": " "}, ctx)
            self.assertEqual(self.home, Path(" "))  # whitespace-only: taken literally, as the shell does

    def test_missing_config_under_a_set_home_says_to_copy_the_example(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / "elsewhere"
            home.mkdir()
            _kh, r = self.run_check({"PR_REVIEW_HOME": str(home)}, Path(tmp).resolve() / "ctx")
            self.assertTrue(any("config.example.json" in l and "setup.sh seeds it" not in l for l in r.lines), r.lines)

    def test_lint_config_reads_the_set_home(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / "elsewhere"
            home.mkdir()
            (home / "config.json").write_text(json.dumps({"auto_approve": {"mode": "bogus"}}), encoding="utf-8")
            env = dict(os.environ, PR_REVIEW_HOME=str(home), CONTEXT_ROOT=str(Path(tmp) / "ctx"))
            p = subprocess.run([sys.executable, str(KIT / "skills" / "kit-health" / "kit-health.py"), "--lint-config"],
                               env=env, capture_output=True, text=True)
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
