#!/usr/bin/env python3
"""carousel_check.py — stops a turn once when it ends on a prose ask or offer instead of an `AskUserQuestion` carousel.

The rule (`WORKSPACE.md` § Rules → Communication, spec `docs/carousel.md`): every open decision goes in one
carousel, never in prose. The two forms that slip through are an optional offer at the end of a reply ("tell me
if you want X") and a "waits for you" list. This module decides, from a session transcript, whether the LAST
turn broke that, and is the `Stop` hook:

    carousel_check.py hook            # Stop-hook JSON on stdin; prints `{"decision": "block", "reason": <one line>}`
                                      # or nothing; exit 0, or 1 with one stderr line when it cannot judge the turn
    carousel_check.py check <file>    # the text of a final reply in <file>: prints its ask kind (question, offer,
                                      # waits-list) or nothing; exit 0

A flagged turn is blocked ONCE: Claude Code keeps the session going and hands the model the `reason`, one line
that names the breach, so the model moves the ask into a carousel in the same turn. The stop after that block
comes with `stop_hook_active` set, and the hook never blocks it, so it cannot loop; nor does it block a turn whose
transcript already holds its block reason (a second guard, for a harness that sends the flag false after a block).
It fails open: a payload without `transcript_path` or a boolean `stop_hook_active` (an unknown harness), a
transcript it cannot read or any other error blocks nothing — it prints nothing on stdout, one line on stderr and
exits 1, which the hook command's `hooks/log-fail.sh` turns into one hooks.log line (never exit 2: on `Stop` that
blocks). It is also silent when

  - the turn called `AskUserQuestion` (the carousel was used),
  - the reply ends with a numbered `Decisions` block (no prose line after it) (the headless form, `docs/carousel.md` § No tool), or
  - the reply asks nothing: only the END of the reply is read (its last non-empty lines, outside code), so a
    status report with a question mid-text, or a rhetorical question in a code block, never counts.

Three patterns, each anchored to the end of the reply, each a CANDIDATE the model judges when the block hands it the line:
  question    one of the last three lines ends with `?`
  offer       one of the last three lines holds an offer phrase ("tell me if", "let me know", "want me to", …)
  waits-list  a heading or label in the last 15 lines such as "Waits for you" or "Open decisions"
`kind(text)` is shared with `carousel_stats.py`, which counts the same thing over many transcripts. Stdlib only.
"""
from __future__ import annotations
import json
import os
import re
import sys


CAROUSEL_TOOL = "AskUserQuestion"
BLOCK_MARK = "carousel check: this reply ends on a prose ask"  # the head of this hook's block reason
TAIL_BYTES = 4_000_000  # the hook reads only the end of a transcript: the last turn is always near it
LINES_OFFER, LINES_LIST = 3, 15

FENCE_RE = re.compile(r"^[ \t]*(```|~~~).*?^[ \t]*\1[ \t]*$", re.S | re.M)
UNCLOSED_FENCE_RE = re.compile(r"^[ \t]*(```|~~~).*\Z", re.S | re.M)
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
TRAIL_RE = re.compile(r"[\s*_~\"')\]>.!]+$")
OFFER_RE = re.compile(
    r"\b(?:tell me (?:if|when|which|what)|let me know|say the word|just say|your call|up to you"
    r"|want me to|would you like|do you want|shall (?:i|we)|should i|if you(?:'d| would)? (?:want|like|prefer)"
    r"|i can also (?:open|file|create|add|write|draft|run|start|send|post|make|build|fix|set up|take|ship|merge"
    r"|prepare|raise|log|do|put|take) (?:an?|the|one|another|that|this|these|those)\b"
    r"|i can also go on"
    r"|needs? your (?:word|go|call|decision|ok|okay|approval|answer|say)|awaits? your"
    r"|(?:waiting (?:on|for)|waits? for) you)\b|\byour go\s*:", re.I)
