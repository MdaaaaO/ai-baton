#!/usr/bin/env python3
"""release_units.py — the release bumps each changed unit's version, never a pull request (#906).

For every skill or agent with a file changed since the last release tag (what counts as a unit's file is
`review_gate.unit_of`: anything under `skills/<x>/` except README.md, or `agents/<x>.md`), raise `metadata.version` by
one over the version the tag has and set `metadata.updated` to the release date. A unit renamed since the tag is
bumped at its new path from the version its old path had. `review_gate.py` checks a release PR against the same
`plan`, so what this writes and what the gate expects cannot drift. `kit_release` (workspace.mk) runs it
on the release branch after conventional-release's `chore(release): X.Y.Z` commit and commits the result there;
`kit_release_dry` runs it with `--dry-run` to print what the release would bump.

Left as it is:
  - a unit whose version at HEAD is already higher than at the tag (a PR bumped it before #906 merged): no double bump;
  - a unit the tag does not have (new since the tag): its first release is the version it was added at (1);
  - a unit removed since the tag, and every unit with no changed file.

  release_units.py [--repo DIR] [--since REF] [--date YYYY-MM-DD] [--dry-run]

`--since` defaults to the newest `v[0-9]*` tag reachable from HEAD (`git describe`, the tag lookup conventional-release
uses). `--date` defaults to the later of today in UTC and the newest commit date (UTC) since the tag: on a release PR the gate
accepts a bumped unit's `updated` from the base tip's commit date in UTC to tomorrow in UTC (release_day). Prints one line per changed unit (`bump`, `keep`) and a summary.
Exit 0 done (also when nothing needed a bump), 1 a unit's version or updated line is missing or not an integer
(nothing is written) or a write failed, 2 a usage error, no release tag, or a failed git call. Stdlib only.
"""
from __future__ import annotations
import argparse
import re
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import review_gate as gate  # noqa: E402  (unit_of, show, meta: the gate and the release agree on what a unit is)

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class Fail(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code = code


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise Fail(2, f"git {' '.join(args)} failed (exit {r.returncode}) — {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


def last_tag(cwd: Path, ref: str = "HEAD") -> str:
    r = subprocess.run(["git", "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", ref], cwd=cwd,
                       capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        raise Fail(2, f"no `v[0-9]*` tag reachable from {ref} — fetch the tags (`git fetch --tags origin`) or pass "
                      f"--since <ref> ({r.stderr.strip() or 'no output'})")
    return r.stdout.strip()


def read(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as f:  # newline="": a CRLF file is rewritten as CRLF
        return f.read()


def changed_units(cwd: Path, since: str, ref: str = "HEAD") -> dict[str, str]:
    """{unit at `ref`: its path at `since`} for each unit with a file changed, added or renamed between `since` and
    `ref` that `ref` still has. Renames are followed (`-M`), so a unit renamed since the tag keeps its tagged version
    as the base of its bump (#906, DW-10), the same rule the gate applies to a renamed unit in a PR."""
    rec = git(cwd, "diff", "--name-status", "-z", "-M", since, ref).split("\0")
    touched: set[str] = set()
    moved: dict[str, str] = {}  # a unit FILE renamed: new unit → old unit
    i = 0
    while i < len(rec) and rec[i]:
        status = rec[i]
        paths = rec[i + 1:i + 3] if status[0] in "RC" else rec[i + 1:i + 2]
        i += 1 + len(paths)
        touched |= {u for u in (gate.unit_of(x) for x in paths) if u}
        if status[0] == "R" and gate.unit_of(paths[0]) == paths[0] and gate.unit_of(paths[1]) == paths[1]:
            moved[paths[1]] = paths[0]
    return {u: moved.get(u, u) for u in sorted(touched) if gate.show(ref, u, cwd) is not None}


def set_meta(text: str, unit: str, version: int, updated: str) -> str:
    """`text` with the frontmatter's `metadata.version` / `metadata.updated` values replaced, the rest byte for byte."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise Fail(1, f"{unit}: no frontmatter")
    inside, done = False, set()
    for i in range(1, len(lines)):
        line = lines[i]
        if line.strip() == "---":
            break
        if re.match(r"^metadata:\s*$", line):
            inside = True
            continue
        if inside and line[:1] not in (" ", "\t") and line.strip():
            inside = False
        m = re.match(r"^(\s+)(version|updated):(\s*).*?(\r?\n)?$", line) if inside else None
        if m and m.group(2) not in done:
            value = str(version) if m.group(2) == "version" else updated
            lines[i] = f'{m.group(1)}{m.group(2)}:{m.group(3) or " "}"{value}"{m.group(4) or ""}'
            done.add(m.group(2))
    missing = {"version", "updated"} - done
    if missing:
        raise Fail(1, f"{unit}: no `metadata.{sorted(missing)[0]}` line to set")
    return "".join(lines)


def plan(cwd: Path, since: str, ref: str = "HEAD") -> list[tuple[str, int | None, int, str]]:
    """[(unit, version at the tag, version at `ref`, action)] for each changed unit; action is bump or keep:<why>.
    The one plan: release_units writes it, review_gate checks a release PR against it."""
    out = []
    for unit, old in changed_units(cwd, since, ref).items():
        v_head, _u = gate.meta(gate.show(ref, unit, cwd))
        if v_head is None:
            raise Fail(1, f"{unit}: `metadata.version` is missing or not an integer — fix it before the release")
        tagged = gate.show(since, old, cwd)
        if tagged is None:
            out.append((unit, None, v_head, "keep:new since the tag"))
            continue
        v_tag, _t = gate.meta(tagged)
        if v_tag is None:
            raise Fail(1, f"{unit}: `metadata.version` at {since} is not an integer — pass --since a ref where it is")
        out.append((unit, v_tag, v_head, f"keep:already {v_head} > {v_tag} at {since}" if v_head > v_tag else "bump"))
    return out


def utc_today() -> str:
    """Today in UTC, the gate's clock (a test injects a skewed one here)."""
    return datetime.now(timezone.utc).date().isoformat()


def release_day(cwd: Path, since: str, today: str) -> str:
    """The `updated` a bump writes: the later of `today` (UTC) and the newest commit date (UTC) since `since` up to
    HEAD. The gate's floor is the base tip's commit date (review_gate.commit_day); the base tip is one of these
    commits, so a cutter whose clock is behind, or who cuts minutes after a merge that landed past UTC midnight,
    still writes a date the gate accepts. A clock more than a day ahead writes a date the gate refuses as too late,
    and its message says to check the clock."""
    stamps = [int(t) for t in git(cwd, "log", "--format=%ct", f"{since}..HEAD").split()]
    return max([today, *(gate.utc_day(t) for t in stamps)])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="bump metadata.version/updated of every unit changed since the last release tag")
    ap.add_argument("--repo", type=Path, default=None, help="the kit checkout (default: the working directory's git top level)")
    ap.add_argument("--since", default=None, help="the ref to diff from (default: the newest v[0-9]* tag reachable from HEAD)")
    ap.add_argument("--date", default=None, help="metadata.updated to set, YYYY-MM-DD (default: the later of today in UTC and the newest commit date since the tag)")
    ap.add_argument("--dry-run", action="store_true", help="print what would be bumped, write nothing")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code == 0 else 2
    day = a.date if a.date is not None else utc_today()
    try:
        if not DATE.match(day):
            raise ValueError(day)
        date.fromisoformat(day)
    except ValueError:
        print(f"release_units: --date {day!r} is not a YYYY-MM-DD date", file=sys.stderr)
        return 2
    try:
        cwd = (a.repo or Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip())).resolve()
        since = a.since or last_tag(cwd)
        git(cwd, "rev-parse", "--verify", "--quiet", f"{since}^{{commit}}")
        rows = plan(cwd, since)
        if a.date is None:
            day = release_day(cwd, since, day)
        writes = {}
        for unit, v_tag, _v_head, action in rows:
            if action == "bump":
                path = cwd / unit
                writes[path] = set_meta(read(path), unit, v_tag + 1, day)
    except Fail as e:
        print(f"release_units: {e}", file=sys.stderr)
        return e.code
    for unit, v_tag, v_head, action in rows:
        if action == "bump":
            print(f"bump  {unit}  {v_tag} → {v_tag + 1}  updated {day}")
        else:
            print(f"keep  {unit}  {v_head} ({action.split(':', 1)[1]})")
    if not a.dry_run:
        for path, text in writes.items():
            try:
                with open(path, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
            except OSError as e:
                print(f"release_units: writing {path} failed — {e}", file=sys.stderr)
                return 1
    n = len(writes)
    print(f"release_units: {'would bump' if a.dry_run else 'bumped'} {n} unit(s) changed since {since}, kept {len(rows) - n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
