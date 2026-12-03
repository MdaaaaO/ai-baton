#!/usr/bin/env python3
"""digest.py — the swarm digest of docs/swarm.md § The swarm tick, step 9, rendered from the ledger.

Six sections, in this order, then the operator's four lines (docs/operator-brief.md): shipped, blocked (with who must act),
decisions open, spend against caps, stalls, next. A section prints only the lines that are new or changed against the facts of
the last posted digest, and is left out when it has none; Blocked and Decisions open print in full while they hold a line. The
text is a pure function of the ledger, the clock and the last posted digest: the same three and `--now` print the same digest.
`render` and `due` change nothing in the ledger; `render` leaves a pending record of the facts it printed, which `posted`, the
main session's one write after the digest is on the tracker, promotes. The facts leave out what moves with the clock (stall
minutes, spend figures), so spend moving alone is no change.

Usage:
  digest.py render <key> [--now <iso>] [--json|--chat]
                                                  the digest: only what is new or changed since the last posted one, with
                                                  Blocked and Decisions open in full (--json: all sections; --chat: the short form,
                                                  8 lines at most, every key and PR a link, no marker)
  digest.py due <key> [--now <iso>] [--wave-end]  `due` or `not due: next <iso>`; exit 0 either way. Due when no digest was
                                                  posted yet, when `swarm.digest_hours` (default 4) have passed
                                                  and the facts changed (else `not due: unchanged`), or at a wave end
  digest.py posted <key> [--now <iso>]            reads the posted text on stdin and records time, text and the
                                                  digest's facts in state/swarm/<key>/digest.json, which the mission-control swarm panel reads

The first line carries the marker `<!-- swarm-digest -->`, so `swarm-inbox` drops the swarm's own digest comment.
Exit codes: 0 ok; 1 no ledger; 2 bad usage. Stdlib only.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "context-db", "bin"))
import fsutil  # noqa: E402
import swarm  # noqa: E402
import swarm_budget  # noqa: E402

MARK = "<!-- swarm-digest -->"
SECTIONS = ("Shipped", "Blocked", "Decisions open", "Spend", "Stalls", "Next")
DONE = swarm.SHIPPED
DEFAULT_HOURS = swarm.DIGEST_HOURS


def ref(t: str) -> str:
    return swarm.ticket_ref(t)


def hours() -> float:
    return swarm.digest_hours()


def digest_path(key: str):
    return swarm.digest_path(key)


def last_posted(key: str) -> dict | None:
    return swarm.last_digest(key)


def build(led: dict, now: datetime, chat: bool = False, clock: bool = True) -> dict:
    """The sections as lines. `chat` links every key and PR; otherwise the tracker's rule (`swarm.key_link`). `clock=False`
    leaves out what moves with the clock (stall minutes) and is the form `facts` stores. Same loops, same order either way,
    so line i of one is line i of the other."""
    rep = swarm.tick_report(led, now, digest=False)
    budget = swarm_budget.assess(led, now)
    rows = led["tickets"]
    plain = not clock  # the stored form carries no link either
    ref = swarm.ticket_ref if plain else (lambda t: swarm.key_link(led, t, chat))
    pr = (lambda r: f"PR #{r['pr']}") if plain else (lambda r: swarm.pr_link(led, r, chat))
    shipped = [f"{ref(t)} {r['title'] or ''}".strip() + (f" ({pr(r)}, {r['status']})" if r.get("pr") else f" ({r['status']})")
               for t, r in rows.items() if r["status"] in DONE]
    blocked = []
    for t, r in rows.items():
        if swarm.dropped(r):  # the plan no longer holds it: nobody must act on it
            continue
        if r["status"] == "blocked" and r.get("blocked"):
            blocked.append(f"{ref(t)}: {r['blocked'].get('reason')}; {r['blocked'].get('who')} must act")
        elif r["status"] == "parked":
            blocked.append(f"{ref(t)}: parked, {r.get('parked_reason') or 'no reason recorded'}; the orchestrator must re-plan it")
    known = lambda x: ref(x) if x in rows or x == led["key"] else x  # noqa: E731 — a lane or resource is no key
    scoped = lambda text: re.sub(r"\b(STOP|HOLD) on ([^;:(]+)", lambda m: f"{m[1]} on " + ", ".join(  # noqa: E731
        known(x.strip()) for x in m[2].split(",")) + (" " if m[2].endswith(" ") else ""), text)
    blocked_why = []
    for why in rep["no_assign"]:
        owner = "plan" in why or "STOP" in why or "budget" in why
        why = scoped(why)
        blocked_why.append(why)
        if not clock:
            why = re.sub(r" \(\d[\d.]* of [\d.]+\)", "", why)  # the epic's spend moves; the cap breach is the fact
        blocked.append(f"no new assignment: {why}; the owner must act" if owner else f"no new assignment: {why}")
    for f in rep["failed"]:
        blocked.append(f"{ref(f['ticket'])}: failed on the merged commit; a new assignment must fix it")
    for h in rep["holds"]:
        blocked.append(f"HOLD {known(h['scope'])}: {h.get('reason') or 'no reason recorded'}; {h.get('releaser') or 'the releaser'} must lift it")
    decisions = [f"{d['id']}: {d['question']}" + (f" ({ref(d['ticket'])})" if d.get("ticket") else "") for d in rep["decisions_open"]]
    spend = swarm_budget.digest_lines(led, budget, ref, clock)
    when = (lambda s: f"{s['minutes']} min, ") if clock else (lambda s: "")
    stalls = [f"{ref(s['ticket'])} {s['worker']}: {when(s)}stall {s['stalls']}; next {s['next']}" for s in rep["stalled"]]
    stalls += [f"{ref(r['ticket'])} {r['worker']}: re-brief open since {r['since']}" for r in rep["rebriefs_open"]]
    nxt = [f"assign {', '.join(ref(t) for t in rep['assignable'])}"] if rep["assignable"] else []
    nxt += [f"integrate {ref(i['ticket'])} ({i['status']})" for i in rep["integrate"]]
    nxt += [f"{ref(w['ticket'])} waits on {', '.join(ref(d) for d in w['on'])}" for w in rep["waiting"]]
    nxt += [f"watch {w['id']}: {w['what']}" for w in rep["watches_due"]]
    return {"Shipped": shipped, "Blocked": blocked, "Decisions open": decisions, "Spend": spend, "Stalls": stalls, "Next": nxt,
            "_clear": blocked_why, "_rep": rep, "_budget": budget}


def moving(line: str) -> bool:
    """A Spend line that moves with the clock and the money: the budget line and the per-worker lines. A breach line is not
    one: `build(clock=False)` names it by who and which cap."""
    return line.startswith("Budget:") or line.startswith("- ")


def facts(led: dict, now: datetime) -> dict:
    """The digest's facts as data: the lines of each section, without stall minutes and without the spend figures."""
    sec = build(led, now, clock=False)
    return {n: [x for x in sec[n] if not (n == "Spend" and moving(x))] for n in SECTIONS}


