#!/usr/bin/env python3
"""user_asks.py — the actions that wait for the user, one stored row per item, one file per session.

A session keeps the steps only the user can take (an accept or approval in an external tool, a chat draft to send,
a merge word, an open carousel, a starter to paste, a host command) in `<content-root>/sessions/<name>/asks.tsv`,
beside the `prs.tsv` of the same lane: one writer per file, so parallel sessions never collide, and a successor
copies the file. The header line is

    id<TAB>action<TAB>link<TAB>since<TAB>state<TAB>recheck<TAB>closed<TAB>reason

`id` is `<session>:<n>` and never changes, also when a successor copies the row; `link` is the direct link (a URL),
else the pane ref or the command where no link can exist; `since` and `closed` are UTC stamps; `state` is `now` (the
user can act now), `waits-third-party` or `optional`; `recheck` is the read that shows the item is done (a check
status, a thread read), or `user` when only the user knows; `reason` says why a closed row closed (`done`, or why a
moot item no longer applies). A closed row stays in the file. A session with no `asks.tsv` has no item.

  add   --session NAME --action TEXT [--link LINK] [--state now|waits-third-party|optional] [--recheck TEXT]
        append one open row and print its id; a `now` item needs --link
  close --session NAME ID [--reason TEXT]
        close the row ID (reason `done` when not given); a closed row stays in the file
  list  --session NAME [--closed] [--format table|tsv]
        the open rows of one session, `now` first, then oldest first; --closed adds the closed rows
  list  --all [--format table|tsv]
        the open rows of every live session (a registry row not `ended`), oldest first

`table` is the closing table of a reply (`docs/carousel.md` § Two leaks that are breaches too): one markdown row per
item with its id, its action, its link, since when (with its age) and its state. `tsv` is the file's own columns (`--all`
adds a leading `session` column). Nothing open prints `no open user action`.

`add` and `close` refuse a session with no registry row (`sessions/<name>.md`): an item stored there is never read.
Rows are cut at `\n` only and line 1 must be the header exactly; a value holding a control character (a tab, any
line break, U+2028) is refused.

Exit codes: 0 ok; 1 `close` of an id that is not in the file; 2 a usage error, a bad value (an unknown state, a
control character in a value, a `now` item without a link, a session with no registry row) or a file that cannot be
read or written, or whose line 1 is not the header (one stderr line;
`list --all` still prints the rows of the files it could read, one stderr line per file it could not).
The content root is kit_profile.context_root() (CONTEXT_ROOT, else docs/layout.md's default). Stdlib only.
"""
from __future__ import annotations
import argparse
import os
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import frontmatter  # noqa: E402  — same dir: the one frontmatter parser
from fsutil import atomic_write, locked  # noqa: E402  — same dir

FILE = "asks.tsv"
COLUMNS = ("id", "action", "link", "since", "state", "recheck", "closed", "reason")
HEADER = "\t".join(COLUMNS)
STATES = ("now", "waits-third-party", "optional")  # the table's order: the user can act on `now` first
STAMP_FMT = "%Y-%m-%dT%H:%M:%SZ"
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
NO_LINK = "-"
NOTHING = "no open user action"


class Fail(Exception):
    """A usage, value or I/O problem: main prints it as one stderr line and exits 2."""


class BadFile(Fail):
    """An `asks.tsv` whose line 1 is not HEADER: refused by every command, read as no item by the hook."""


def sessions_dir() -> str:
    """`<content-root>/sessions`, resolved when asked (a hook or a test sets CONTEXT_ROOT before the first call)."""
    import kit_profile  # noqa: E402  — same dir; imported late so a caller that passes its own dir never resolves one
    return os.path.join(str(kit_profile.context_root()), "sessions")


def now_stamp() -> str:
    return datetime.now(timezone.utc).strftime(STAMP_FMT)


