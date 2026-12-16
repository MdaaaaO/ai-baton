"""The kit's git hooks run the code of one checkout: hooks/commit-msg judges with the checker beside it, the committed
tree's own copy only behind KIT_COMMIT_STYLE_FROM_TREE=1, and the `core.hooksPath` line contributors are given is
absolute, so git takes the hooks from that checkout in every worktree."""
from __future__ import annotations
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import hermetic_env

KIT = Path(__file__).resolve().parents[2]
HOOK_SRC = KIT / "hooks" / "commit-msg"


def stub(name: str) -> str:
    """A checker that only records who ran: its name goes to $HOOK_TRACE, exit 0."""
    return f'import os, sys\nopen(os.environ["HOOK_TRACE"], "a").write("{name}\\n")\nsys.exit(0)\n'


class HookChecker(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.trace = self.tmp / "trace"
        self.msg = self.tmp / "msg"
        self.msg.write_text("feat(kit): add a thing\n")
        self.env = {**hermetic_env(self.tmp), "HOOK_TRACE": str(self.trace)}
        self.env.pop("KIT_SKIP_COMMIT_STYLE", None)
        self.env.pop("KIT_COMMIT_STYLE_FROM_TREE", None)

    def put(self, root: Path, rel: str, text: str) -> Path:
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        return f

    def hook_in(self, root: Path) -> Path:
        h = self.put(root, "hooks/commit-msg", HOOK_SRC.read_text())
        h.chmod(0o755)
        return h

    def git(self, *a: str, cwd: Path) -> None:
        subprocess.run(["git", *a], cwd=cwd, env=hermetic_env(self.tmp), check=True, capture_output=True)

    def repo(self, name: str) -> Path:
        r = self.tmp / name
        r.mkdir()
        self.git("init", "-q", "-b", "main", cwd=r)
        return r

    def run_hook(self, hook: Path, cwd: Path, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(hook), str(self.msg)], cwd=cwd, env={**self.env, **env}, capture_output=True, text=True)

    def ran(self) -> list[str]:
        return self.trace.read_text().split() if self.trace.exists() else []

    def test_the_hooks_own_checker_judges_every_tree(self):
        hook_home = self.tmp / "kit"
        self.put(hook_home, "context-db/bin/commit_style.py", stub("own"))
        hook = self.hook_in(hook_home)
        with_one = self.repo("with-a-checker")
        self.put(with_one, "context-db/bin/commit_style.py", stub("tree"))
        for tree in (with_one, self.repo("other")):
            r = self.run_hook(hook, tree)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ran(), ["own", "own"])

    def test_the_trees_checker_runs_only_behind_the_variable(self):
        main = self.repo("main-checkout")
        self.put(main, "context-db/bin/commit_style.py", stub("old"))
        hook = self.hook_in(main)  # core.hooksPath names the main checkout's hooks/
        self.git("add", "-A", cwd=main)
        self.git("commit", "-q", "-m", "init", cwd=main)
        wt = self.tmp / "wt"
        self.git("worktree", "add", "-q", "-b", "topic", str(wt), cwd=main)
        (wt / "context-db/bin/commit_style.py").write_text(stub("new"))  # the branch changes the checker
        for value in (None, "0", "1"):
            r = self.run_hook(hook, wt, **({} if value is None else {"KIT_COMMIT_STYLE_FROM_TREE": value}))
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ran(), ["old", "old", "new"])
        r = self.run_hook(hook, self.repo("other"), KIT_COMMIT_STYLE_FROM_TREE="1")  # a tree without one: the hook's own
        self.assertEqual((r.returncode, self.ran()[-1]), (0, "old"), r.stderr)

    def test_the_documented_hooks_path_takes_no_hook_from_the_tree_in_a_worktree(self):
        row = next(ln for ln in (KIT / "CONTRIBUTING.md").read_text(encoding="utf-8").splitlines() if "core.hooksPath" in ln)
        [line] = re.findall(r"`(git -C ai-baton config core\.hooksPath [^`]+)`", row)
        kit = self.repo("ai-baton")
        self.put(kit, "hooks/post-checkout", "#!/bin/sh\n:\n").chmod(0o755)
        self.git("add", "-A", cwd=kit)
        self.git("commit", "-q", "-m", "init", cwd=kit)
        self.git("checkout", "-q", "-b", "theirs", cwd=kit)
        self.put(kit, "hooks/post-checkout", f"#!/bin/sh\necho tree >> '{self.trace}'\n").chmod(0o755)
        self.git("commit", "-q", "-am", "their hook", cwd=kit)
        self.git("checkout", "-q", "main", cwd=kit)
        subprocess.run(["sh", "-c", line], cwd=self.tmp, env=self.env, check=True)  # from the workspace root
        wt = self.tmp / "wt"
        self.git("worktree", "add", "-q", "--detach", str(wt), "main", cwd=kit)
        self.git("checkout", "-q", "theirs", cwd=wt)
        self.assertEqual(self.ran(), [])

    def test_no_checker_anywhere_passes(self):
        other = self.repo("other")
        hook_home = self.tmp / "bare"
        r = self.run_hook(self.hook_in(hook_home), other)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ran(), [])

    def test_a_failing_checker_refuses_the_commit(self):
        hook_home = self.tmp / "kit"
        self.put(hook_home, "context-db/bin/commit_style.py", "import sys\nsys.exit(1)\n")
        r = self.run_hook(self.hook_in(hook_home), self.repo("other"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("commit refused", r.stderr)


if __name__ == "__main__":
    unittest.main()
