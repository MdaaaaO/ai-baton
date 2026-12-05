#!/usr/bin/env python3
"""session_claims.py — who holds a PR, read from the registry's `sessions/<name>/prs.tsv` files.

  session_claims.py who <owner/repo#n>   print the live claimant(s) of one PR, one session name per line, nothing when none
  session_claims.py list                 print every live claim as JSON: {"owner/repo#n": ["<session>", ...]}

A `prs.tsv` data row is `repo<TAB>pr<TAB>head7<TAB>state<TAB>ticket[<TAB>role]`; `role` is `author`, `review` or
`watch` and is optional: a five-column row (what `swarm.py render` writes) reads as `author`. A bare repo name (no
`/`) is read as `<github.org>/<repo>`. Only `author` and `review` rows claim a PR; a `watch` row does not.

A claim is live only when its session's doc `sessions/<name>.md` has status `active`, is not in state `retired`,
and its heartbeat is 0 to `gen_sessions.STALE_HOURS` (12) hours old (a heartbeat in the future is not live). A session
that ended, a missing or unreadable doc (one stderr note names it), a heartbeat that cannot be read, an unknown role, a
bare repo with no `github.org`, a row of fewer than two columns and a symlinked session directory all read as no claim:
this reader only ever LEAVES A CLAIM OUT, so a caller that acts on "nobody holds it" acts as it did before claims
existed. A claim expires 12 hours after its session's last heartbeat; a moved PR head does not void it (rows carry no
head), so a session releases a claim with `session-register … CLAIM=<repo#n>:none`.
The caller's own claim never counts: a session whose `session_id` equals $CLAUDE_CODE_SESSION_ID (or
`--self-session-id`) is skipped, so the lane that claimed a PR is not held back by its own claim.

Exit 0 = read (the output may be empty; a session it could not read adds a note on stderr); 2 = bad usage or a key that
is not `owner/repo#n`; any other non-zero exit (a crash) means the claims are UNKNOWN: a caller treats it as "cannot
tell" (pr-review step 0 falls back to the `SESSION_INDEX.md` grep), never as "free".
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kit_profile as profile  # noqa: E402

ROLES = ("author", "review", "watch")
CLAIMING = ("review", "author")   # the order a claimant list is printed in; `watch` claims nothing
KEY_RE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)/([A-Za-z0-9._-]+)#([0-9]+)")


def norm_repo(repo: str, org: str) -> str:
    """`owner/repo` lower-cased; a bare name takes `org`; "" when it cannot be made."""
    repo = repo.strip()
    if "/" not in repo:
        if not repo or not org:
            return ""
        repo = f"{org}/{repo}"
    return repo.lower()


def parse_row(line: str, org: str):
    """`(key, role)` of one data row, or None for a header, a short row, an unknown role or an unreadable repo."""
    c = line.rstrip("\r\n").split("\t")
    if len(c) < 2 or c[0] == "repo" or not c[1].strip().isdigit():
        return None
    role = c[5].strip() if len(c) >= 6 and c[5].strip() else "author"
    repo = norm_repo(c[0], org)
    if role not in ROLES or not repo:
        return None
    return f"{repo}#{int(c[1])}", role


def live_session(name: str, sess_dir: str, self_id: str):
    """True when `name` holds claims now: active, not retired, a heartbeat within STALE_HOURS, not the caller."""
    import gen_sessions  # lazy: it imports session.py, which resolves the content root on import
    import session
    try:
        meta, _ = session.read_doc(os.path.join(sess_dir, f"{name}.md"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        print(f"session_claims: note: cannot read sessions/{name}.md ({type(e).__name__}); its claims count as none",
              file=sys.stderr)
        return False
    if not meta or meta.get("status") != "active" or meta.get("state") == "retired":
        return False
    if self_id and meta.get("session_id") == self_id:
        return False
    age = gen_sessions.age_hours(str(meta.get("heartbeat", "")))
    return age is not None and 0 <= age <= gen_sessions.STALE_HOURS


def read_claims(sess_dir: str, org: str, self_id: str = "") -> dict:
    """{key: [session, ...]} of every live claim under `sess_dir`, claimants ordered review first, then by name."""
    found: dict = {}
    try:
        names = sorted(os.listdir(sess_dir))
    except OSError:
        return {}
    for name in names:
        tsv = os.path.join(sess_dir, name, "prs.tsv")
        if (name.startswith(("_", ".")) or name == "archive" or os.path.islink(os.path.join(sess_dir, name))
                or not os.path.isfile(tsv)):
            continue
        try:
            with open(tsv, encoding="utf-8", errors="replace") as fh:
                rows = [parse_row(ln, org) for ln in fh]
        except OSError:
            continue
        rows = [r for r in rows if r and r[1] in CLAIMING]
        if rows and live_session(name, sess_dir, self_id):
            for key, role in rows:
                found.setdefault(key, {}).setdefault(name, role)
    return {k: sorted(v, key=lambda n: (CLAIMING.index(v[n]), n)) for k, v in found.items()}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--self-session-id", default=os.environ.get("CLAUDE_CODE_SESSION_ID", "").strip(),
                   help="the caller's harness session id: its own claims are left out (default $CLAUDE_CODE_SESSION_ID)")
    sub = p.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("who", help="the live claimant(s) of owner/repo#n")
    w.add_argument("key")
    sub.add_parser("list", help="every live claim as JSON")
    a = p.parse_args(argv)
    sess_dir = os.path.join(str(profile.context_root()), "sessions")
    org = str(profile.get("github.org") or "").strip()
    if a.cmd == "who":
        m = KEY_RE.fullmatch(a.key)
        if not m:
            print(f"session_claims: not an owner/repo#n key: {a.key!r}", file=sys.stderr)
            return 2
        key = f"{m.group(1)}/{m.group(2)}#{int(m.group(3))}".lower()
        for name in read_claims(sess_dir, org, a.self_session_id).get(key, []):
            print(name)
        return 0
    print(json.dumps(read_claims(sess_dir, org, a.self_session_id), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
