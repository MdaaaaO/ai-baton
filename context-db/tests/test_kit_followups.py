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
from tests import test_heartbeat as hb  # noqa: E402
from tests import test_zombie_notice as zn  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


class PreviewListsBinTest(unittest.TestCase):
    def test_release_preview_lists_the_kits_bin(self):
        """On origin/main this fails: the preview's pathspec had context-db/bin/ but not bin/ (a changed bin/kgh,
        context-db/Makefile or sync-check.sh ran unattended after --accept without showing up)."""
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d).resolve() / "repo"
            (repo / "bin").mkdir(parents=True)
            (repo / "context-db").mkdir()
            (repo / "context-db" / "Makefile").write_text("a\n")
            (repo / "sync-check.sh").write_text("a\n")
            _git(repo, "init", "-q")
            (repo / "bin" / "kgh").write_text("one\n")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-qm", "first")
            first = _git(repo, "rev-parse", "HEAD").strip()
            (repo / "bin" / "kgh").write_text("two\n")
            (repo / "context-db" / "Makefile").write_text("b\n")
            (repo / "sync-check.sh").write_text("b\n")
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
            unattended = text.split("other files that run unattended:\n")[1].split()
            self.assertEqual(sorted(unattended), ["bin/kgh", "context-db/Makefile", "sync-check.sh"])


HB = KIT / "skills" / "session-register" / "heartbeat.sh"


class NoticeNamesCallerTest(zn.ZombieNoticeTest):
    def run_sweep(self, *args: str, env_extra: dict | None = None) -> subprocess.CompletedProcess:
        pgid = os.getpgid(self.owner.pid)
        env = dict(self.env, STUB_TTY=str(self.tty), OWNER_PID=str(self.owner.pid), STUB_PGID=str(pgid),
                   STUB_TPGID=str(pgid), **(env_extra or {}))
        return subprocess.run(["bash", str(zn.SWEEP), "--kill", *args], env=env, capture_output=True, text=True, timeout=60)

    def test_no_flag_is_a_manual_sweep_even_under_a_heartbeat_looking_ancestor(self):
        self.start("lane-topic", trap=False)
        # an ancestor whose command line merely mentions heartbeat.sh must not make the sweep "daily"
        fake = self.t / "heartbeat.sh"
        fake.write_text("#!/bin/bash\nbash \"$@\"\n")
        pgid = os.getpgid(self.owner.pid)
        env = dict(self.env, STUB_TTY=str(self.tty), OWNER_PID=str(self.owner.pid), STUB_PGID=str(pgid), STUB_TPGID=str(pgid))
        subprocess.run(["bash", str(fake), str(zn.SWEEP), "--kill"], env=env, capture_output=True, text=True, timeout=60)
        seen = self.tty.read_text()
        self.assertIn("A sweep run by hand ends this process now", seen)
        self.assertNotIn("daily sweep", seen)

    def test_a_named_caller_is_named(self):
        self.start("lane-topic", trap=False)
        self.run_sweep("--caller", "kit-health")
        self.assertIn("The sweep run by kit-health ends this process now", self.tty.read_text())

    def test_the_heartbeat_flag_prints_the_daily_sweep(self):
        self.start("lane-topic", trap=False)
        self.run_sweep("--caller", "heartbeat")
        self.assertIn("The daily sweep ends this process now", self.tty.read_text())

    def test_the_env_does_not_name_a_caller(self):
        self.start("lane-topic", trap=False)
        self.run_sweep(env_extra={"ZOMBIE_SWEEP_CALLER": "heartbeat"})
        seen = self.tty.read_text()
        self.assertIn("A sweep run by hand", seen)
        self.assertNotIn("daily sweep", seen)

    def test_the_caller_charset_is_checked(self):
        ok = subprocess.run(["bash", str(zn.SWEEP), "--caller", "ok-name_1.x"], env=self.env, capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        for bad in ("a b", "x;y", "$(id)", ""):
            r = subprocess.run(["bash", str(zn.SWEEP), "--caller", bad], env=self.env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, bad)
        r = subprocess.run(["bash", str(zn.SWEEP), "--caller"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


class HeartbeatPassesTheCallerTest(hb.ScheduledSweep):
    def test_the_scheduled_sweep_call_carries_the_heartbeat_caller(self):
        args = self.tmp / "sweep-args"
        self.set_sweep(f'echo "$@" > {args}')
        self.run_tick()
        self.assertEqual(args.read_text().split(), ["--kill", "--min-ended-minutes", "30", "--caller", "heartbeat"])


# the inherited tests already run in their own modules; only the ones above belong here
for _cls, _base in ((NoticeNamesCallerTest, zn.ZombieNoticeTest), (HeartbeatPassesTheCallerTest, hb.ScheduledSweep)):
    for _n in [n for n in dir(_base) if n.startswith("test_")]:
        if _n not in vars(_cls):
            setattr(_cls, _n, None)

del _cls, _base, _n

if __name__ == "__main__":
    unittest.main()
