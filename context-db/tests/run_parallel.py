#!/usr/bin/env python3
"""Run the engine's unittest suite in parallel: one subprocess per test module, N at a time (#615).

Run serially, the suite outgrew CI's job budgets: 2,640 tests took about ten minutes, enough to cancel the 10-minute
python-floor leg and push every other leg running it to its own limit. Each module runs as
`python -m unittest tests.<module> -v` in a fresh interpreter, so modules share no process state. CONTEXT_ROOT is
dropped from each child's env, so the test package builds that child its own blank store (tests/__init__.py § 3)
and two modules never write one store at the same time.

A module's output prints as one block when it finishes, so blocks never interleave. The longest modules start first
(file size stands in for run time) so the last one to start is a short one. Exit 0 only when every module passed. Exit 2 is a bad --jobs or --shard.

    python3 tests/run_parallel.py [--jobs N] [--shard I/N] [module …]   # from context-db/; `make test [JOBS=N]` calls it

`--shard I/N` runs one of N disjoint, balanced parts of the selected modules (every tests/test_*.py, or the
ones named): the modules are dealt out longest first, each to the part with the least file size so far. The N parts together run every module
once. A value that is not I/N with 1 <= I <= N exits 2 before anything runs.
"""
import argparse
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]  # context-db/, the directory `-m unittest tests.<module>` runs from
TESTS = ENGINE / "tests"
NO_TESTS_RAN = 5  # unittest's exit code (3.12+) for a module that collected no tests: not a failure


def longest_first(names):
    """`names` in the order a full run starts them: file size, largest first (it stands in for run time)."""
    return sorted(names, key=lambda n: ((TESTS / f"{n}.py").stat().st_size, n), reverse=True)


def modules(names):
    if names:
        return [n.removeprefix("tests.").removesuffix(".py") for n in names]
    return longest_first(p.stem for p in TESTS.glob("test_*.py"))


def parse_shard(text):
    """`i/n` as (i, n) with 1 <= i <= n; ValueError on anything else."""
    m = re.fullmatch(r"(\d+)/(\d+)", text)
    if not m or not 1 <= int(m.group(1)) <= int(m.group(2)):
        raise ValueError(f"--shard {text!r} is not i/n with 1 <= i <= n")
    return int(m.group(1)), int(m.group(2))


def shard_of(names, index, count):
    """Shard `index` of `count` of `names` (longest first): each module goes to the shard with the least file size so far.

    Deterministic, disjoint, and the shards together hold every name once; the result keeps longest-first order."""
    loads, dealt = [0] * count, [[] for _ in range(count)]
    for n in longest_first(names):
        k = min(range(count), key=lambda i: (loads[i], i))
        loads[k] += (TESTS / f"{n}.py").stat().st_size
        dealt[k].append(n)
    return dealt[index - 1]


def run_one(module):
    env = {k: v for k, v in os.environ.items() if k != "CONTEXT_ROOT"}
    start = time.monotonic()
    proc = subprocess.run([sys.executable, "-m", "unittest", f"tests.{module}", "-v"], cwd=ENGINE, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    return module, proc.returncode, proc.stdout, time.monotonic() - start


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--jobs", "-j", type=int, default=os.cpu_count() or 2,
                    help="modules run at once (default: the CPU count)")
    ap.add_argument("--shard", metavar="I/N",
                    help="run only shard I of N (1 <= I <= N) of the selected modules, dealt out longest first")
    ap.add_argument("module", nargs="*", help="test modules to run (default: every tests/test_*.py)")
    args = ap.parse_args(argv)
    if args.jobs < 1:
        ap.error("--jobs must be 1 or more")
    shard = None
    if args.shard is not None:
        try:
            shard = parse_shard(args.shard)
        except ValueError as e:
            ap.error(str(e))
    todo = modules(args.module)
    if shard:
        todo = shard_of(todo, *shard)
        if not todo:
            print(f"run_parallel: shard {args.shard} holds no module", file=sys.stderr)
            return 2
    jobs = max(1, min(args.jobs, len(todo)))
    lock = threading.Lock()
    ran = skipped = 0
    failed = []
    start = time.monotonic()

    def report(result):
        nonlocal ran, skipped
        module, rc, out, secs = result
        ok = rc in (0, NO_TESTS_RAN)
        with lock:
            m = re.search(r"^Ran (\d+) tests?", out, re.M)
            ran += int(m.group(1)) if m else 0
            skipped += sum(int(s) for s in re.findall(r"skipped=(\d+)", out.splitlines()[-1] if out else ""))
            if not ok:
                failed.append(module)
            print(f"== tests.{module} ({secs:.1f}s) {'ok' if ok else f'FAILED (exit {rc})'}")
            sys.stdout.write(out if out.endswith("\n") else out + "\n")
            sys.stdout.flush()

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for fut in [pool.submit(run_one, m) for m in todo]:
            report(fut.result())

    print("-" * 70)
    print(f"Ran {ran} tests in {time.monotonic() - start:.1f}s across {len(todo)} modules, {jobs} at a time")
    if failed:
        print(f"FAILED: {len(failed)} module(s): " + " ".join(f"tests.{m}" for m in sorted(failed)))
        return 1
    print(f"OK (skipped={skipped})" if skipped else "OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