LIST_RE = re.compile(
    r"^[ \t>#*_-]*(?:waits? for you|waiting (?:on|for) you|needs your (?:word|go|call|decision|answer)"
    r"|open decisions?|decisions? for you|for you to decide)\b[ \t*_]*:?[ \t*_]*$", re.I)
DECISIONS_RE = re.compile(r"^[ \t#*_]*Decisions[ \t*_:]*$", re.M)
NUMBERED_RE = re.compile(r"^\s*1[.)]\s+\S")
FENCE_LINE_RE = re.compile(r"^[ \t]*(```|~~~)")
ITEM_RE = re.compile(r"^\s*\d+[.)]\s+\S")


def _lines(text: str) -> list[str]:
    """The non-empty lines of `text` outside code fences and inline code, in order."""
    t = FENCE_RE.sub("", text or "")
    t = UNCLOSED_FENCE_RE.sub("", t)
    t = INLINE_CODE_RE.sub("", t)
    return [ln.rstrip() for ln in t.splitlines() if ln.strip()]


def _block(text: str) -> str:
    """'' when the reply has no numbered `Decisions` block, 'ends' when the block ends the reply, 'open' when a prose
    line (not an item, an indented continuation or a fence line) follows it."""
    lines = (text or "").splitlines()
    idx = [i for i, ln in enumerate(lines) if DECISIONS_RE.match(ln)]
    if not idx:
        return ""
    rest = [ln for ln in lines[idx[-1] + 1:] if ln.strip()]
    if not rest or not NUMBERED_RE.match(rest[0]):
        return ""
    if all(ITEM_RE.match(ln) or ln[:1] in " \t" or FENCE_LINE_RE.match(ln) for ln in rest):
        return "ends"
    return "open"


def has_decisions_block(text: str) -> bool:
    """True when the reply ends with the headless numbered `Decisions` block."""
    return _block(text) == "ends"


def kind(text: str) -> str:
    """'waits-list', 'offer', 'question' — what the end of this final reply asks the user in prose — or ''."""
    block = _block(text)
    if not text or block == "ends":
        return ""
    lines = _lines(text)
    if not lines:
        return ""
    if any(LIST_RE.match(ln) for ln in lines[-LINES_LIST:]):
        return "waits-list"
    if any(OFFER_RE.search(ln) for ln in lines[-LINES_OFFER:]):
        return "offer"
    if any(TRAIL_RE.sub("", ln).endswith("?") or ln.rstrip().endswith("?") for ln in lines[-LINES_OFFER:]):
        return "question"
    # a prose line after a numbered `Decisions` block is a prose ask of its own, an offer to answer in prose
    return "offer" if block == "open" else ""


def _blocks(rec: dict) -> list[dict]:
    c = (rec.get("message") or {}).get("content")
    if isinstance(c, str):
        return [{"type": "text", "text": c}]
    return [b for b in (c or []) if isinstance(b, dict)]


def is_user_turn(rec: dict) -> bool:
    """A real user message: it starts a turn. Tool results, meta lines and the compaction summary do not."""
    if rec.get("type") != "user" or rec.get("isMeta") or rec.get("isCompactSummary") or rec.get("isSidechain"):
        return False
    return any(b.get("type") != "tool_result" for b in _blocks(rec))


def holds_block(rec: dict) -> bool:
    """A record the harness itself wrote for a hook block that holds this hook's reason: a meta user message, a
    hook-typed attachment or a hook-typed system line. A typed prompt, a reply, a tool result or a file attachment
    that quotes the reason never counts (a typed prompt always starts a turn, `turns`)."""
    t = rec.get("type")
    if t == "user" and rec.get("isMeta"):
        parts = [b.get("text") for b in _blocks(rec) if b.get("type") == "text"]
    elif t == "attachment" and isinstance(rec.get("attachment"), dict) \
            and "hook" in str(rec["attachment"].get("type") or "").lower():
        parts = [json.dumps(rec["attachment"], ensure_ascii=False)]
    elif t == "system" and "hook" in str(rec.get("subtype") or "").lower():
        parts = [rec.get("content")]
    else:
        return False
    return any(isinstance(p, str) and BLOCK_MARK in p for p in parts)


