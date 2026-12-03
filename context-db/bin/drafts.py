#!/usr/bin/env python3
"""drafts.py — the ledger of chat drafts: one file of records, `<store>/state/drafts.ndjson`.

A session only drafts; the user sends. The draft tool cannot list, update or delete a draft, so this file is the one place
a session can ask "is a draft open here?" and "was this person already asked about this?".

Usage:
  drafts.py add --channel <c> [--thread <ts>] --draft-id <id> --gist <text> [--to <who>] [--about <ref>] [--key <key>] [--session <name>]
      Records an open draft. When the conversation (same channel, same thread or none) already has an open draft, prints
      `exists <id>` of that first draft and writes nothing. A draft with no thread is a channel's top-level draft.
  drafts.py asked --to <who> --about <ref>
      Prints the open or sent draft for that person and item (`draft=<id> state=open|sent|sent-edited …`), else `none`.
  drafts.py open [--key <key>]
      One line per open draft (of that swarm key only with --key), else `NO-DRAFTS`.
  drafts.py close <draft-id> --outcome sent|sent-edited|gone [--key <key>]
      Records the outcome; `no change` when the draft is not open (or belongs to another key).

Exit codes: 0 ok (also `none`, `NO-DRAFTS`, `no change`, `exists`); 2 bad usage or an unreadable ledger file. Stdlib only.
"""
from __future__ import annotations
import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fsutil  # noqa: E402
import kit_profile as profile  # noqa: E402

OUTCOMES = ("sent", "sent-edited", "gone")
GIST = 120


class DraftsError(Exception):
    pass


def ledger_path():
    return profile.context_root() / "state" / "drafts.ndjson"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def one_line(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip().replace('"', "'")
    return t if len(t) <= GIST else t[: GIST - 1].rstrip() + "…"


def read_records() -> list[dict]:
    path = ledger_path()
    if not path.is_file():
        return []
    out = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise DraftsError(f"{path} is not readable: {e}") from e
    for n, raw in enumerate(text.split("\n"), 1):
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
        except ValueError as e:
            raise DraftsError(f"{path} line {n} is not a record: {e}") from e
        if not isinstance(rec, dict):
            raise DraftsError(f"{path} line {n} is not a record object")
        out.append(rec)
    return out


def drafts() -> list[dict]:
    """Every draft, in creation order, with `outcome` None while it is open."""
    by_id: dict[str, dict] = {}
    for r in read_records():
        if r.get("event") == "open" and r.get("draft_id"):
            by_id[r["draft_id"]] = {**r, "outcome": None}
        elif r.get("event") == "close" and r.get("draft_id") in by_id:
            by_id[r["draft_id"]]["outcome"] = r.get("outcome")
    return list(by_id.values())


def open_drafts(key: str | None = None) -> list[dict]:
    return [d for d in drafts() if d["outcome"] is None and (key is None or d.get("key") == key)]


def line(d: dict) -> str:
    state = d["outcome"] or "open"
    return (f'draft={d["draft_id"]} state={state} channel={d.get("channel", "")} thread={d.get("thread") or "-"} '
            f'to={d.get("to") or "-"} about={d.get("about") or "-"} key={d.get("key") or "-"} at={d.get("created", "-")} '
            f'"{one_line(d.get("gist", ""))}"')


def _append(rec: dict) -> None:
    path = ledger_path()
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def add(channel: str, thread: str | None, draft_id: str, gist: str, to: str = "", about: str = "",
        key: str = "", session: str = "") -> tuple[bool, str]:
    """(written, id): the id of the draft already open in that conversation, else the new one."""
    path = ledger_path()
    with fsutil.locked(str(path)):
        for d in open_drafts():
            if d.get("channel") == channel and (d.get("thread") or "") == (thread or ""):
                return False, d["draft_id"]
        _append({"event": "open", "draft_id": draft_id, "channel": channel, "thread": thread or "", "gist": one_line(gist),
                 "to": to or "", "about": about or "", "key": key or "", "session": session or "", "created": now_iso(),
                 "outcome": None})
    return True, draft_id


def close(draft_id: str, outcome: str, key: str | None = None) -> bool:
    path = ledger_path()
    with fsutil.locked(str(path)):
        if draft_id not in {d["draft_id"] for d in open_drafts(key)}:
            return False
        _append({"event": "close", "draft_id": draft_id, "outcome": outcome, "at": now_iso()})
    return True


def cmd_add(a) -> int:
    written, did = add(a.channel, a.thread, a.draft_id, a.gist, a.to, a.about, a.key, a.session)
    print(f"draft {did} recorded" if written else f"exists {did}")
    return 0


def cmd_asked(a) -> int:
    for d in drafts():
        if d["outcome"] in (None, "sent", "sent-edited") and d.get("to") == a.to and d.get("about") == a.about:
            print(line(d))
            return 0
    print("none")
    return 0


def cmd_open(a) -> int:
    ds = open_drafts(a.key)
    print("\n".join(line(d) for d in ds) if ds else "NO-DRAFTS")
    return 0


def cmd_close(a) -> int:
    if close(a.draft_id, a.outcome, a.key):
        print(f"draft {a.draft_id} closed: {a.outcome}")
    else:
        print(f"no change: draft {a.draft_id} is not open")
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="drafts.py", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("add")
    s.add_argument("--channel", required=True)
    s.add_argument("--thread", default="")
    s.add_argument("--draft-id", required=True)
    s.add_argument("--gist", required=True)
    s.add_argument("--to", default="")
    s.add_argument("--about", default="")
    s.add_argument("--key", default="")
    s.add_argument("--session", default="")
    s.set_defaults(fn=cmd_add)
    s = sub.add_parser("asked")
    s.add_argument("--to", required=True)
    s.add_argument("--about", required=True)
    s.set_defaults(fn=cmd_asked)
    s = sub.add_parser("open")
    s.add_argument("--key")
    s.set_defaults(fn=cmd_open)
    s = sub.add_parser("close")
    s.add_argument("draft_id")
    s.add_argument("--outcome", required=True, choices=OUTCOMES)
    s.add_argument("--key")
    s.set_defaults(fn=cmd_close)
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except (DraftsError, OSError) as e:
        print(f"drafts: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