def check_name(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise Fail(f"a session name is letters, digits, `.`, `_` and `-`, not {name!r}")
    return name


def check_value(label: str, value: str) -> str:
    """One cell: no control character (a tab, any line break `str.splitlines` knows, U+2028, U+2029, NEL, a form feed,
    the separators 0x1c-0x1e), each of which could cut the row on a later read; leading and trailing blanks dropped."""
    if not isinstance(value, str):
        raise Fail(f"{label} is missing")
    bad = sorted({f"U+{ord(c):04X}" for c in value if unicodedata.category(c) in ("Cc", "Zl", "Zp")})
    if bad:
        raise Fail(f"{label} holds a tab, a line break or another control character ({', '.join(bad)}): one plain line")
    return value.strip()


def check_registered(name: str, sess_dir: str | None = None) -> str:
    """`name` with a registry row (`sessions/<name>.md`): an item stored under any other name is never read."""
    if not os.path.isfile(os.path.join(sess_dir or sessions_dir(), f"{check_name(name)}.md")):
        raise Fail(f"no registry row sessions/{name}.md: register the session first, or check the name")
    return name


def path_of(name: str, sess_dir: str | None = None) -> str:
    return os.path.join(sess_dir or sessions_dir(), check_name(name), FILE)


def parse(text: str, where: str = FILE) -> list[dict]:
    """The rows of an `asks.tsv` text as dicts of COLUMNS. Rows are cut at `\n` only (never at the other breaks
    `str.splitlines` knows, so a value that holds one reads back whole); line 1 must be HEADER exactly, else Fail (a
    BOM or another column order would read the header as an item). An empty text has no row; blank lines and a row
    without an id are skipped, a row with fewer columns reads the missing ones as ''."""
    lines = [ln[:-1] if ln.endswith("\r") else ln for ln in text.split("\n")]
    if not text:
        return []
    if lines[0] != HEADER:
        raise BadFile(f"{where}: line 1 is not the header `{HEADER.replace(chr(9), ' ')}` (tab-separated): fix the file by hand")
    rows = []
    for ln in lines[1:]:
        if not ln.strip():
            continue
        cells = ln.split("\t")
        cells += [""] * (len(COLUMNS) - len(cells))
        row = dict(zip(COLUMNS, cells[:len(COLUMNS)]))
        if row["id"]:
            rows.append(row)
    return rows


def read_file(path: str) -> list[dict]:
    """The rows of the file at `path`; [] when there is none (an old session has no item). OSError,
    UnicodeDecodeError and Fail (a file whose line 1 is not the header) go to the caller: an unreadable file is not
    an empty one."""
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            return parse(fh.read(), path)
    except FileNotFoundError:
        return []


def read(name: str, sess_dir: str | None = None) -> list[dict]:
    return read_file(path_of(name, sess_dir))


def render_tsv(rows: list[dict]) -> str:
    return HEADER + "\n" + "".join("\t".join(r.get(c, "") for c in COLUMNS) + "\n" for r in rows)


def write(path: str, rows: list[dict]) -> None:
    atomic_write(path, render_tsv(rows))


def is_open(row: dict) -> bool:
    return not row.get("closed")


def _next_id(name: str, rows: list[dict]) -> str:
    n = 0
    for r in rows:
        head, _, num = r["id"].rpartition(":")
        if head == name and num.isdigit():
            n = max(n, int(num))
    return f"{name}:{n + 1}"


def add(name: str, action: str, link: str = "", state: str = "now", recheck: str = "user",
        sess_dir: str | None = None, since: str | None = None) -> dict:
    """Append one open row to the session's file and return it."""
    action = check_value("--action", action)
    if not action:
        raise Fail("--action is empty: name the step the user takes")
    link = check_value("--link", link or "")
    if state not in STATES:
        raise Fail(f"--state must be one of {', '.join(STATES)}, not {state!r}")
    if state == "now" and not link:
        raise Fail("a `now` item needs --link: the direct link, else the pane ref or the command")
    recheck = check_value("--recheck", recheck or "") or "user"
    path = path_of(check_registered(name, sess_dir), sess_dir)
    with locked(path):
        rows = read_file(path)
        row = {"id": _next_id(name, rows), "action": action, "link": link or NO_LINK, "since": since or now_stamp(),
               "state": state, "recheck": recheck, "closed": "", "reason": ""}
        write(path, rows + [row])
    return row


def close(name: str, item: str, reason: str = "done", sess_dir: str | None = None) -> tuple[dict | None, bool]:
    """Close the row `item`: (the row, True) when this call closed it, (the row, False) when it was closed already,
    (None, False) when the file has no such id."""
    reason = check_value("--reason", reason or "") or "done"
    path = path_of(check_registered(name, sess_dir), sess_dir)
    with locked(path):
        rows = read_file(path)
        for r in rows:
            if r["id"] == item:
                if r["closed"]:
                    return r, False
                r["closed"], r["reason"] = now_stamp(), reason
                write(path, rows)
                return r, True
    return None, False


def ordered(rows: list[dict]) -> list[dict]:
    """`now` first, then `waits-third-party`, then `optional`; oldest first inside each state."""
    rank = {s: i for i, s in enumerate(STATES)}
    return sorted(rows, key=lambda r: (rank.get(r["state"], len(STATES)), r["since"], r["id"]))


def oldest_first(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: (r["since"], r.get("session", ""), r["id"]))


def _meta(path: str) -> dict:
    try:
        m = frontmatter.load_flat(Path(path), errors="replace") or {}
    except OSError:
        return {}
    return {k: frontmatter.unquote(v) for k, v in m.items()}


def live_sessions(sess_dir: str | None = None) -> list[tuple[str, dict]]:
    """(name, frontmatter) of every live registry row (`sessions/<name>.md` whose status is not `ended`), by name."""
    d = sess_dir or sessions_dir()
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    out = []
    for fn in names:
        if not fn.endswith(".md") or fn[0] in "._" or not os.path.isfile(os.path.join(d, fn)):
            continue
        meta = _meta(os.path.join(d, fn))
        if meta.get("status") != "ended":
            out.append((fn[:-3], meta))
    return out


def all_open(sess_dir: str | None = None) -> tuple[list[dict], list[str]]:
    """(the open rows of every live session, each with a `session` key, oldest first; one `<session>/asks.tsv ·
    <error class>` line per file that cannot be read). A live session without the file has no row."""
    d = sess_dir or sessions_dir()
    rows, problems = [], []
    for name, _ in live_sessions(d):
        try:
            got = read_file(os.path.join(d, name, FILE))
        except (OSError, UnicodeDecodeError, Fail) as e:
            problems.append(f"{name}/{FILE} · {type(e).__name__}")
            continue
        rows += [dict(r, session=name) for r in got if is_open(r)]
    return oldest_first(rows), problems


def sessions_for_id(session_id: str, sess_dir: str | None = None) -> list[str]:
    """The live registry rows whose `session_id` is the harness session id a hook is handed."""
    if not session_id:
        return []
    return [n for n, m in live_sessions(sess_dir) if m.get("session_id") == session_id]


def carry(pred_rows: list[dict], name: str, sess_dir: str | None = None) -> list[dict]:
    """Copy the open rows of a predecessor into `name`'s file, ids unchanged; a row whose id the file already holds is
    not copied twice. Returns the rows copied now."""
    path = path_of(name, sess_dir)
    with locked(path):
        rows = read_file(path)
        have = {r["id"] for r in rows}
        new = [dict(r) for r in pred_rows if is_open(r) and r["id"] not in have]
        if new:
            write(path, rows + new)
    return new


def age(since: str, now: datetime | None = None) -> str:
    try:
        t = datetime.strptime(since, STAMP_FMT).replace(tzinfo=timezone.utc)
    except ValueError:
        return "?"
    s = max(0, int(((now or datetime.now(timezone.utc)) - t).total_seconds()))
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h"
    return f"{s // 86400}d"


def cell(v: str) -> str:
    """A value as the table prints it: `|` escaped as `\\|`. The Stop hook compares a reply's cells with the link
    escaped the same way, so a link holding `|` is found in the table as printed."""
    return (v or "").replace("|", "\\|")


def render_table(rows: list[dict], with_session: bool = False, now: datetime | None = None) -> str:
    """The closing table of a reply: id (what `close` takes), action, link, since (with its age), state; `--all` adds
    `session` after the id."""
    if not rows:
        return NOTHING + "\n"
    head = ["id"] + (["session"] if with_session else []) + ["action", "link", "since", "state"]
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for r in rows:
        since = f"{r['since'][:16].replace('T', ' ')} UTC ({age(r['since'], now)})" if r["since"] else "?"
        state = r["state"] + (f", closed {r['closed'][:10]}: {r['reason']}" if r.get("closed") else "")
        cells = [r["id"]] + ([r.get("session", "")] if with_session else []) + [r["action"], r["link"], since, state]
        out.append("| " + " | ".join(cell(c) for c in cells) + " |")
    return "\n".join(out) + "\n"


def render(rows: list[dict], fmt: str, with_session: bool = False) -> str:
    if fmt == "table":
        return render_table(rows, with_session)
    cols = (("session",) if with_session else ()) + COLUMNS
    return "\t".join(cols) + "\n" + "".join("\t".join(r.get(c, "") for c in cols) + "\n" for r in rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="user_asks.py", description="the actions that wait for the user, one row per "
                                 "item in sessions/<name>/asks.tsv")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add", help="append one open item and print its id")
    p.add_argument("--session", required=True, help="the registry name of the session that owns the item")
    p.add_argument("--action", required=True, help="the step the user takes, one line")
    p.add_argument("--link", default="", help="the direct link; else the pane ref or the command (a `now` item needs one)")
    p.add_argument("--state", default="now", choices=STATES, help="now (default), waits-third-party or optional")
    p.add_argument("--recheck", default="user", help="the read that shows the item is done; `user` (default) when only "
                   "the user knows")
    p = sub.add_parser("close", help="close one item; the row stays in the file")
    p.add_argument("--session", required=True, help="the registry name of the session that owns the item")
    p.add_argument("id", help="the item id, `<session>:<n>`")
    p.add_argument("--reason", default="done", help="why it closed: `done` (default) or why a moot item no longer applies")
    p = sub.add_parser("list", help="the open items of one session (--session) or of every live session (--all)")
    who = p.add_mutually_exclusive_group(required=True)
    who.add_argument("--session", help="the registry name of one session")
    who.add_argument("--all", action="store_true", help="every live session, oldest first")
    p.add_argument("--closed", action="store_true", help="with --session: list the closed rows too")
    p.add_argument("--format", default="table", choices=("table", "tsv"), help="table (default) or tsv")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "add":
            row = add(a.session, a.action, a.link, a.state, a.recheck)
            print(f"added {row['id']}")
        elif a.cmd == "close":
            row, closed = close(a.session, a.id, a.reason)
            if row is None:
                sys.stderr.write(f"user_asks.py: no item {a.id} in sessions/{a.session}/{FILE}\n")
                return 1
            print(f"closed {row['id']} ({row['reason']})" if closed else
                  f"{row['id']} was closed already ({row['closed']}: {row['reason']}); left as it is")
        elif a.all:
            if a.closed:
                raise Fail("--closed reads one session's file: use it with --session")
            rows, problems = all_open()
            for pr in problems:
                sys.stderr.write(f"user_asks.py: cannot read {pr}\n")
            sys.stdout.write(render(rows, a.format, with_session=True))
            return 2 if problems else 0
        else:
            rows = read(a.session)
            rows = ordered([r for r in rows if a.closed or is_open(r)])
            sys.stdout.write(render(rows, a.format))
    except Fail as e:
        sys.stderr.write(f"user_asks.py: {e}\n")
        return 2
    except (OSError, UnicodeDecodeError) as e:
        sys.stderr.write(f"user_asks.py: {type(e).__name__}: {e}\n"[:300])
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
