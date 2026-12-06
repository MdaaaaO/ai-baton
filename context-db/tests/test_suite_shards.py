"""The suite's shards and the check names that gate on them.

`macos` runs the full suite in three parallel shards (`run_parallel.py --shard n/3`): the shards of the real module
set must be disjoint and together every module once, and a bad `--shard` value must exit 2 before anything runs.
The make variable that carries the shard reaches the runner only from the top-level call. And auto-merge.yml's
REQUIRED and GATED names must each be the name a job of ci.yml (matrix expanded) or of another workflow renders to,
with no matrix job behind a GATED name carrying a job-level `if:` (a matrix job skipped by it reports one check under
the unexpanded name, so the per-shard names never report). Stdlib unittest. Run:
make -C .claude/context-db test T=test_suite_shards."""
import itertools
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

from tests import run_parallel

TESTS = Path(__file__).resolve().parent
KIT = TESTS.parents[1]
WORKFLOWS = KIT / ".github" / "workflows"


def size(names):
    return sum((TESTS / f"{n}.py").stat().st_size for n in names)


class Shards(unittest.TestCase):
    def test_the_shards_of_the_real_module_set_are_disjoint_and_run_every_module_once(self):
        names = run_parallel.modules([])
        self.assertGreater(len(names), 100)
        for count in (2, 3):
            with self.subTest(shards=count):
                parts = [run_parallel.shard_of(names, i, count) for i in range(1, count + 1)]
                every = [n for part in parts for n in part]
                self.assertEqual(len(every), len(set(every)), "a module is in two shards")
                self.assertEqual(sorted(every), sorted(names))
                self.assertTrue(all(parts), "a shard is empty")

    def test_the_shards_are_balanced_by_file_size(self):
        names = run_parallel.modules([])
        for count in (2, 3):
            sizes = [size(run_parallel.shard_of(names, i, count)) for i in range(1, count + 1)]
            self.assertLess(max(sizes) - min(sizes), max(sizes) * 0.05, sizes)

    def test_a_shard_is_the_same_on_every_call_and_starts_longest_first(self):
        names = run_parallel.modules([])
        one = run_parallel.shard_of(names, 1, 3)
        self.assertEqual(one, run_parallel.shard_of(list(reversed(names)), 1, 3))
        self.assertEqual(one, run_parallel.longest_first(one))

    def run_shard(self, value, *modules):
        return subprocess.run([sys.executable, str(TESTS / "run_parallel.py"), "--shard", value, "-j", "1", *modules],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=TESTS.parent)

    def test_a_bad_shard_value_exits_2_before_anything_runs(self):
        for bad in ("0/2", "3/2", "a/b", "1/0", "1", "1/2/3", "-1/2", "", "0/3", "4/3"):
            with self.subTest(shard=bad):
                r = self.run_shard(bad)
                self.assertEqual(r.returncode, 2)
                self.assertNotIn("== tests.", r.stdout)

    def test_the_two_shards_of_named_modules_run_each_once(self):
        got = []
        for i in (1, 2):
            r = self.run_shard(f"{i}/2", "test_python_floor", "test_portable_lib")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            got += re.findall(r"^== tests\.(\w+)", r.stdout, re.M)
        self.assertEqual(sorted(got), ["test_portable_lib", "test_python_floor"])

    def make_n(self, level, **extra):
        env = {k: v for k, v in os.environ.items() if k not in ("MAKELEVEL", "MAKEFLAGS", "MFLAGS")}
        if level:
            env["MAKELEVEL"] = str(level)
        out = subprocess.run(["make", "-C", str(TESTS.parent), "-n", "test", "TEST_SHARD=1/3",
                              *(f"{k}={v}" for k, v in extra.items())], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_make_passes_the_shard_only_from_the_top_level_call(self):
        self.assertIn("--shard 1/3", self.make_n(0))
        # what a test's own `make test` sees: the outer run's variables, one level down
        self.assertNotIn("--shard", self.make_n(1))

    def test_make_with_t_runs_that_one_module_whole(self):
        for level in (0, 1):
            cmd = self.make_n(level, T="test_kb")
            self.assertIn("unittest tests.test_kb", cmd)
            self.assertNotIn("--shard", cmd)


def jobs(text):
    """{job id: its block of text} of a workflow file."""
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([\w-]+):\n", body, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def rendered_names(job_id, block):
    """The check names a job renders to: its `name:` (or its id) with `${{ matrix.<axis> }}` expanded over the matrix."""
    m = re.search(r"^    name: (.+)$", block, re.M)
    name = m.group(1).strip() if m else job_id
    axes = {}
    mx = re.search(r"^    strategy:\n(?:      .*\n|\n)*?      matrix:\n((?:        .*\n)+)", block, re.M)
    if mx:
        for am in re.finditer(r"^        (\w+): \[(.*)\]$", mx.group(1), re.M):
            axes[am.group(1)] = [v.strip().strip("'\"") for v in am.group(2).split(",")]
    if not axes:
        return [name]
    out = []
    for combo in itertools.product(*axes.values()):
        n = name
        for axis, value in zip(axes, combo):
            n = n.replace("${{ matrix.%s }}" % axis, value)
        out.append(n)
    return out


def has_matrix(block):
    return re.search(r"^    strategy:\n(?:      .*\n|\n)*?      matrix:", block, re.M) is not None


def job_level_if(block):
    head = block.split("\n    steps:", 1)[0]
    return re.search(r"^    if: ", head, re.M) is not None


def gate_names(auto_merge):
    required = re.search(r"^      REQUIRED: (.+)$", auto_merge, re.M).group(1).split(",")
    gated = re.search(r"^      GATED: (.+)$", auto_merge, re.M).group(1).split(";")
    return [n.strip() for n in required], [n.strip() for n in gated]


def problems(ci, auto_merge, others):
    """What is wrong with the gate names against the workflow texts: a list of messages, empty when sound."""
    required, gated = gate_names(auto_merge)
    ci_jobs = jobs(ci)
    names = {}
    for jid, block in ci_jobs.items():
        for n in rendered_names(jid, block):
            names[n] = jid
    for other in others:
        for jid, block in jobs(other).items():
            for n in rendered_names(jid, block):
                names.setdefault(n, jid)
    out = []
    for n in required + gated:
        if n not in names:
            out.append(f"auto-merge.yml names '{n}', which no job renders to")
    for n in gated:
        jid = names.get(n)
        if jid in ci_jobs and has_matrix(ci_jobs[jid]) and job_level_if(ci_jobs[jid]):
            out.append(f"job '{jid}' behind GATED '{n}' combines a matrix with a job-level `if:`: skipped, it reports "
                       "one check under the unexpanded name and the per-shard names never report")
    return out


class GatedNamesReport(unittest.TestCase):
    def texts(self):
        ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        am = (WORKFLOWS / "auto-merge.yml").read_text(encoding="utf-8")
        others = [p.read_text(encoding="utf-8") for p in sorted(WORKFLOWS.glob("*.yml")) if p.name != "ci.yml"]
        return ci, am, others

    def test_every_gate_name_is_the_rendered_name_of_a_job_and_no_matrix_job_is_skipped_by_if(self):
        self.assertEqual(problems(*self.texts()), [])

    SHARD_JOBS = ("macos", "macos-2", "macos-3")

    def test_the_three_macos_shard_jobs_are_gated_by_name_and_run_shards_1_to_3_of_3_once(self):
        ci, am, _ = self.texts()
        _, gated = gate_names(am)
        by_id = jobs(ci)
        names = [n for j in self.SHARD_JOBS for n in rendered_names(j, by_id[j])]
        self.assertEqual(len(names), 3)
        self.assertLessEqual(set(names), set(gated))
        runs = [re.findall(r"make -C context-db test TEST_SHARD=(\d+/\d+)\n", by_id[j]) for j in self.SHARD_JOBS]
        self.assertEqual(runs, [["1/3"], ["2/3"], ["3/3"]])

    def test_the_shard_jobs_are_plain_jobs_skipped_by_their_own_if(self):
        """each shard reports under its own name, `skipped` when changed-paths says no: the state the GATED loop accepts."""
        ci, _, _ = self.texts()
        for j in self.SHARD_JOBS:
            block = jobs(ci)[j]
            self.assertFalse(has_matrix(block), j)
            self.assertTrue(job_level_if(block), j)
            self.assertIn("needs: changed-paths\n", block)

    def test_the_check_fails_on_a_matrix_job_with_a_job_level_if(self):
        """the shape of head 0a05308: one matrix job `macos`, three shards, a job-level `if:`."""
        ci, am, others = self.texts()
        by_id = jobs(ci)
        macos = by_id["macos"].replace("    name: macos 1/3 (portable.sh, bash/sh/dash parse)\n",
                                       "    name: macos ${{ matrix.shard }}/3 (portable.sh, bash/sh/dash parse)\n")
        macos = macos.replace("    runs-on:", "    strategy:\n      fail-fast: false\n      matrix:\n        shard: [1, 2, 3]\n    runs-on:", 1)
        head, tail = ci.split("\n  macos:\n", 1)
        rest = tail.split("\n  forced-signing:\n", 1)[1]
        broken = head + "\n  macos:\n" + macos + "\n  forced-signing:\n" + rest
        self.assertEqual(rendered_names("macos", macos)[0], "macos 1/3 (portable.sh, bash/sh/dash parse)")
        self.assertTrue(any("job-level" in p for p in problems(broken, am, others)), problems(broken, am, others))

    def test_the_check_fails_on_a_gate_name_no_job_renders_to(self):
        ci, am, others = self.texts()
        broken = am.replace("macos 3/3 (", "macos 4/3 (", 1)
        self.assertNotEqual(broken, am)
        self.assertTrue(any("macos 4/3" in p for p in problems(ci, broken, others)))


if __name__ == "__main__":
    unittest.main()
