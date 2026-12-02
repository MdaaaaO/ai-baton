#!/usr/bin/env python3
"""carousel_stats.py — how often sessions use the carousel versus a prose ask, as a table of numbers.

For each of the N most recent main-session transcripts (`transcripts.py` finds them) it counts
  calls  `AskUserQuestion` tool calls
  asks   turns whose final reply ends on a prose ask or offer (`carousel_check.kind`) with no call in that turn,
         split by kind: question (Q), offer (O), waits-list (W)
and the turns and each of those split before and after the session's first compaction (turns that began after a
`compact_boundary` line). The table is numbers only: rows are `S1`, `S2`, … in recency order, then a totals row.
No session id, path, date, project or transcript text is ever printed.

    carousel_stats.py [--latest N]     # default 12
    carousel_stats.py --since YYYY-MM-DD [--until YYYY-MM-DD]
                                       # only sessions that STARTED in the range (UTC date of the first record's
                                       # `timestamp`, both ends included); with a range `--latest` has no limit

The dates are filters only: no date is printed.

Stdlib only.
"""
from __future__ import annotations
import argparse
import datetime
import os
import sys

import carousel_check  # same dir — the one definition of a prose ask
import transcripts  # same dir — the shared transcript reader

COLS = ("turns", "turns_pre", "turns_post", "calls", "asks", "Q", "O", "W", "calls_pre", "asks_pre", "calls_post", "asks_post", "compacted")
KIND_COL = {"question": "Q", "offer": "O", "waits-list": "W"}


def main_transcripts() -> list[str]:
    """Every main-session transcript (no subagent files), most recently written first."""
    sub = os.sep + "subagents" + os.sep
    files = [p for p in transcripts.all_transcripts() if sub not in p]
    return sorted(files, key=lambda p: os.path.getmtime(p), reverse=True)


def count(path: str) -> dict[str, int] | None:
    """One session's counts, or None when it holds no user turn."""
    row = dict.fromkeys(COLS, 0)
    try:
        for t in carousel_check.turns(transcripts.records(path)):
            post = "post" if t["after_compact"] else "pre"
            row["turns"] += 1
            row["turns_" + post] += 1
            row["compacted"] |= int(t["after_compact"])
            row["calls"] += t["carousel"]
            row["calls_" + post] += t["carousel"]
            k = "" if t["carousel"] else carousel_check.kind(t["final"])
            if k:
                row["asks"] += 1
                row["asks_" + post] += 1
                row[KIND_COL[k]] += 1
    except OSError:
        return None
    return row if row["turns"] else None


def started(path: str) -> str:
    """The UTC date (YYYY-MM-DD) of the session's first record that has a `timestamp`, or ''."""
    try:
        for rec in transcripts.records(path):
            ts = rec.get("timestamp")
            if isinstance(ts, str) and ts:
                return ts[:10]
    except OSError:
        pass
    return ""


def in_range(path: str, since: str | None, until: str | None) -> bool:
    """True when the session started on or after `since` and on or before `until` (a bound left None is open)."""
    day = started(path)
    if not day:
        return False
    return (since is None or day >= since) and (until is None or day <= until)


def _date(v: str) -> str:
    try:
        return datetime.date.fromisoformat(v).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"{v!r} is not a YYYY-MM-DD date") from None


def table(rows: list[dict[str, int]]) -> str:
    total = {c: sum(r[c] for r in rows) for c in COLS}
    out = ["| row | " + " | ".join(COLS) + " |", "|---|" + "---|" * len(COLS)]
    for i, r in enumerate(rows, 1):
        out.append(f"| S{i} | " + " | ".join(str(r[c]) for c in COLS) + " |")
    out.append("| total | " + " | ".join(str(total[c]) for c in COLS) + " |")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--latest", type=int, default=12, help="how many recent sessions to count (default 12)")
    p.add_argument("--since", type=_date, metavar="YYYY-MM-DD", help="only sessions that started on or after this date")
    p.add_argument("--until", type=_date, metavar="YYYY-MM-DD", help="only sessions that started on or before this date")
    a = p.parse_args(argv)
    ranged = a.since is not None or a.until is not None
    rows: list[dict[str, int]] = []
    for path in main_transcripts():
        if ranged and not in_range(path, a.since, a.until):
            continue
        r = count(path)
        if r is not None:
            rows.append(r)
        if not ranged and len(rows) >= a.latest:
            break
    if not rows:
        sys.stderr.write("carousel_stats: no session transcript found\n")
        return 3
    print(table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
