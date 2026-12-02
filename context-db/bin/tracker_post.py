#!/usr/bin/env python3
"""tracker_post.py — the one checked path for a tracker write (#795): check the text, read the ticket first,
skip a repeat, read an edit back.

  check <file> [--repo <o/r>] --surface ticket|comment
        runs evidence_check.py, `kit_profile.py public-text-check` and length_check.py; without --repo (a tracker
        with no owner/repo) the public-text part is skipped and a line says so. The length line is printed, never
        changes the exit.
  guard <key> --repo <o/r> --for comment|close|claim [--title-has <text>]
        reads state, assignees and title; refuses a closed ticket for a comment or a claim, a ticket
        assigned to another login for a claim, a title without the text (exit 5). A close of a closed ticket
        prints `ALREADY CLOSED` and exits 0.
  post <key> --repo <o/r> --body-file <file> [--title-has <text>] [--for comment|close]
        guard + check, then `SKIP duplicate <url>` when the login's last comment has the same body, else posts
        and prints the URL. `--for close` lets a closed ticket through, to post the outcome comment on a ticket a
        merged PR already closed; the duplicate skip still stops a second identical comment.
  edit <key> --repo <o/r> [--add-label L …] [--add-assignee A …] [--title T] [--body-file F]
        writes, reads back, exits 7 on a difference.

Exit codes, every command:
  0 ok (post / done) · 1 rewrite the lines named (check hit: a bare claim, a public-text hit) ·
  2 a bad call or an unreadable file (also an edit with no change) · 3 not checked (the env store could not be
  loaded) · 4 not applicable: the tracker kind is not github · 5 guard refusal (closed ticket, another login's
  claim, title mismatch) · 6 a gh read or write failed · 7 edit read-back differs (the write may have applied:
  read the ticket before retrying).

guard, post and edit serve `tracker.kind` github; on another kind they exit 4 with `not applicable: <kind>`.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

BIN = Path(__file__).resolve().parent
PY = sys.executable
# argv prefixes of the three checkers; a test points these at stubs
EVIDENCE = [PY, str(BIN / "evidence_check.py")]
PUBLIC_TEXT = [PY, str(BIN / "kit_profile.py"), "public-text-check"]
LENGTH = [PY, str(BIN / "length_check.py")]


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True)


def _relay(p: subprocess.CompletedProcess) -> None:
    if p.stdout:
        sys.stdout.write(p.stdout)
    if p.stderr:
        sys.stderr.write(p.stderr)


def cmd_check(a) -> int:
    if not Path(a.file).is_file():
        print(f"tracker_post: cannot read {a.file}", file=sys.stderr)
        return 2
    codes: list[int] = []
    ev = _run(EVIDENCE + [a.file])
    _relay(ev)
    codes.append({0: 0, 3: 1}.get(ev.returncode, 2))
    if a.repo:
        pt = _run(PUBLIC_TEXT + [a.file, "--repo", a.repo])
        _relay(pt)
        codes.append({0: 0, 1: 1, 3: 3}.get(pt.returncode, 2))
    else:
        print("tracker_post: no --repo, public-text check skipped")
    ln = _run(LENGTH + [a.file, "--surface", a.surface] + (["--repo", a.repo] if a.repo else []))
    _relay(ln)  # the length line is shown, its exit never counts
    for worst in (2, 3, 1):
        if worst in codes:
            return worst
    return 0


def _kind() -> str:
    sys.path.insert(0, str(BIN))
    import kit_profile
    return str(kit_profile.get("tracker.kind", "github") or "github")


def _gh(args: list[str]) -> subprocess.CompletedProcess:
    try:
        return _run(["gh"] + args)
    except OSError as e:
        return subprocess.CompletedProcess(args, 127, "", str(e))


def _login() -> str | None:
    p = _gh(["api", "user", "--jq", ".login"])
    return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else None


def _view(key: str, repo: str, fields: str) -> dict | None:
    p = _gh(["issue", "view", key, "-R", repo, "--json", fields])
    if p.returncode != 0:
        print(f"tracker_post: cannot read #{key} in {repo}: {p.stderr.strip()}", file=sys.stderr)
        return None
    try:
        return json.loads(p.stdout)
    except ValueError:
        print("tracker_post: unreadable gh output", file=sys.stderr)
        return None


def _guard(key: str, repo: str, purpose: str, title_has: str = "") -> int:
    """purpose: comment | close | claim | close-comment (post the outcome comment; a closed ticket passes)."""
    d = _view(key, repo, "state,assignees,title")
    if d is None:
        return 6
    closed = str(d.get("state", "")).upper() == "CLOSED"
    if purpose == "close" and closed:
        print("ALREADY CLOSED")
        return 0
    if closed and purpose != "close-comment":
        print(f"REFUSED: #{key} is closed", file=sys.stderr)
        return 5
    if purpose == "claim":
        mine = _login()
        others = [x.get("login") for x in d.get("assignees") or []]
        if others and (mine is None or mine not in others):
            print(f"REFUSED: #{key} is assigned to {', '.join(map(str, others))}", file=sys.stderr)
            return 5
    if title_has and title_has not in str(d.get("title", "")):
        print(f"REFUSED: the title of #{key} lacks {title_has!r}", file=sys.stderr)
        return 5
    return 0


def cmd_guard(a) -> int:
    return _guard(a.key, a.repo, a.purpose, a.title_has)


def cmd_post(a) -> int:
    if not Path(a.body_file).is_file():
        print(f"tracker_post: cannot read {a.body_file}", file=sys.stderr)
        return 2
    rc = _guard(a.key, a.repo, "close-comment" if a.purpose == "close" else "comment", a.title_has)
    if rc:
        return rc
    rc = cmd_check(argparse.Namespace(file=a.body_file, repo=a.repo, surface="comment"))
    if rc:
        return rc
    body = Path(a.body_file).read_text(encoding="utf-8").strip()
    d = _view(a.key, a.repo, "comments")
    me = _login()
    if d is None or me is None:
        print("tracker_post: could not read the ticket's comments or the login", file=sys.stderr)
        return 6
    mine = [c for c in d.get("comments") or [] if (c.get("author") or {}).get("login") == me]
    if mine and str(mine[-1].get("body", "")).strip() == body:
        print(f"SKIP duplicate {mine[-1].get('url', '')}")
        return 0
    p = _gh(["issue", "comment", a.key, "-R", a.repo, "--body-file", a.body_file])
    if p.returncode != 0:
        print(f"tracker_post: post failed: {p.stderr.strip()}", file=sys.stderr)
        return 6
    print(p.stdout.strip())
    return 0


def cmd_edit(a) -> int:
    if not (a.add_label or a.add_assignee or a.title is not None or a.body_file):
        print("tracker_post: edit needs at least one change", file=sys.stderr)
        return 2
    args = ["issue", "edit", a.key, "-R", a.repo]
    want_body = None
    for lb in a.add_label:
        args += ["--add-label", lb]
    for who in a.add_assignee:
        args += ["--add-assignee", who]
    if a.title is not None:
        args += ["--title", a.title]
    if a.body_file:
        if not Path(a.body_file).is_file():
            print(f"tracker_post: cannot read {a.body_file}", file=sys.stderr)
            return 2
        want_body = Path(a.body_file).read_text(encoding="utf-8").strip()
        args += ["--body-file", a.body_file]
    p = _gh(args)
    if p.returncode != 0:
        print(f"tracker_post: edit failed: {p.stderr.strip()}", file=sys.stderr)
        return 6
    d = _view(a.key, a.repo, "labels,assignees,title,body")
    if d is None:
        return 6
    miss: list[str] = []
    have_labels = {x.get("name") for x in d.get("labels") or []}
    miss += [f"label {x}" for x in a.add_label if x not in have_labels]
    have_who = {x.get("login") for x in d.get("assignees") or []}
    for who in a.add_assignee:
        want = _login() if who == "@me" else who
        if want not in have_who:
            miss.append(f"assignee {who}")
    if a.title is not None and d.get("title") != a.title:
        miss.append("title")
    if want_body is not None and str(d.get("body", "")).strip() != want_body:
        miss.append("body")
    if miss:
        print(f"tracker_post: edit not applied: {', '.join(miss)}", file=sys.stderr)
        return 7
    print(f"edited #{a.key}: read back ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    fmt = argparse.RawDescriptionHelpFormatter
    c = sub.add_parser("check", formatter_class=fmt, description="check <file>: exit 0 post · 1 rewrite the named lines (a bare claim, a public-text hit) · 2 a bad call or an unreadable file · 3 not checked (the env store could not be loaded). The length line is printed, never changes the exit. Without --repo the public-text part is skipped.")
    c.add_argument("file")
    c.add_argument("--repo", default="", help="owner/repo; omit on a tracker without one (the public-text part is skipped)")
    c.add_argument("--surface", required=True, choices=("ticket", "comment"))
    g = sub.add_parser("guard", formatter_class=fmt, description="guard <key>: exit 5 for a closed ticket (comment, claim), a ticket assigned to another login (claim), a title without --title-has; a close of a closed ticket prints ALREADY CLOSED, exit 0; exit 4 on a tracker kind other than github.")
    g.add_argument("key")
    g.add_argument("--repo", required=True)
    g.add_argument("--for", dest="purpose", required=True, choices=("comment", "close", "claim"))
    g.add_argument("--title-has", default="")
    p = sub.add_parser("post", formatter_class=fmt, description="post <key>: guard (open; title has --title-has when given) then check, (--for close: a closed ticket passes) then SKIP duplicate <url> when the login's last comment has the same body, else posts and prints the URL. Exit 4 on a tracker kind other than github.")
    p.add_argument("key")
    p.add_argument("--repo", required=True)
    p.add_argument("--body-file", required=True)
    p.add_argument("--title-has", default="")
    p.add_argument("--for", dest="purpose", choices=("comment", "close"), default="comment")
    e = sub.add_parser("edit", formatter_class=fmt, description="edit <key>: writes, reads back, exit 7 on a difference (the write may have applied: read the ticket before retrying), exit 6 when gh fails; exit 2 with no change asked; exit 4 on a tracker kind other than github.")
    e.add_argument("key")
    e.add_argument("--repo", required=True)
    e.add_argument("--add-label", action="append", default=[])
    e.add_argument("--add-assignee", action="append", default=[])
    e.add_argument("--title")
    e.add_argument("--body-file")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2
    if a.cmd == "check":
        return cmd_check(a)
    kind = _kind()
    if kind != "github":
        print(f"not applicable: {kind}")
        return 4
    return {"guard": cmd_guard, "post": cmd_post, "edit": cmd_edit}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
