"""Follow-ups of #910: the release preview of sync.sh lists the kit's bin/ (DW-2), and the zombie sweep's
notice names the caller that ran it (DW-3, #839). Both run against throw-away fixtures only."""
from __future__ import annotations
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
SYNC = KIT / "sync.sh"
sys.path.insert(0, str(HERE.parent))
from tests import test_zombie_notice as zn  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


class PreviewListsBinTest(unittest.TestCase):
    def test_release_preview_lists_the_kits_bin(self):
        """On origin/main this fails: the preview's pathspec had context-db/bin/ but not bin/ (a changed
        bin/kgh ran unattended after --accept without showing up)."""
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d).resolve() / "repo"
            (repo / "bin").mkdir(parents=True)
            _git(repo, "init", "-q")
            (repo / "bin" / "kgh").write_text("one\n")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-qm", "first")
            first = _git(repo, "rev-parse", "HEAD").strip()
            (repo / "bin" / "kgh").write_text("two\n")
            _git(repo, "commit", "-qam", "change the wrapper")
            second = _git(repo, "rev-parse", "HEAD").strip()
            # only write_preview() is taken out of sync.sh; sourcing the whole script would run a sync
            src = SYNC.read_text()
            start = src.index("write_preview() {")
            fn = src[start:src.index("\n}\n", start) + 3]
            preview = Path(d) / "preview"
            script = f'log() {{ :; }}\nPREVIEW={preview}\n{fn}\nwrite_preview v9.9.9 {first} {second}\n'
            subprocess.run(["sh", "-c", script], cwd=repo, check=True, capture_output=True)
            text = preview.read_text()
            self.assertIn("other files that run unattended:\nbin/kgh", text)


class NoticeNamesCallerTest(zn.ZombieNoticeTest):
    def run_sweep(self, *args: str, env_extra: dict | None = None) -> str:
        pgid = os.getpgid(self.owner.pid)
        env = dict(self.env, STUB_TTY=str(self.tty), OWNER_PID=str(self.owner.pid), STUB_PGID=str(pgid),
                   STUB_TPGID=str(pgid), **(env_extra or {}))
        r = subprocess.run(["bash", str(zn.SWEEP), "--kill", *args], env=env, capture_output=True, text=True, timeout=60)
        return r.stdout + r.stderr

    def test_a_manual_run_is_not_the_daily_sweep(self):
        self.start("lane-topic", trap=False)
        self.run_sweep()
        seen = self.tty.read_text()
        self.assertIn("A sweep run by hand ends this process now", seen)
        self.assertNotIn("daily sweep", seen)

    def test_a_named_caller_is_named(self):
        self.start("lane-topic", trap=False)
        self.run_sweep("--caller", "kit-health")
        self.assertIn("The sweep run by kit-health ends this process now", self.tty.read_text())

    def test_the_daily_sweep_is_only_the_heartbeats(self):
        self.start("lane-topic", trap=False)
        self.run_sweep(env_extra={"ZOMBIE_SWEEP_CALLER": "heartbeat"})
        self.assertIn("The daily sweep ends this process now", self.tty.read_text())

    def test_a_bad_caller_is_refused(self):
        r = subprocess.run(["bash", str(zn.SWEEP), "--caller", "a b;c"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("usage: zombie-sweep.sh", r.stderr)


# the inherited notice tests already run in test_zombie_notice; only the ones above belong here
for _n in [n for n in dir(zn.ZombieNoticeTest) if n.startswith("test_")]:
    setattr(NoticeNamesCallerTest, _n, None)
if __name__ == "__main__":
    unittest.main()
