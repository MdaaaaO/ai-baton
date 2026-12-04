"""session-register/zombie-sweep.sh --kill writes a notice to the owner's terminal before it sends SIGTERM (#839).

The fixture is built here: a temp registry, a temp TMPDIR for the heartbeat log, a `ps` stub first on PATH that
answers `-o tty=` with a temp file (or `?`) and passes every other call to the real `ps`, and a throw-away owner
process the test started and names by exact PID. Nothing outside the temp dir is signalled or written."""
from __future__ import annotations
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
SWEEP = KIT / "skills" / "session-register" / "zombie-sweep.sh"
sys.path.insert(0, str(HERE.parent))
from tests import hermetic_env  # noqa: E402

# stands in for claude (comm `node`): on SIGTERM it copies what the terminal file holds at that moment
OWNER = """#!/bin/sh
trap 'cat "$TTY_FILE" > "$SEEN_FILE" 2>/dev/null; echo term > "$TERM_FILE"; kill $! 2>/dev/null; exit 0' TERM
sleep 300 &
wait $!
while :; do wait $! 2>/dev/null || sleep 1; done
"""
PS_STUB = """#!/bin/sh
# answers the terminal questions for the owner pid only; every other pid has no terminal
case "$*" in
  *"-o tty="*) case "$*" in *"-p $OWNER_PID"*) echo "$STUB_TTY";; *) echo "?";; esac; exit 0;;
  *"tpgid="*) case "$*" in *"-p $OWNER_PID"*) echo "$STUB_TPGID $STUB_PGID";; *) echo "- -";; esac; exit 0;;
esac
exec "$REAL_PS" "$@"
"""


class ZombieNoticeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name).resolve()
        self.t = t
        self.logs = t / "t" / f"ai-baton-{os.getuid()}"
        self.logs.mkdir(parents=True)
        self.ctx = t / "ws" / ".context"
        (self.ctx / "sessions").mkdir(parents=True)
        (t / "bin").mkdir()
        self.owner_exe = t / "bin" / "node"
        self.owner_exe.write_text(OWNER)
        self.owner_exe.chmod(0o755)
        stubdir = t / "stub"
        stubdir.mkdir()
        (stubdir / "ps").write_text(PS_STUB)
        (stubdir / "ps").chmod(0o755)
        self.tty = t / "pane.tty"
        self.tty.write_text("")
        self.seen = t / "seen.txt"
        self.term = t / "term.txt"
        self.env = dict(hermetic_env(t), TMPDIR=str(t / "t"), CONTEXT_ROOT=str(self.ctx),
                        PATH=f"{stubdir}:{os.environ.get('PATH', '')}", REAL_PS=shutil.which("ps") or "ps",
                        TTY_FILE=str(self.tty), SEEN_FILE=str(self.seen), TERM_FILE=str(self.term))
        self.procs: list[subprocess.Popen] = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=10)
        self.tmp.cleanup()

    def start(self, name: str, ended_at: str | None = "2026-12-03T09:41:07Z", trap: bool = True) -> int:
        """trap=True: a script owner that records the terminal at SIGTERM (skips where a script's comm is not its
        file name). trap=False: a copy of sleep named node, which has the same comm on every platform."""
        env = dict(self.env)
        if trap:
            exe = self.owner_exe
        else:
            exe = self.t / "bin" / "node-sleep" / "node"
            exe.parent.mkdir(exist_ok=True)
            shutil.copy(shutil.which("sleep") or "sleep", exe)
        argv = [str(exe)] if trap else [str(exe), "300"]
        owner = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        loop = subprocess.Popen(["sleep", "300"])
        self.procs += [owner, loop]
        comm = subprocess.run(["ps", "-o", "comm=", "-p", str(owner.pid)], capture_output=True, text=True).stdout.strip()
        if comm != "node":
            self.skipTest("this process's comm is not its file name here")
        time.sleep(0.3)   # let the owner install its trap
        (self.logs / f"heartbeat-{name}.log").write_text(
            f"2026-12-03 09:00 AM UTC start name={name} owner={owner.pid} interval=21600 session=none\n")
        (self.logs / f"heartbeat-{name}.pid").write_text(f"{loop.pid}\n")
        (self.ctx / "sessions" / f"{name}.md").write_text(
            f"---\nsession: {name}\nstatus: ended\n" + (f"ended_at: {ended_at}\n" if ended_at else "") + "---\n")
        self.owner = owner
        return owner.pid

    def sweep(self, tty: str, tpgid: str = "same") -> subprocess.CompletedProcess:
        pgid = os.getpgid(self.owner.pid)
        env = dict(self.env, STUB_TTY=tty, OWNER_PID=str(self.owner.pid), STUB_PGID=str(pgid),
                   STUB_TPGID=str(pgid if tpgid == "same" else tpgid))
        return subprocess.run(["bash", str(SWEEP), "--kill"], env=env, capture_output=True, text=True, timeout=60)

    def wait_term(self):
        for _ in range(50):
            if self.term.exists() or self.owner.poll() is not None:
                return
            time.sleep(0.1)

    def test_notice_written_before_sigterm(self):
        pid = self.start("lane-topic")
        r = self.sweep(str(self.tty))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"NOTIFIED lane-topic owner={pid}", r.stdout)
        self.assertIn(f"KILLED lane-topic owner={pid}", r.stdout)
        self.assertLess(r.stdout.index("NOTIFIED"), r.stdout.index("KILLED"))
        self.wait_term()
        self.assertTrue(self.term.exists(), "the owner never got SIGTERM")
        seen = self.seen.read_text()   # what the pane held when SIGTERM arrived
        self.assertIn("ai-baton: session lane-topic did its handoff at 09:41Z.", seen)
        self.assertIn("SIGTERM, exit code 143", seen)
        self.assertIn("No work is lost. You can close this pane.", seen)

    def test_no_time_when_row_has_no_ended_at(self):
        self.start("lane-topic", ended_at=None, trap=False)
        r = self.sweep(str(self.tty))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ai-baton: session lane-topic did its handoff.", self.tty.read_text())

    def test_owner_without_terminal_is_still_ended(self):
        pid = self.start("lane-topic")
        r = self.sweep("?")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"NOTICE SKIPPED lane-topic owner={pid}", r.stdout)
        self.assertNotIn("NOTIFIED", r.stdout)
        self.assertIn(f"KILLED lane-topic owner={pid}", r.stdout)
        self.wait_term()
        self.assertTrue(self.term.exists(), "the owner never got SIGTERM")
        self.assertEqual(self.tty.read_text(), "")

    def killed(self, pid: int) -> bool:
        try:
            self.owner.wait(timeout=10)
        except subprocess.TimeoutExpired:
            return False
        return self.owner.returncode != 0 or self.term.exists()

    def test_unwritable_terminal_is_still_ended(self):
        pid = self.start("lane-topic", trap=False)
        r = self.sweep(str(self.t / "no-such-dir" / "tty"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"NOTICE SKIPPED lane-topic owner={pid}", r.stdout)
        self.assertIn(f"KILLED lane-topic owner={pid}", r.stdout)
        self.assertTrue(self.killed(pid))

    def test_a_terminal_that_never_drains_does_not_hold_the_sweep(self):
        import fcntl
        import pty
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        fl = fcntl.fcntl(slave, fcntl.F_GETFL)
        fcntl.fcntl(slave, fcntl.F_SETFL, fl | os.O_NONBLOCK)
        full = 0   # fill the buffer (nobody reads the master) until a notice-sized write is refused 5 times running
        for _ in range(2000):
            try:
                os.write(slave, b"x" * 4096)
                full = 0
            except BlockingIOError:
                try:
                    os.write(slave, b"x" * 256)
                    full = 0
                except BlockingIOError:
                    full += 1
                    if full >= 5:
                        break
                    time.sleep(0.1)
        self.assertGreaterEqual(full, 5, "could not fill the pty")
        pid = self.start("lane-topic", trap=False)
        t0 = time.monotonic()
        r = self.sweep(os.ttyname(slave))
        self.assertLess(time.monotonic() - t0, 20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"NOTICE SKIPPED lane-topic owner={pid}", r.stdout)
        self.assertIn(f"KILLED lane-topic owner={pid}", r.stdout)
        self.assertTrue(self.killed(pid))

    def test_a_fifo_with_no_reader_is_skipped_and_the_owner_ended(self):
        fifo = self.t / "pane.fifo"
        os.mkfifo(fifo)
        pid = self.start("lane-topic", trap=False)
        r = self.sweep(str(fifo))
        self.assertIn(f"NOTICE SKIPPED lane-topic owner={pid}", r.stdout)
        self.assertIn(f"KILLED lane-topic owner={pid}", r.stdout)
        self.assertTrue(self.killed(pid))

    def test_a_pane_another_process_owns_gets_no_notice(self):
        pid = self.start("lane-topic", trap=False)
        r = self.sweep(str(self.tty), tpgid="999999")   # the terminal's foreground group is not the owner's
        self.assertIn(f"NOTICE SKIPPED lane-topic owner={pid}", r.stdout)
        self.assertIn(f"KILLED lane-topic owner={pid}", r.stdout)
        self.assertEqual(self.tty.read_text(), "")
        self.assertTrue(self.killed(pid))

    def test_control_bytes_in_a_name_never_reach_the_terminal(self):
        self.start("lane-topic", trap=False)
        # the log's name is data: rewrite it with an escape byte and a space
        log = self.logs / "heartbeat-lane-topic.log"
        log.write_text(log.read_text().replace("name=lane-topic", "name=lane\x1b]52;x\x07topic"))
        (self.ctx / "sessions" / "lane\x1b]52;x\x07topic.md").write_text(
            "---\nsession: x\nstatus: ended\nended_at: 2026-12-03T09:41:07Z\n---\n")
        self.sweep(str(self.tty))
        text = self.tty.read_text()
        self.assertIn("lane52xtopic", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)

    def test_list_mode_writes_no_notice(self):
        self.start("lane-topic")
        env = dict(self.env, STUB_TTY=str(self.tty), OWNER_PID=str(self.owner.pid))
        r = subprocess.run(["bash", str(SWEEP)], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertNotIn("NOTIFIED", r.stdout)
        self.assertEqual(self.tty.read_text(), "")
        self.assertIsNone(self.owner.poll())


if __name__ == "__main__":
    unittest.main()
