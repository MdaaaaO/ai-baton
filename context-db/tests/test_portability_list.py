"""The list files the portability legs of ci.yml run: tests/portability.txt (macos, in two shards) and tests/signing.txt
(forced-signing); python-floor runs the full suite.

A leg that names a module which does not exist would silently run less than it claims, so each list is held to the
files of tests/: every name exists, none is repeated or padded, and no test module sits where the full run cannot
reach it. The two shards of the macos list are disjoint and together run every listed module once. Stdlib unittest.
Run: make -C .claude/context-db test T=test_portability_list."""
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import run_parallel

TESTS = Path(__file__).resolve().parent
LIST = TESTS / "portability.txt"
SIGNING = TESTS / "signing.txt"
LISTS = (LIST, SIGNING)


def entries(path=LIST):
    """(line number, raw line) of every non-comment, non-blank line of a list."""
    out = []
    for no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if raw.strip() and not raw.lstrip().startswith("#"):
            out.append((no, raw))
    return out


class ListFile(unittest.TestCase):
    def each(self):
        for path in LISTS:
            with self.subTest(list=path.name):
                yield path

    def test_every_name_is_an_existing_module(self):
        for path in self.each():
            missing = [raw for _, raw in entries(path) if not (TESTS / f"{raw.strip()}.py").is_file()]
            self.assertEqual(missing, [], f"{path.name} names a module that has no file in tests/")

    def test_no_name_is_repeated(self):
        for path in self.each():
            names = [raw.strip() for _, raw in entries(path)]
            dupes = sorted({n for n in names if names.count(n) > 1})
            self.assertEqual(dupes, [], f"{path.name} lists a module twice")

    def test_no_name_is_padded_with_blanks(self):
        for path in self.each():
            padded = [(no, raw) for no, raw in entries(path) if raw != raw.strip()]
            self.assertEqual(padded, [], f"{path.name} has a name padded with blanks")

    def test_every_name_is_reachable_by_the_full_run(self):
        full = {p.stem for p in TESTS.glob("test_*.py")}
        for path in self.each():
            outside = [raw for _, raw in entries(path) if raw.strip() not in full]
            self.assertEqual(outside, [], f"a module of {path.name} the full run (tests/test_*.py) would not reach")

    def test_each_list_is_not_empty_and_is_a_subset(self):
        for path in self.each():
            names = [raw for _, raw in entries(path)]
            self.assertGreater(len(names), 0)
            self.assertLess(len(names), len(list(TESTS.glob("test_*.py"))), "a list must be a subset, not the full suite")

    def test_the_signing_list_is_inside_the_portability_list(self):
        self.assertLessEqual({r for _, r in entries(SIGNING)}, {r for _, r in entries(LIST)})

    def test_the_reader_returns_each_committed_list_in_full_run_order(self):
        """a --list run starts its modules longest first, as a full run does, not in file order."""
        for path in self.each():
            got = run_parallel.read_list(path)
            self.assertEqual(sorted(got), sorted(raw for _, raw in entries(path)))
            full = [m for m in run_parallel.modules([]) if m in set(got)]
            self.assertEqual(got, full)
            sizes = [(TESTS / f"{m}.py").stat().st_size for m in got]
            self.assertEqual(sizes, sorted(sizes, reverse=True))


class Shards(unittest.TestCase):
    def test_the_two_shards_of_each_list_are_disjoint_and_run_every_module_once(self):
        for path in LISTS:
            with self.subTest(list=path.name):
                names = run_parallel.read_list(path)
                a, b = run_parallel.shard_of(names, 1, 2), run_parallel.shard_of(names, 2, 2)
                self.assertEqual(set(a) & set(b), set())
                self.assertEqual(sorted(a + b), sorted(names))

    def test_the_two_shards_of_the_full_suite_are_disjoint_and_complete(self):
        names = run_parallel.modules([])
        a, b = run_parallel.shard_of(names, 1, 2), run_parallel.shard_of(names, 2, 2)
        self.assertEqual(set(a) & set(b), set())
        self.assertEqual(sorted(a + b), sorted(names))

    def test_the_shards_are_balanced_by_file_size(self):
        names = run_parallel.read_list(LIST)
        size = lambda ms: sum((TESTS / f"{m}.py").stat().st_size for m in ms)
        a, b = size(run_parallel.shard_of(names, 1, 2)), size(run_parallel.shard_of(names, 2, 2))
        self.assertLess(abs(a - b), max(a, b) * 0.05)

    def test_a_shard_is_the_same_on_every_call_and_starts_longest_first(self):
        names = run_parallel.read_list(LIST)
        one = run_parallel.shard_of(names, 1, 3)
        self.assertEqual(one, run_parallel.shard_of(list(reversed(names)), 1, 3))
        self.assertEqual(one, run_parallel.longest_first(one))

    def test_a_bad_shard_value_exits_2_before_anything_runs(self):
        for bad in ("0/2", "3/2", "a/b", "1/0", "1", "1/2/3", "-1/2", ""):
            with self.subTest(shard=bad):
                r = subprocess.run([sys.executable, str(TESTS / "run_parallel.py"), "--list", str(LIST), "--shard", bad],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                self.assertEqual(r.returncode, 2)
                self.assertNotIn("== tests.", r.stdout)

    def test_a_shard_runs_with_and_without_a_list(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "l.txt"
            f.write_text("test_python_floor\ntest_portable_lib\n", encoding="utf-8")
            for extra in (["--list", str(f)], ["test_python_floor", "test_portable_lib"]):
                got = []
                for i in (1, 2):
                    r = subprocess.run([sys.executable, str(TESTS / "run_parallel.py"), "--shard", f"{i}/2", "-j", "1",
                                        *extra], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=TESTS.parent)
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    got += re.findall(r"^== tests\.(\w+)", r.stdout, re.M)
                self.assertEqual(sorted(got), ["test_portable_lib", "test_python_floor"])

    def make_n(self, level, **extra):
        env = {k: v for k, v in __import__("os").environ.items() if k not in ("MAKELEVEL", "MAKEFLAGS", "MFLAGS")}
        if level:
            env["MAKELEVEL"] = str(level)
        out = subprocess.run(["make", "-C", str(TESTS.parent), "-n", "test", "TEST_LIST=tests/portability.txt",
                              "TEST_SHARD=1/2", *(f"{k}={v}" for k, v in extra.items())], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_make_passes_the_list_and_shard_only_from_the_top_level_call(self):
        top = self.make_n(0)
        self.assertIn("--list tests/portability.txt", top)
        self.assertIn("--shard 1/2", top)
        nested = self.make_n(1)  # what a test's own `make test` sees: the outer run's variables, one level down
        self.assertNotIn("--list", nested)
        self.assertNotIn("--shard", nested)

    def test_make_with_t_runs_that_one_module_whole(self):
        for level in (0, 1):
            cmd = self.make_n(level, T="test_kb")
            self.assertIn("unittest tests.test_kb", cmd)
            self.assertNotIn("--shard", cmd)
            self.assertNotIn("--list", cmd)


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

    def test_a_missing_list_file_exits_2(self):
        r = subprocess.run([sys.executable, str(TESTS / "run_parallel.py"), "--list", str(TESTS / "no-such-list.txt")],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