def sections(led: dict, now: datetime, chat: bool = False) -> dict:
    return build(led, now, chat)


def operator_lines(led: dict, sec: dict) -> list[str]:
    """Four lines of at most 20 words, from the same ledger reading as the sections."""
    rep, budget = sec["_rep"], sec["_budget"]
    shipped, decisions = len(sec["Shipped"]), len(sec["Decisions open"])
    plural = lambda n, w: f"{n} {w}{'' if n == 1 else 's'}"  # noqa: E731
    can = f"Open the {plural(shipped, 'shipped PR')}." if shipped else "Nothing."
    if not rep["plan_approved"]:
        diff = "Approve the plan. Nothing is assigned before your go."
    elif rep["no_assign"]:
        diff = f"Clear this first: {(sec.get('_clear') or rep['no_assign'])[0]}. Nothing new is assigned before then."
    elif decisions:
        diff = f"Answer the {plural(decisions, 'open decision')}. The ticket behind each one waits."
    else:
        diff = "Nothing."
    check = f"`swarm.py show {led['key']}` → one row per ticket, wave {rep['wave'] or '-'}."
    unread = len([u for u in budget.get("unread") or [] if u.get("who") != "orchestrator"])
    gap = f"Spend of {plural(unread, 'worker')} with no reading." if unread else "Work on any ticket that is not on the ledger."
    return [f"- Can now: {can}", f"- Do differently: {diff}", f"- Check with: {check}", f"- Not covered: {gap}"]


def stored_facts(key: str) -> dict | None:
    last = last_posted(key)
    return last["facts"] if last and isinstance(last.get("facts"), dict) else None


def changed(led: dict, now: datetime, stored: dict | None) -> dict:
    """Per section, the lines to print: with no stored facts all of them; else the lines new or changed against the stored
    facts, and Blocked and Decisions open in full. The Spend budget line moves with the money and always prints; the
    per-worker lines print with it when a Spend fact changed, and on the first digest."""
    disp, fct = build(led, now), build(led, now, clock=False)
    out = {}
    for name in SECTIONS:
        lines = disp[name]
        if stored is None or name in ("Blocked", "Decisions open"):
            out[name] = lines
        elif name == "Spend":
            stable = [(d, f) for d, f in zip(lines, fct[name]) if not moving(f)]
            new = [d for d, f in stable if f not in stored.get(name, [])]
            out[name] = lines[:1] + [d for d, f in zip(lines[1:], fct[name][1:]) if (moving(f) and new) or d in new]
        else:
            out[name] = [d for d, f in zip(lines, fct[name]) if f not in stored.get(name, [])]
    return {**out, "_all": disp}


