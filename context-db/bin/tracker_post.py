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
  tick --repo <o/r> --pr <n> [--child <c>]   |   tick --repo <o/r> --child <c> --no-pr
        (--no-pr: a child closed as won't-do or cancelled, or done with no delivering PR: no PR is read; the child
        must be CLOSED, else exit 5; the Parent lookup and the box edit are the same.)
        reads `Closes #<c>` (any GitHub closing keyword; `#n`, `<o/r>#n` or an issues URL of the same repo; not in a
        fence or a quote) from a MERGED PR's body (not merged, several, none: exit 5; --child picks one) and
        `Parent: #<p>` (any case, as typed; a link or bold form is refused) anywhere in the child's body (none, or two that differ: exit 5), ticks the parent's
        `- [ ] #<c>` line (word boundary: #12 never matches #123; an escaped `\\[ \\]` box counts), refuses when
        no open line matches (exit 5), exits 7 when the parent changed since it was read or the read-back
        differs, and prints `LAST CHILD` (judged on the read-back body) when no open box is left. It never
        closes the parent.
  edit <key> --repo <o/r> [--add-label L …] [--add-assignee A …] [--title T] [--body-file F]
        writes, reads back, exits 7 on a difference.

Exit codes, every command:
  0 ok (post / done) · 1 rewrite the lines named (check hit: a bare claim, a public-text hit) ·
  2 a bad call or an unreadable file (also an edit with no change) · 3 not checked (the env store could not be
  loaded) · 4 not applicable: the tracker kind is not github · 5 guard refusal (closed ticket, another login's
  claim, title mismatch) · 6 a gh read or write failed · 7 edit read-back differs (the write may have applied:
  read the ticket before retrying).

guard, post, edit and tick serve `tracker.kind` github; on another kind they exit 4 with `not applicable: <kind>`.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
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


def _prose_lines(text: str) -> list[str]:
    """The lines outside code fences and `>` quotes: a `Closes #13` in either is an example, not a link."""
    out: list[str] = []
    fence = ""
    for line in text.splitlines():
        t = line.strip()
        m = re.match(r"^(`{3,}|~{3,})", t)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and t == m.group(1):
                fence = ""
            continue
        if m:
            fence = m.group(1)
            continue
        if t.startswith(">"):
            continue
        out.append(line)
    return out


def _pr_children(body: str, repo: str) -> list[str]:
    ref = rf"(?:https://github\.com/{re.escape(repo)}/issues/|{re.escape(repo)}#|#)(\d+)\b"
    pat = re.compile(rf"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b:?\s+{ref}", re.I)
    seen: list[str] = []
    for line in _prose_lines(body):
        for n in pat.findall(line):
            if n not in seen:
                seen.append(n)
    return seen


def _parents(body: str) -> list[str]:
    seen: list[str] = []
    for line in _prose_lines(body):
        for n in re.findall(r"\bParent:\s*#(\d+)\b", line, re.I):
            if n not in seen:
                seen.append(n)
    return seen


def cmd_tick(a) -> int:
    if a.no_pr:
        child = a.child.lstrip("#")
        if not child.isdigit():
            print("tracker_post: --no-pr needs --child <n>", file=sys.stderr)
            return 2
        d = _view(child, a.repo, "state,body")
        if d is None:
            return 6
        if str(d.get("state", "")).upper() != "CLOSED":
            print(f"REFUSED: #{child} is not closed; close it first (the box follows a closed child)", file=sys.stderr)
            return 5
        return _tick_parent(a, child, d)
    p = _gh(["pr", "view", a.pr, "-R", a.repo, "--json", "body,state,mergedAt"])
    if p.returncode != 0:
        print(f"tracker_post: cannot read PR {a.pr}: {p.stderr.strip()}", file=sys.stderr)
        return 6
    try:
        pr = json.loads(p.stdout)
    except ValueError:
        print("tracker_post: unreadable gh output", file=sys.stderr)
        return 6
    if not (pr.get("mergedAt") or str(pr.get("state", "")).upper() == "MERGED"):
        print(f"REFUSED: PR {a.pr} is not merged", file=sys.stderr)
        return 5
    kids = _pr_children(str(pr.get("body") or ""), a.repo)
    if a.child:
        kids = [k for k in kids if k == a.child.lstrip("#")]
    if not kids:
        print(f"REFUSED: PR {a.pr} has no `Closes #<n>` line" + (f" for #{a.child.lstrip('#')}" if a.child else ""),
              file=sys.stderr)
        return 5
    if len(kids) > 1:
        print(f"REFUSED: PR {a.pr} closes {', '.join('#' + k for k in kids)}; name one with --child", file=sys.stderr)
        return 5
    child = kids[0]
    d = _view(child, a.repo, "body")
    if d is None:
        return 6
    return _tick_parent(a, child, d)


def _tick_parent(a, child: str, d: dict) -> int:
    parents = _parents(str(d.get("body") or ""))
    if not parents:
        print(f"REFUSED: #{child} has no `Parent: #<n>` reference", file=sys.stderr)
        return 5
    if len(parents) > 1:
        print(f"REFUSED: #{child} names several parents: {', '.join('#' + x for x in parents)}", file=sys.stderr)
        return 5
    parent = parents[0]
    d = _view(parent, a.repo, "body")
    if d is None:
        return 6
    text = str(d.get("body") or "")
    cref = rf"\s+#{child}\b(?!\d)"
    box = re.compile(rf"^(\s*[-*]\s*)(\\?\[) (\\?\])({cref})", re.M)
    if not box.search(text):
        if re.search(rf"^\s*[-*]\s*\\?\[[xX]\\?\]{cref}", text, re.M):
            print(f"ALREADY TICKED #{child} on #{parent}")
            return 0
        print(f"REFUSED: #{parent} has no `- [ ] #{child}` line", file=sys.stderr)
        return 5
    new = box.sub(r"\1\2x\3\4", text)
    d2 = _view(parent, a.repo, "body")  # a lost race: the write below is the whole body
    if d2 is None:
        return 6
    if str(d2.get("body") or "") != text:
        print(f"tracker_post: #{parent} changed since it was read; nothing written, run tick again", file=sys.stderr)
        return 7
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "parent.md"
        f.write_text(new, encoding="utf-8")
        rc = cmd_edit(argparse.Namespace(key=parent, repo=a.repo, add_label=[], add_assignee=[], title=None,
                                         body_file=str(f)))
    if rc:
        return rc
    print(f"ticked #{child} on #{parent}")
    back = _view(parent, a.repo, "body")
    if back is None:
        return 6
    if not re.search(r"^\s*[-*]\s*\\?\[ \\?\]\s+#\d+\b", str(back.get("body") or ""), re.M):
        print(f"LAST CHILD: no open box is left on #{parent}; run ticket-close on it (it is not closed here)")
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
    t = sub.add_parser("tick", formatter_class=fmt, description="tick --repo <o/r> (--pr <n> | --child <n> --no-pr): ticks the parent's `- [ ] #<child>` line, the child from the PR body's `Closes #<n>`, the parent from the child's `Parent: #<n>` (any case, in prose; a link or bold form is refused). With --no-pr no PR is read and the child must be closed (else exit 5). Exit 5 when the PR is not merged, has no Closes reference, the child has no (or two differing) Parent reference or no open matching box; exit 7 on a read-back difference; prints LAST CHILD when no open box is left and never closes the parent.")
    t.add_argument("--repo", required=True)
    tg = t.add_mutually_exclusive_group(required=True)
    tg.add_argument("--pr", help="the merged PR whose `Closes #<n>` names the child")
    tg.add_argument("--no-pr", action="store_true", help="a child with no delivering PR (won't do, cancelled, done "
                    "without one): needs --child, which must be closed")
    t.add_argument("--child", default="", help="the child's number when the PR closes several; required with --no-pr")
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
    return {"guard": cmd_guard, "post": cmd_post, "edit": cmd_edit, "tick": cmd_tick}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
