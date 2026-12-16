"""A folder a session stands in supplies no code to the kit. Every script below runs for real from inside a folder full
of marker modules (`tests.planted`), does its normal work there, and imports none of them. The rule for the whole tree is
test_engine_hygiene's `InlinePython`; ctx's own start is test_ctx_adapter's `StartsIsolated`.
Stdlib unittest. Run: make -C .claude/context-db test T=test_isolated_starts."""
from __future__ import annotations
import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
BIN = HERE.parent / "bin"
sys.path.insert(0, str(HERE.parent))
from tests import hermetic_env, planted  # noqa: E402
from tests.test_portable_lib import path_without  # noqa: E402


class FromAnotherFolder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        self.ran = self.t / "ran"  # exists once a planted module was imported
        self.clone = planted(self.t / "ws" / "clone", self.ran)
        self.ctx = self.t / "ws" / ".context"
        self.ctx.mkdir()
        self.env = {k: v for k, v in hermetic_env(self.t).items() if not k.startswith("SIGN_QUEUE_")}
        self.env["CONTEXT_ROOT"] = str(self.ctx)

    def here(self, *cmd: str, **env: str) -> subprocess.CompletedProcess:
        """Run `cmd` standing in the planted folder; it must succeed and import nothing from there."""
        r = subprocess.run(list(cmd), cwd=self.clone, env={**self.env, **env}, capture_output=True, text=True, timeout=60)
        self.assertEqual(self.ran.read_text(encoding="utf-8") if self.ran.exists() else "", "", "imported from the folder")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_a_new_context_doc_is_stamped(self):
        r = self.here("sh", str(BIN / "new.sh"), TYPE="epic", DOMAIN="notes", SLUG="a-doc", TITLE="A doc")
        self.assertRegex(Path(r.stdout.strip()).read_text(encoding="utf-8"), r"(?m)^schema_version: epic\.v[1-9]")

    def test_a_commit_job_is_queued(self):
        wt, msg = self.t / "ws" / "repo", self.t / "msg.txt"
        wt.mkdir()
        msg.write_text("fix: change things\n", encoding="utf-8")
        for args in (("init", "-q", "-b", "main"), ("commit", "-q", "--allow-empty", "-m", "chore: seed")):
            subprocess.run(["git", "-C", str(wt), *args], env=self.env, check=True, capture_output=True)
        (wt / "a b.txt").write_text("x\n", encoding="utf-8")
        r = self.here("sh", str(KIT / "skills" / "sign-queue" / "enqueue.sh"), "topic", str(wt), "main", str(msg), "--by", "t",
                      "--ticket", "none", "--epic", "none", "--pr", "1", "--summary", "s", "--files", "a b.txt")
        self.assertIn("queued topic: ", r.stderr)  # the overview line, printed by the last inline program
        self.assertIn('"files": 1', Path(r.stdout.strip().splitlines()[-1]).read_text(encoding="utf-8"))

    def test_the_detach_fallback_for_a_host_without_setsid(self):
        log = self.t / "detached.log"
        self.here("sh", "-c", f'. "{KIT}/skills/_lib/portable.sh"; detach "{log}" sh -c "echo detached"', PATH=path_without("setsid"))
        deadline = time.time() + 10
        while time.time() < deadline and not (log.exists() and "detached" in log.read_text()):
            time.sleep(0.05)
        self.assertIn("detached", log.read_text())
        self.assertFalse(self.ran.exists())

    def test_the_ledger_recipe_of_epic_decompose(self):
        text = (KIT / "skills" / "epic-decompose" / "SKILL.md").read_text(encoding="utf-8")
        [recipe] = [" ".join(span.split()) for span in re.findall(r"`(python3 [^`]*import swarm;[^`]*)`", text)]
        self.here(sys.executable, str(BIN / "swarm.py"), "init", "epic-1", "--repo", "o/r", "--session", "s", "--max-workers", "2")
        r = self.here("sh", "-c", recipe.replace("$E", f'"{BIN}"').replace("<key>", "epic-1"))
        self.assertEqual(json.loads(r.stdout)["max_workers"], 2)

    def test_the_verify_command_of_the_timezone_fact(self):
        facts = json.loads((KIT / "context-db" / "discovery" / "workspace.json").read_text(encoding="utf-8"))["facts"]
        [verify] = [f["verify"] for f in facts if f["key"] == "tz_default"]
        [command] = re.findall(r"`(python3 [^`]*)`", verify)
        self.here("sh", "-c", command.replace("<tz>", "UTC"))


if __name__ == "__main__":
    unittest.main()
