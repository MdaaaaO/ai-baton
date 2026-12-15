"""The store's ignore list covers the work files of a session's own folder (#913): `sessions/<name>/*` and
`sessions/archive/<name>/*` are no docs, while the session files `sessions/<name>.md` and
`sessions/archive/<name>.md` stay validated; `adopt` brings a store with the old list forward.
The pattern test needs no ctx; the end-to-end ones use the pinned ctx when this machine has it. Temp dirs only."""
from __future__ import annotations
import fnmatch
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
from tests.test_ctx_adapter import REAL_CTX  # noqa: E402

DATA = KIT / "context-db" / "ctx-store"
ADAPTER = KIT / "context-db" / "bin" / "ctx_adapter.py"
OLD_IGNORE = ["README.md", "**/README.md", "memory/**", "bin/**", "_templates/**", "**/_templates/**", "handoff/**",
              "on-call/handoff/**", "state/**"]
SESSION_DOC = "---\nsession: s1\nstatus: active\n---\n# S\n"
BAD_DOC = "---\nsession: s\nstatus: bogus\n---\n# S\n"  # fails the schema
WORK = "# a pull request body\n\nno frontmatter\n"


def ignored(rel: str) -> bool:
    patterns = json.loads((DATA / "ctx-store.json").read_text(encoding="utf-8"))["ignore"]
    return any(fnmatch.fnmatchcase(rel, p) for p in patterns)  # ctx matches key + ".md" with fnmatchcase


class Patterns(unittest.TestCase):
    def test_work_files_are_ignored_and_session_files_are_not(self):
        for rel in ("sessions/s1/pr.md", "sessions/archive/s1/pr.md", "sessions/s1/deep/er/x.md", "sessions/a/x.md",
                    "sessions/ar/x.md", "sessions/archiv/x.md", "sessions/archive-2/x.md", "sessions/archived/x.md",
                    "sessions/Zed/x.md", "sessions/archive/a/x.md"):
            self.assertTrue(ignored(rel), rel)
        for rel in ("sessions/s1.md", "sessions/archive/s1.md", "sessions/archive.md", "sessions/a.md",
                    "sessions/_ledger.md", "sessions/archive/_x.md", "epic/e.md", "notes.md",
                    "team/sessions/x/y.md", "team/sessions/archive/x/y.md"):  # the patterns are anchored at the root
            self.assertFalse(ignored(rel), rel)


@unittest.skipUnless(REAL_CTX, "the pinned ctx is not installed on this machine")
class Validate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name).resolve()
        self.root = self.t / "ws" / ".context"
        self.root.mkdir(parents=True)
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("KIT_CTX", "CTX_STORE", "CTX_ACTOR", "CLAUDE_CODE_SESSION_ID")}
        self.env.update(CONTEXT_ROOT=str(self.root), XDG_CACHE_HOME=str(self.t / "cache"), KIT_CTX=str(REAL_CTX),
                        CTX_NO_WALK="1", KIT_SCRATCH=str(self.t / "scratch"))

    def tearDown(self):
        self.tmp.cleanup()

    def run_py(self, *args: str, script: Path = ADAPTER):
        return subprocess.run([sys.executable, str(script), *args], env=self.env, capture_output=True, text=True,
                              cwd=self.t, timeout=120)

    def put(self, rel: str, text: str) -> None:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def validate(self) -> subprocess.CompletedProcess:
        return subprocess.run([str(REAL_CTX), "--store", str(self.root), "validate"], env=self.env,
                              capture_output=True, text=True, cwd=self.t, timeout=120)

    def test_work_files_give_no_finding_and_a_session_file_with_bad_frontmatter_still_does(self):
        self.assertEqual(self.run_py("adopt").returncode, 0)
        for rel in ("sessions/s1/pr.md", "sessions/archive/s1/reply.md", "sessions/s1/deep/x.md"):
            self.put(rel, WORK)
        self.put("sessions/s1.md", SESSION_DOC)
        r = self.validate()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("sessions/s1/", r.stderr + r.stdout)
        # a real doc next to the work files is still read
        self.put("sessions/s2.md", BAD_DOC)
        self.put("sessions/archive/s3.md", BAD_DOC)
        self.put("sessions/s2/pr.md", WORK)
        r = self.validate()
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("SCHEMA_VIOLATION sessions/s2", r.stderr)
        self.assertIn("SCHEMA_VIOLATION sessions/archive/s3", r.stderr)
        self.assertNotIn("sessions/s2/pr", r.stderr)
        self.assertNotIn("reply", r.stderr)

    def test_adopt_brings_a_store_with_the_old_ignore_list_forward(self):
        old = json.loads((DATA / "ctx-store.json").read_text(encoding="utf-8"))
        old["ignore"] = OLD_IGNORE
        (self.t / "old.json").write_text(json.dumps(old, indent=2), encoding="utf-8")
        init = subprocess.run([str(REAL_CTX), "--store", str(self.root), "init", "--settings", str(self.t / "old.json"),
                               "--types", str(DATA / "types"), "--upgrade"], env=self.env, capture_output=True,
                              text=True, cwd=self.t, timeout=120)
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)
        self.assertEqual(json.loads((self.root / "ctx-store.json").read_text(encoding="utf-8"))["ignore"], OLD_IGNORE)
        self.put("sessions/s1/pr.md", WORK)
        self.assertEqual(self.validate().returncode, 3)  # the old list: a work file is a finding
        r = self.run_py("adopt")
        self.assertIn(r.returncode, (0,), r.stdout + r.stderr)
        want = json.loads((DATA / "ctx-store.json").read_text(encoding="utf-8"))["ignore"]
        self.assertEqual(json.loads((self.root / "ctx-store.json").read_text(encoding="utf-8"))["ignore"], want)
        self.assertEqual(self.validate().returncode, 0)


if __name__ == "__main__":
    unittest.main()
