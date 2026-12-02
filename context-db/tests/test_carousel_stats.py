"""carousel_stats.py --since / --until: only sessions that started in the range are counted.

Stdlib unittest. Run: make -C context-db test T=test_carousel_stats."""
from __future__ import annotations
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BIN = Path(__file__).resolve().parent.parent / "bin"
sys.path.insert(0, str(BIN))

import carousel_stats  # noqa: E402


def session(path: Path, start: str, asks: int = 1):
    recs = []
    for i in range(asks):
        recs.append({"type": "user", "timestamp": start if i == 0 else "2099-01-01T00:00:00Z",
                     "message": {"role": "user", "content": "go"}})
        recs.append({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Which one?"}]}})
    path.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")


def run(files, *args):
    out = io.StringIO()
    with mock.patch.object(carousel_stats, "main_transcripts", return_value=[str(f) for f in files]), contextlib.redirect_stdout(out):
        code = carousel_stats.main(list(args))
    return code, out.getvalue()


class Range(unittest.TestCase):
    def test_since_counts_only_sessions_started_on_or_after_the_date_past_the_default_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            new = []
            for i in range(15):  # more than the default of 12
                f = Path(tmp) / f"new{i}.jsonl"
                session(f, "2026-11-20T10:00:00Z")
                new.append(f)
            old = Path(tmp) / "old.jsonl"
            session(old, "2026-11-19T23:59:59Z", asks=3)
            edge = Path(tmp) / "edge.jsonl"
            session(edge, "2026-11-20T00:00:00Z")
            files = [*new, edge, old]
            code, out = run(files, "--since", "2026-11-20")
            self.assertEqual(code, 0)
            rows = [ln.split("|")[1].strip() for ln in out.splitlines()[2:]]
            self.assertEqual(rows, [f"S{i}" for i in range(1, 17)] + ["total"])
            self.assertEqual(out.splitlines()[-1].split("|")[2].strip(), "16")  # turns: one per session
            self.assertNotIn("2026", out)

    def test_until_bounds_the_other_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.jsonl", Path(tmp) / "b.jsonl"
            session(a, "2026-11-10T00:00:00Z")
            session(b, "2026-11-20T00:00:00Z")
            _, out = run([a, b], "--until", "2026-11-15")
            self.assertEqual(len(out.splitlines()), 4)  # header, rule, one session, total

    def test_without_a_range_the_default_limit_holds(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = []
            for i in range(15):
                f = Path(tmp) / f"s{i}.jsonl"
                session(f, "2026-11-20T10:00:00Z")
                files.append(f)
            _, out = run(files)
            self.assertEqual(len(out.splitlines()), 2 + 12 + 1)

    def test_a_bad_date_is_refused(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            carousel_stats.main(["--since", "yesterday"])


if __name__ == "__main__":
    unittest.main()
