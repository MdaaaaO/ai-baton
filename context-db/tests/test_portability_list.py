"""tests/portability.txt, the list of modules the portability legs of ci.yml run (macos, forced-signing, python-floor).

A leg that names a module which does not exist would silently run less than it claims, so the list is held to the
files of tests/: every name exists, none is repeated or padded, and no test module sits where the full run cannot
reach it. Stdlib unittest. Run: make -C .claude/context-db test T=test_portability_list."""
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import run_parallel

TESTS = Path(__file__).resolve().parent
LIST = TESTS / "portability.txt"


def entries():
    """(line number, raw line) of every non-comment, non-blank line of the list."""
    out = []
    for no, raw in enumerate(LIST.read_text(encoding="utf-8").splitlines(), 1):
        if raw.strip() and not raw.lstrip().startswith("#"):
            out.append((no, raw))
    return out


class ListFile(unittest.TestCase):
    def test_every_name_is_an_existing_module(self):
        missing = [raw for _, raw in entries() if not (TESTS / f"{raw.strip()}.py").is_file()]
        self.assertEqual(missing, [], "portability.txt names a module that has no file in tests/")

    def test_no_name_is_repeated(self):
        names = [raw.strip() for _, raw in entries()]
        dupes = sorted({n for n in names if names.count(n) > 1})
        self.assertEqual(dupes, [], "portability.txt lists a module twice")

    def test_no_name_is_padded_with_blanks(self):
        padded = [(no, raw) for no, raw in entries() if raw != raw.strip()]
        self.assertEqual(padded, [], "portability.txt has a name padded with blanks")

    def test_every_name_is_reachable_by_the_full_run(self):
        full = {p.stem for p in TESTS.glob("test_*.py")}
        outside = [raw for _, raw in entries() if raw.strip() not in full]
        self.assertEqual(outside, [], "a listed module the full run (tests/test_*.py) would not reach")

    def test_the_list_is_not_empty_and_is_a_subset(self):
        names = [raw for _, raw in entries()]
        self.assertGreater(len(names), 0)
        self.assertLess(len(names), len(list(TESTS.glob("test_*.py"))), "the list must be a subset, not the full suite")

    def test_the_reader_returns_the_committed_list_in_full_run_order(self):
        """a --list run starts its modules longest first, as a full run does, not in file order."""
        got = run_parallel.read_list(LIST)
        self.assertEqual(sorted(got), sorted(raw for _, raw in entries()))
        full = [m for m in run_parallel.modules([]) if m in set(got)]
        self.assertEqual(got, full)
        sizes = [(TESTS / f"{m}.py").stat().st_size for m in got]
        self.assertEqual(sizes, sorted(sizes, reverse=True))


class EveryModuleIsReachable(unittest.TestCase):
    def test_a_test_case_lives_in_a_module_the_full_run_collects(self):
        """a file holding a TestCase but not named test_*.py is neither on the list nor in the full run: it never runs.
        Helpers (fakes, fixtures, run_parallel.py, install_smoke.py) hold no TestCase class."""
        stray = []
        for p in sorted(TESTS.glob("*.py")):
            if p.name.startswith("test_") or p.name == "__init__.py":
                continue
            if re.search(r"^class \w+\(.*TestCase.*\):", p.read_text(encoding="utf-8"), re.M):
                stray.append(p.name)
        self.assertEqual(stray, [], "a test module outside test_*.py is reached by neither the list nor the full run")


class RunnerRefusesABadList(unittest.TestCase):
    def run_list(self, body):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "list.txt"
            f.write_text(body, encoding="utf-8")
            return subprocess.run([sys.executable, str(TESTS / "run_parallel.py"), "--list", str(f)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_a_missing_module_exits_2_naming_it(self):
        r = self.run_list("test_no_such_module_anywhere\n")
        self.assertEqual(r.returncode, 2)
        self.assertIn("test_no_such_module_anywhere", r.stderr)

    def test_a_duplicate_or_padded_name_exits_2(self):
        self.assertEqual(self.run_list("test_kb\ntest_kb\n").returncode, 2)
        self.assertEqual(self.run_list(" test_kb\n").returncode, 2)

    def test_an_empty_list_argument_exits_2_instead_of_running_the_full_suite(self):
        r = subprocess.run([sys.executable, str(TESTS / "run_parallel.py"), "--list", ""],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("== tests.", r.stdout)

    def test_make_refuses_one_module_and_a_list_together(self):
        r = subprocess.run(["make", "-C", str(TESTS.parent), "test", "T=test_kb", "TEST_LIST=tests/portability.txt"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("give one of them", r.stderr)

    def test_a_missing_list_file_exits_2(self):
        r = subprocess.run([sys.executable, str(TESTS / "run_parallel.py"), "--list", str(TESTS / "no-such-list.txt")],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
