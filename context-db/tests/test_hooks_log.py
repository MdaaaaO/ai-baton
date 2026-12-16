"""Every hook command in hooks/hooks.json leaves a trace when it fails (DW-3 of #805).

Each command is run the way Claude Code runs it (`sh -c`, the payload on stdin) against a fake `$CLAUDE_PLUGIN_ROOT`
whose engine scripts all raise: the command still exits 0 with nothing on stdout, and the session's hooks.log gains
one line naming the command and its exit code, never the payload. `hooks/log-fail.sh`, the wrapper the commands share,
is also checked on its own: a passing run writes nothing and passes stdin and stdout through, `--rc` hands the exit
code back, `--keep-stderr` keeps a passing run's notes, a symlinked log, a FIFO at the log's path or a log at its size
cap takes no line (and a FIFO never hangs the hook), and a run with no scratch dir writes nowhere. The first
SessionStart command runs its three calls through the same wrapper: one line per failing call.
Stdlib unittest. Run: make -C .claude/context-db test T=test_hooks_log."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
HOOKS = json.loads((KIT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
CLONE_HOOKS = json.loads((KIT / "settings.json").read_text(encoding="utf-8"))["hooks"]
SECRET = "payload-" + "marker-7f3a"  # what the hook gets on stdin: it must never reach the log

RAISES = "import sys\nsys.stdin.read()\nraise RuntimeError('stub ' + ' '.join(sys.argv[1:3]) + ' failed')\n"
PROFILE = ("import os, sys, pathlib\n"
           "if sys.argv[1:2] == ['scratch']:\n"
           "    if os.environ.get('STUB_NO_SCRATCH'): sys.exit(2)\n"
           "    d = pathlib.Path(os.environ['KIT_SCRATCH']); d.mkdir(parents=True, exist_ok=True); print(d)\n"
           "else:\n"
           "    raise RuntimeError('stub kit_profile ' + sys.argv[1] + ' failed')\n")


def commands(hooks: dict = HOOKS) -> list[tuple[str, str]]:
    return [(f"{event}[{i}.{j}]", h["command"]) for event, groups in hooks.items()
            for i, g in enumerate(groups) for j, h in enumerate(g["hooks"])]


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "kit"
        (self.root / "hooks").mkdir(parents=True)
        shutil.copy(KIT / "hooks" / "log-fail.sh", self.root / "hooks" / "log-fail.sh")
        self.bin = self.root / "context-db" / "bin"
        self.bin.mkdir(parents=True)
        for name in ("ctx_sync.py", "ctx_adapter.py", "carousel_check.py"):
            (self.bin / name).write_text(RAISES, encoding="utf-8")
        (self.bin / "kit_profile.py").write_text(PROFILE, encoding="utf-8")
        self.scratch = self.tmp / "scratch"
        self.log = self.scratch / "hooks.log"

    def run_sh(self, cmd: str, stdin: str = "", timeout: int = 60, **env: str) -> subprocess.CompletedProcess:
        base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "WORKSPACE_"))}
        return subprocess.run(["sh", "-c", cmd], input=stdin, capture_output=True, text=True, timeout=timeout,
                              env={**base, "CLAUDE_PLUGIN_ROOT": str(self.root), "KIT_SCRATCH": str(self.scratch), **env})

    def lines(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def payload(self) -> str:
        return json.dumps({"hook_event_name": "PreToolUse", "prompt": SECRET, "tool_input": {"content": SECRET}})


class EveryCommandLeavesOneLine(Fixture):
    def test_the_file_has_the_commands_this_test_expects(self):
        self.assertEqual(len(commands()), 10)

    def test_each_wrapped_command_that_raises_leaves_one_line_and_never_fails_the_session(self):
        self.assertTrue(all("log-fail.sh" in c for _, c in commands()))
        wrapped = [(n, c) for n, c in commands() if "kit_profile.py" not in c]
        self.assertEqual(len(wrapped), 9)  # the first SessionStart command has a test of its own below
        for name, cmd in wrapped:
            with self.subTest(name):
                before = len(self.lines())
                r = self.run_sh(cmd, self.payload())
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
                new = self.lines()[before:]
                self.assertEqual(len(new), 1, new)
                script = cmd.split("/context-db/bin/", 1)[1].split('"', 1)[0]
                self.assertRegex(new[0], rf"^\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\dZ hook {script} .* exit 1: "
                                         r"RuntimeError: stub .* failed$")
                self.assertNotIn(SECRET, new[0])
                self.assertTrue(cmd.rstrip().endswith("|| true"))

    def test_the_first_session_start_command_leaves_one_line_per_failing_call(self):
        [(_, cmd)] = [(n, c) for n, c in commands() if "kit_profile.py" in c]
        r = self.run_sh(cmd, "{}", CLAUDE_ENV_FILE=str(self.tmp / "env"))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn(f"session-env failed writing to {self.tmp / 'env'} - see {self.log}", r.stdout)
        self.assertIn("could not load WORKSPACE.md", r.stdout)
        lines = self.lines()
        self.assertEqual(len(lines), 3, lines)
        for line, sub in zip(lines, ("session-env", "workspace-rules", "link-repo-skills")):
            self.assertRegex(line, rf"^\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\dZ hook kit_profile\.py {sub}( \S+)? exit 1: "
                                   rf"RuntimeError: stub kit_profile {sub} failed$")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no FIFOs on this platform")
    def test_a_fifo_at_the_log_path_never_hangs_the_first_command(self):
        [(_, cmd)] = [(n, c) for n, c in commands() if "kit_profile.py" in c]
        self.scratch.mkdir()
        os.mkfifo(self.log)
        r = self.run_sh(cmd, "{}", timeout=20, CLAUDE_ENV_FILE=str(self.tmp / "env"))
        self.assertEqual(r.returncode, 0)
        self.assertIn("(no log available)", r.stdout)


class CloneInstall(Fixture):
    """The root settings.json (a clone install): `$CLAUDE_PROJECT_DIR/.claude` holds the kit (DW-1, DW-2 of #932)."""

    def setUp(self):
        super().setUp()
        self.proj = self.tmp / "proj"
        kit = self.proj / ".claude"
        (kit / "hooks").mkdir(parents=True)
        shutil.copy(KIT / "hooks" / "log-fail.sh", kit / "hooks" / "log-fail.sh")
        (kit / "context-db").mkdir()
        (kit / "context-db" / "bin").symlink_to(self.bin)
        (kit / "sync.sh").write_text("echo progress\necho 'sync broke' >&2\nexit 5\n", encoding="utf-8")

    def run_clone(self, cmd: str, stdin: str = "") -> subprocess.CompletedProcess:
        return self.run_sh(cmd, stdin, CLAUDE_PROJECT_DIR=str(self.proj), CLAUDE_ENV_FILE=str(self.tmp / "env"))

    def test_each_command_that_fails_leaves_one_line_and_the_hook_exits_0(self):
        cmds = commands(CLONE_HOOKS)
        self.assertEqual(len(cmds), 11)
        for name, cmd in cmds:
            with self.subTest(name):
                before = len(self.lines())
                r = self.run_clone(cmd, self.payload())
                self.assertEqual((r.returncode, r.stderr), (0, ""))
                if "session-env" in cmd:  # nothing else sets $BATON on a clone, so the session is told as well
                    self.assertRegex(r.stdout, r"^ai-baton: \$BATON is not set, [^\n]*\n$")
                else:
                    self.assertEqual(r.stdout, "")
                new = self.lines()[before:]
                self.assertEqual(len(new), 1, new)
                # the wrapper cuts the name to 80 characters: a long temp path (macOS) can cut `sync.sh` itself
                self.assertRegex(new[0], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ hook (sh \S+|\w+\.py .*) exit \d+: \S")
                if " hook sh " in new[0]:
                    self.assertIn(f"sh {str(self.proj)[:60]}", new[0])
                    self.assertIn("exit 5: sync broke", new[0])
                self.assertNotIn(SECRET, new[0])

    def test_a_command_that_prints_to_stdout_still_reaches_the_caller(self):
        (self.bin / "carousel_check.py").write_text("import sys\nsys.stdin.read()\nprint('{\"decision\": \"block\"}')\n",
                                                    encoding="utf-8")
        [cmd] = [c for _, c in commands(CLONE_HOOKS) if "carousel_check.py" in c]
        r = self.run_clone(cmd, self.payload())
        self.assertEqual((r.returncode, r.stdout, r.stderr, self.lines()), (0, '{"decision": "block"}\n', "", []))


class EveryHookCommandIsWrapped(unittest.TestCase):
    """DW-3 of #932: the two installs cannot drift. A command ending in `|| true` must run through log-fail.sh; the
    plugin's first SessionStart command (it calls kit_profile.py and logs by itself, through the same wrapper) is the
    one command that does not end in `|| true`."""

    def test_no_command_of_either_file_ends_in_or_true_without_the_wrapper(self):
        for label, hooks in (("hooks/hooks.json", HOOKS), ("settings.json", CLONE_HOOKS)):
            for name, cmd in commands(hooks):
                with self.subTest(f"{label} {name}"):
                    if cmd.rstrip().endswith("|| true"):
                        self.assertIn("hooks/log-fail.sh", cmd)
                    else:
                        self.assertEqual((label, "kit_profile.py" in cmd), ("hooks/hooks.json", True), cmd)

    def test_the_plugin_exception_is_the_first_session_start_command_only(self):
        loose = [n for n, c in commands(HOOKS) if not c.rstrip().endswith("|| true")]
        self.assertEqual(loose, ["SessionStart[0.0]"])
        self.assertEqual([n for n, c in commands(CLONE_HOOKS) if not c.rstrip().endswith("|| true")], [])


class Wrapper(Fixture):
    def wrap(self, code: str, stdin: str = "", **env: str) -> subprocess.CompletedProcess:
        return self.run_sh(f'sh "{self.root}/hooks/log-fail.sh" python3 -c "$CODE" one two', stdin, CODE=code, **env)

    def test_a_passing_run_passes_stdin_and_stdout_through_and_logs_nothing(self):
        r = self.wrap("import sys; sys.stderr.write('noise\\n'); print(sys.stdin.read().upper())", "in")
        self.assertEqual((r.returncode, r.stdout, r.stderr, self.lines()), (0, "IN\n", "", []))

    def test_a_plain_failure_logs_its_first_stderr_line_cut_to_200(self):
        r = self.wrap("import sys; sys.stderr.write('x' * 300 + '\\nsecond\\n'); print('{}'); sys.exit(3)")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "{}\n", ""))
        [line] = self.lines()
        self.assertTrue(line.endswith(" exit 3: " + "x" * 200), line)

    def test_a_symlinked_log_takes_no_line(self):
        self.scratch.mkdir()
        target = self.tmp / "elsewhere"
        target.write_text("", encoding="utf-8")
        self.log.symlink_to(target)
        self.assertEqual(self.wrap("raise SystemExit(1)").returncode, 0)
        self.assertEqual(target.read_text(encoding="utf-8"), "")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no FIFOs on this platform")
    def test_a_fifo_at_the_log_path_takes_no_line_and_never_hangs(self):
        self.scratch.mkdir()
        os.mkfifo(self.log)
        r = self.run_sh(f'sh "{self.root}/hooks/log-fail.sh" python3 -c "raise SystemExit(1)"', timeout=20)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_rc_hands_back_the_exit_code_and_keep_stderr_keeps_a_passing_runs_notes(self):
        w = f'sh "{self.root}/hooks/log-fail.sh"'
        self.assertEqual(self.run_sh(f'{w} --rc python3 -c "raise SystemExit(4)"').returncode, 4)
        self.assertEqual(self.run_sh(f'{w} --rc python3 -c "pass"').returncode, 0)
        r = self.run_sh(f'{w} --keep-stderr python3 -c "import sys; sys.stderr.write(\'a note\\nsecond\\n\')"')
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.lines()[-2:], ["a note", "second"])

    def test_a_log_at_its_cap_takes_no_line(self):
        self.scratch.mkdir()
        self.log.write_text("x" * 1048576, encoding="utf-8")
        self.wrap("raise SystemExit(1)")
        self.assertEqual(self.log.stat().st_size, 1048576)

    def test_no_scratch_dir_writes_nowhere(self):
        r = self.wrap("raise SystemExit(1)", STUB_NO_SCRATCH="1")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["kit"])


if __name__ == "__main__":
    unittest.main()