def pending_path(key: str):
    return digest_path(key).with_name("digest-pending.json")


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_pending(led: dict, now: datetime, text: str) -> None:
    """What `render` printed: the text's hash and the facts of the ledger it was drawn from, for `posted` to promote."""
    path = pending_path(led["key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with fsutil.locked(str(path)):
        fsutil.atomic_write(str(path), json.dumps({"hash": text_hash(text), "facts": facts(led, now)}, ensure_ascii=False) + "\n")


def mark(sec: dict) -> str:
    return "🔴" if sec["Blocked"] or sec["Decisions open"] else "🟢"


def headline(led: dict, now: datetime, sec: dict, chat: bool) -> str:
    day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    key = swarm.key_link(led, led["key"], chat) if chat or not swarm._github_tracker() else led["key"]
    return (f"{mark(sec)} {day} — Swarm digest {key}: {len(sec['Shipped'])} shipped, {len(sec['Blocked'])} blocked, "
            f"{len(sec['Decisions open'])} decisions open")


def render(led: dict, now: datetime) -> str:
    sec = changed(led, now, stored_facts(led["key"]))
    full = sec["_all"]
    out = [f"{headline(led, now, full, False)} {MARK}", ""]
    for name in SECTIONS:
        if sec[name]:
            out.append(f"**{name}**")
            out += [x if x.startswith("- ") else f"- {x}" for x in sec[name]]
            out.append("")
    out.append("**For the operator**")
    out += operator_lines(led, full)
    return "\n".join(out) + "\n"


def render_chat(led: dict, now: datetime) -> str:
    """The short form: headline, Blocked and Decisions open lines, the `Do differently:` line and a link to the epic. No
    marker, 8 lines at most; past that the last line is `+<n> more` with the link."""
    sec = build(led, now, chat=True)
    epic = swarm.key_link(led, led["key"], True)
    do = [x for x in operator_lines(led, sec) if x.startswith("- Do differently:")][0][2:]
    asks = [f"- {x}" for x in sec["Blocked"] + sec["Decisions open"]]
    lines = [headline(led, now, sec, True), *asks, do, f"Epic: {epic}"]
    if len(lines) > 8:  # the section lines give way; the headline, `Do differently:` and the link stay
        lines = [lines[0], *asks[:5], do, f"+{len(asks) - 5} more: {epic}"]
    return "\n".join(lines) + "\n"


def cmd_render(a) -> int:
    led = swarm.load(a.key)
    now = swarm.parse_time(a.now) if a.now else datetime.now(timezone.utc)
    if a.json:
        sec = sections(led, now)
        print(json.dumps({"key": led["key"], **{k: v for k, v in sec.items() if not k.startswith("_")},
                          "operator": operator_lines(led, sec)}, indent=2, ensure_ascii=False))
    elif a.chat:
        sys.stdout.write(render_chat(led, now))
    else:
        text = render(led, now)
        try:
            write_pending(led, now, text)
        except Exception as e:  # the facts are a saving, never the digest: without them the next digest is due in full
            print(f"digest: facts not recorded ({type(e).__name__}); the next digest prints in full", file=sys.stderr)
        sys.stdout.write(text)
    return 0


def cmd_due(a) -> int:
    led = swarm.load(a.key)
    now = swarm.parse_time(a.now) if a.now else datetime.now(timezone.utc)
    st = swarm.digest_state(led, now, a.wave_end)
    print("due" if st["due"] else "not due: unchanged" if st["why"] == "unchanged" else f"not due: next {st['next']}")
    return 0


def posted_facts(led: dict, now: datetime, text: str) -> dict:
    """The facts `render` printed for this very text, so a row that landed after the render is still to be reported; the
    ledger's own facts only when no render of this text is on record (a digest written by hand)."""
    try:
        pend = json.loads(pending_path(led["key"]).read_text(encoding="utf-8"))
        if pend.get("hash") == text_hash(text) and isinstance(pend.get("facts"), dict):
            return pend["facts"]
    except (OSError, ValueError):
        pass
    return facts(led, now)


def cmd_posted(a) -> int:
    led = swarm.load(a.key)
    now = swarm.parse_time(a.now) if a.now else datetime.now(timezone.utc)
    text = sys.stdin.read()
    if not text.strip():
        print("digest: the posted text is empty", file=sys.stderr)
        return 2
    path = digest_path(a.key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with fsutil.locked(str(path)):
        fsutil.atomic_write(str(path), json.dumps({"at": now.astimezone(timezone.utc).strftime(swarm.LEDGER_TIME), "text": text,
                                                   "facts": posted_facts(led, now, text)}, ensure_ascii=False, indent=2) + "\n")
    print(f"digest recorded at {now.astimezone(timezone.utc).strftime(swarm.LEDGER_TIME)}")
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="digest.py", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("render")
    s.add_argument("key")
    s.add_argument("--now")
    s.add_argument("--json", action="store_true")
    s.add_argument("--chat", action="store_true")
    s.set_defaults(fn=cmd_render)
    s = sub.add_parser("due")
    s.add_argument("key")
    s.add_argument("--now")
    s.add_argument("--wave-end", action="store_true")
    s.set_defaults(fn=cmd_due)
    s = sub.add_parser("posted")
    s.add_argument("key")
    s.add_argument("--now")
    s.set_defaults(fn=cmd_posted)
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except swarm.Absent as e:
        print(f"digest: {e}", file=sys.stderr)
        return 1
    except swarm.SwarmError as e:
        print(f"digest: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