def turns(recs):
    """Walk a transcript's records; yield one dict per turn: `carousel` (calls of AskUserQuestion), `final` (the text
    of the reply the turn ended on, '' when it ended on a tool call or no text), `after_compact` (the turn began
    after a compaction boundary) and `blocked` (the turn holds a harness record of this hook's block reason)."""
    cur = None
    compacted = False
    for rec in recs:
        if rec.get("type") == "system" and rec.get("subtype") == "compact_boundary":
            compacted = True
        elif is_user_turn(rec):
            if cur is not None:
                yield cur
            cur = {"carousel": 0, "final": "", "after_compact": compacted, "blocked": False}
        elif cur is not None and holds_block(rec):
            cur["blocked"] = True
        elif rec.get("type") == "assistant" and cur is not None and not rec.get("isSidechain"):
            for b in _blocks(rec):
                if b.get("type") == "tool_use":
                    cur["final"] = ""
                    if b.get("name") == CAROUSEL_TOOL:
                        cur["carousel"] += 1
                elif b.get("type") == "text" and (b.get("text") or "").strip():
                    cur["final"] = b["text"]
    if cur is not None:
        yield cur


def _tail_records(path: str):
    """The records of the last TAIL_BYTES of a transcript (a cut first line is dropped)."""
    with open(path, "rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        fh.seek(max(0, size - TAIL_BYTES))
        data = fh.read()
    lines = data.decode("utf-8", errors="replace").splitlines()
    if size > TAIL_BYTES:
        lines = lines[1:]
    for line in lines:
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if isinstance(o, dict):
            yield o


def warn(payload: dict) -> str:
    """The one line that names the breach for one Stop-hook input, or ''. Raises ValueError on a payload it cannot
    judge (no transcript path, no boolean `stop_hook_active`) and OSError on a transcript it cannot read."""
    if not isinstance(payload, dict):
        raise ValueError("the Stop payload is not a JSON object")
    active = payload.get("stop_hook_active")
    if not isinstance(active, bool):
        raise ValueError("the Stop payload has no boolean stop_hook_active")
    if active:  # the stop after this hook's own block: never block twice
        return ""
    path = payload.get("transcript_path")
    if not isinstance(path, str) or not path:
        raise ValueError("the Stop payload has no transcript_path")
    last = None
    for last in turns(_tail_records(path)):
        pass
    # the turn already took this hook's block: a second guard beside stop_hook_active, for a harness that sends
    # false after a block
    if last is None or last["carousel"] or last["blocked"]:
        return ""
    text = payload.get("last_assistant_message")
    k = kind(text if isinstance(text, str) and text.strip() else last["final"])
    if not k:
        return ""
    return (f"{BLOCK_MARK} ({k}) and the turn made no {CAROUSEL_TOOL} call. "
            f"Put the open decision in one {CAROUSEL_TOOL} carousel now (a numbered Decisions block where the tool "
            "is missing), or end without the ask when nothing is open (WORKSPACE.md, Rules, Communication).")


def main(argv: list[str]) -> int:
    if argv[:1] == ["hook"]:
        try:
            raw = sys.stdin.read() if sys.stdin is not None and not sys.stdin.isatty() else ""
            msg = warn(json.loads(raw or "{}"))
        except Exception as e:  # noqa: BLE001 — fail open: no block, one stderr line for the hooks log, exit 1
            sys.stderr.write(f"carousel_check.py: {type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"[:200] + "\n")
            return 1
        if msg:
            sys.stdout.write(json.dumps({"decision": "block", "reason": msg}) + "\n")
        return 0
    if len(argv) == 2 and argv[0] == "check":
        with open(argv[1], encoding="utf-8", errors="replace") as fh:
            k = kind(fh.read())
        if k:
            print(k)
        return 0
    sys.stderr.write("usage: carousel_check.py hook | check <file>\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
