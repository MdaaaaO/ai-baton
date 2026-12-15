#!/usr/bin/env python3
"""brief.py --run <dir> --max-rows N [--names JSON] [--teams JSON] [--now 'YYYY-MM-DD HH:MM'] [--no-trailer]

Renders the pr-scan brief from one finished run dir, so no model turns it into markdown. Reads
`<dir>/queue.json` (rows with `.section` / `.state_label` from row-state.py), `<dir>/summary.txt` (the
sweep's `summary:` line) and `<dir>/errors.txt`; prints the brief, or the single word `NO-OP` when the
summary says `new=0`, `hidden_new=0`, `dead_new=0` and `pending_auto=0` (`dead_new`: a row that just turned to `runner died`; `hidden_new` leaves out the unseen rows an earlier
brief announced). The layout is `reference/answer-format.md` § Template; its column
rules are the functions below.

Writes three files beside `queue.json`:
  brief.md       what was printed (the Monitor's wake line points at it)
  printed.json   the rows the tables printed, `[]` on NO-OP: the only rows `--mark` / `--mark-only` record as `surfaced`
  announced.json the hidden unseen rows the "more unseen" line names, `[]` when none: `--mark` / `--mark-only` record them
                 as `announced` (still unseen, so they take a slot when one frees)

`--no-trailer` drops the `MARK` line (pr-scan.sh `--brief --mark` has marked the run itself). `--now`
pins the header time (tests); default is the current UTC time. `--names` is the profile's
`github.display_names` map (login -> first name), `--teams` the `github.owner_teams` list (a prio-3 row names the
requested team that is one of them). No `gh` call, no ledger write.
Exit 0 = rendered; 2 = an input is missing or unreadable (one line on stderr).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
import unicodedata
from pathlib import Path

SECTIONS = ("Needs you", "New — not started", "Handled this tick", "Follow-up — manual", "Watching")
PRIO_WORDS = {1: "direct", 2: "follow-up", 3: "team", 4: "sweep", 5: "other", 6: "reviewed"}
# the summary's dropped(...) keys, in header order, and the word each prints as
DROPPED = (("bots", "bots"), ("draft", "draft"), ("stale", "stale"), ("done", "done"),
           ("skipped", "skipped"), ("approved", "approved"), ("cap", "over cap"), ("failed", "failed"))
BOT = {"green": "🟢", "yellow": "🟡", "red": "🔴"}
DASH = "–"
TITLE_MAX = 45
TITLE_MIN = 8
NAME_MIN = 8
LANE_MAX = 14   # a claimant's session name in the `Why now` cell is cut to this, and to LANE_MIN when the row is still too wide
LANE_STEPS = (8,)   # never shorter, so the name still points at one session; then the `lane: ` word goes (`; <name>`)
NAME_MAX = 12   # the author name is cut to this only when the title at TITLE_MIN still leaves the row too wide
WIDTH_MAX = 95   # a rendered table row stays within this many characters, link targets left out
TABLE_HEAD = ("| # | PR | Prio | Why now | Size | Humans · Thr · Bot | Author · Title | State |\n"
              "|--:|----|------|---------|-----:|:--:|----|----|")
MARK = "MARK — run: bash $BATON/skills/pr-scan/pr-scan.sh --mark-only --run '{out}'"


def parse_summary(line: str) -> dict:
    """`summary: union=3 … dropped(bots=1 … stale>14d=2 …) … out=/x` -> {key: value}; `stale>14d` -> `stale`."""
    out = {}
    for key, val in re.findall(r"([A-Za-z_]+)(?:>\w+)?=([^\s)]*)", line):
        out[key] = val
    return out


def num(summary: dict, key: str) -> int:
    try:
        return int(summary.get(key, "0"))
    except ValueError:
        return 0


def cell(text: str) -> str:
    """A table cell never wraps or breaks the table: newlines become spaces, `|` is escaped."""
    return " ".join(str(text).split()).replace("|", "\\|")


def short_repo(row: dict) -> str:
    return str(row.get("repo", "")).split("/")[-1]


def link(row: dict, bare: bool = False) -> str:
    """`[repo#n](url)`; `[#n](url)` when the section title names the repo (`bare`)."""
    return f"[{'' if bare else short_repo(row)}#{row.get('pr')}]({row.get('url', '')})"


def mmdd(iso) -> str:
    return iso[5:10] if isinstance(iso, str) and len(iso) >= 10 else "?"


def width(line: str) -> int:
    """Terminal columns a rendered row takes: a `[text](url)` link counts as `[text]` (the target is not drawn), a wide
    character (an emoji, CJK) as 2."""
    text = re.sub(r"\]\([^)]*\)", "]", line)
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def prio_cell(row: dict) -> str:
    """The prio number (answer-format.md § Column rules names the words), then ` ‼` over deep_lines, ` ✓` trivial."""
    s = str(row.get("prio"))
    if row.get("deep"):
        s += " ‼"
    if (row.get("auto") or {}).get("eligible"):
        s += " ✓"
    return s


# a label no prefix rule shortens well (answer-format.md § State short forms)
STATE_SHORT = {"approve pending checks (retry gate)": "pending checks"}


def state_cell(row: dict) -> str:
    """`.state_label` less what its section title already says. The label's lead word (`needs you`, `new`, `handled`,
    `follow-up`, `watching`) is dropped only when it is the section's own; else the label stays whole, `(x)` read as `x`."""
    label = str(row.get("state_label") or "?")
    if label in STATE_SHORT:
        return STATE_SHORT[label]
    m = re.fullmatch(r"([^()]*?) \((.*)\)", label)
    if not m:
        return label
    lead, section = m.group(1).lower(), str(row.get("section") or "").lower()
    # `follow-up` is never dropped: its short form would equal a `new` one in another section
    return m.group(2) if lead != "follow-up" and section.startswith(lead) else f"{m.group(1)} {m.group(2)}"


def team_slug(t: str) -> str:
    """`@acme/platform`, `acme/platform`, `platform` -> `platform` (requested teams carry `@<slug>`)."""
    return str(t).lstrip("@").rsplit("/", 1)[-1].lower()


def why_now(row: dict, owner_teams: list) -> str:
    """One clause of fact the other columns do not carry (answer-format.md § Why now)."""
    p = row.get("prio")
    if p == 6:
        return "your review"
    if p == 1:
        return f"direct, upd {mmdd(row.get('updated'))}"
    if p == 2:
        if row.get("kind") == "follow_up":
            n = (row.get("threads") or {}).get("mine")
            # the threads could not be read: unknown, like the Thr column
            return f"replied in {'?' if n is None else n}"
        return "new head"
    if p == 3:
        teams = [t for t in (row.get("requested") or []) if isinstance(t, str) and t.startswith("@")]
        if owner_teams:   # github.owner_teams set: only one of the user's own teams explains the request
            mine = {team_slug(t) for t in owner_teams}
            teams = [t for t in teams if team_slug(t) in mine]
        return f"via {teams[0]}" if teams else "team request"
    return f"upd {mmdd(row.get('updated'))}"


def lane_note(row: dict, lane_max: int = LANE_MAX, word: bool = True) -> str:
    """`lane: <session>` for a row another live session claims (`.claimed_by`, from session_claims.py), else ``. A name over
    `lane_max` characters is cut; several claimants read as the first (`pr-review` step 0 names the rest). `word=False`
    drops the `lane: ` word (the last step for a crowded row)."""
    names = [x.strip() for x in str(row.get("claimed_by") or "").split(",") if x.strip()]
    if not names:
        return ""
    first = names[0] if len(names[0]) <= lane_max else names[0][:lane_max - 1] + "…"
    return f"lane: {first}" if word else first


def humans_cell(row: dict) -> str:
    if "reviews" in (row.get("degraded") or []):
        h = "?"
    else:
        h = ",".join(str(x.get("state", ""))[:3] for x in (row.get("humans") or [])) or DASH
    t = (row.get("threads") or {}).get("open")
    t = "?" if t is None else str(t)
    return f"{h} · {t} · {BOT.get(row.get('bot'), DASH)}"


def author_cell(row: dict, names: dict, limit: int = TITLE_MAX, name_max=None) -> str:
    login = str(row.get("author", ""))
    name = names.get(login) or login
    if name_max and len(name) > name_max:
        name = name[:name_max - 1] + "…"
    title = " ".join(str(row.get("title", "")).split())
    if len(title) > limit:
        title = title[:limit] + "…"
    return f"{name} · {title}"


def row_line(i: int, row: dict, names: dict, owner_teams: list, bare: bool = False) -> str:
    """One table row. The title is cut as far as it takes to stay within WIDTH_MAX (never under TITLE_MIN)."""
    line = ""
    # the title shrinks first (to TITLE_MIN); a name over NAME_MAX is cut next, then the title goes on to 1, then the name to NAME_MIN;
    # a claimed row's `lane:` name is cut last of all (LANE_MAX, then 8 characters, never less: a shorter cut names no one),
    # and then the `lane: ` word goes; a row still over WIDTH_MAX after that is printed as it is
    steps = [(n, True) for n in (LANE_MAX,) + LANE_STEPS] + [(LANE_STEPS[-1], False)]
    for lane_max, word in steps if lane_note(row) else [(LANE_MAX, True)]:
        for name_max, floor in ((None, TITLE_MIN), (NAME_MAX, 1), (NAME_MIN, 1)):
            for limit in range(TITLE_MAX, floor - 1, -1):
                why = why_now(row, owner_teams)
                if lane_note(row):
                    why += f"; {lane_note(row, lane_max, word)}"
                cells = [str(i), link(row, bare), prio_cell(row), why,
                         f"{row.get('lines')}/{row.get('files')}", humans_cell(row),
                         author_cell(row, names, limit, name_max), state_cell(row)]
                line = "| " + " | ".join(cell(c) for c in cells) + " |"
                if width(line) <= WIDTH_MAX:
                    return line
    return line


def section_repo(rows: list) -> str:
    """The repo every row of a section shares (it then goes in the section title), else ``."""
    repos = {short_repo(r) for r in rows}
    return repos.pop() if len(repos) == 1 else ""


def header(summary: dict, now: str) -> str:
    parts = [f"**PR QUEUE** · {now} UTC", f"{num(summary, 'candidates')} candidates", f"{num(summary, 'new')} new"]
    dropped = [f"{num(summary, k)} {w}" for k, w in DROPPED if num(summary, k)]
    if dropped:
        parts.append("dropped: " + " · ".join(dropped))
    parts.append(f"errors {num(summary, 'errors')}")
    return " · ".join(parts)


def auto_line(shown: list, summary: dict) -> str:
    items = []
    for r in shown:
        a = r.get("auto") or {}
        if not a.get("eligible"):
            continue
        s = f"{link(r)} {a.get('class') or '?'}"
        if a.get("packages"):
            s += " (" + ", ".join(str(p) for p in a["packages"]) + ")"
        # the gate's other facts the queue holds: unresolved threads and the review bot's Assessment
        t = (r.get("threads") or {}).get("open")
        s += f" · threads {'?' if t is None else t} · bot {BOT.get(r.get('bot'), DASH)}"
        items.append(s)
    return f"**Auto** ({summary.get('auto_mode', 'off')}) · " + (", ".join(items) or "none")


def auto_comment_line(shown: list, summary: dict) -> str:
    items = [link(r) for r in shown if (r.get("auto_comment") or {}).get("eligible")]
    head = f"**AUTO-COMMENT** ({summary.get('auto_comment_mode', 'off')}) · "
    if items:
        return head + ", ".join(items)
    pending = num(summary, "pending_auto")
    # rows still owed a runner but none in the table (max_rows cut them, or max_per_tick deferred them): say so,
    # since this tick may have woken on pending_auto alone
    return head + (f"none shown · {pending} pending" if pending else "none")


def hidden_unseen(queue: list, max_rows: int) -> list:
    """The rows past max_rows that are unseen, not `done` and not announced yet: the ones the "more unseen" line names."""
    return [r for r in queue[max_rows:]
            if not r.get("surfaced") and not r.get("announced") and r.get("kind") != "done"]


def render(queue: list, summary: dict, errors: list, names: dict, max_rows: int, now: str,
           out_dir: str, trailer: bool, owner_teams: list = ()) -> tuple[str, list, list]:
    """Returns (text, printed rows, announced rows). NO-OP prints and announces no row."""
    if num(summary, "new") == 0 and num(summary, "hidden_new") == 0 and num(summary, "pending_auto") == 0 \
            and num(summary, "dead_new") == 0:
        # hidden_needs alone never wakes: those rows were surfaced before, and marking the printed rows cannot clear it
        return "NO-OP", [], []
    shown = queue[:max_rows]
    by_section = {s: [] for s in SECTIONS}
    for r in shown:
        # a row with no section (row-state.py failed: errors > 0 says so) is listed under New, State `?`
        by_section.get(r.get("section"), by_section[SECTIONS[1]]).append(r)
    printed = [r for s in SECTIONS for r in by_section[s]]
    out = [header(summary, now), ""]
    i = 0
    for s in SECTIONS:
        repo = section_repo(by_section[s])
        out.append(f"**{s}**" + (f" · {repo}" if repo else ""))
        if by_section[s]:
            out.append(TABLE_HEAD)
            for r in by_section[s]:
                i += 1
                out.append(row_line(i, r, names, list(owner_teams), bool(repo)))
        else:
            out.append("none")
        out.append("")
    hidden = num(summary, "hidden_new")
    announced = hidden_unseen(queue, max_rows) if hidden else []
    if hidden:
        out.append(f"+{hidden} more unseen, not shown" + (": " + ", ".join(link(r) for r in announced) if announced else ""))
    if num(summary, "hidden_needs"):
        out.append(f"+{num(summary, 'hidden_needs')} more rows that need you beyond max_rows")
    out.append(auto_line(shown, summary))
    out.append(auto_comment_line(shown, summary))
    if errors:
        more = f" (+{len(errors) - 3} more in errors.txt)" if len(errors) > 3 else ""
        out.append(f"**Errors** · {'; '.join(' '.join(e.split()) for e in errors[:3])}{more}")
    out.append(f"**Next** · `/pr-review <org>/<repo> <pr>` for the row you pick · errors {num(summary, 'errors')}")
    if trailer:
        out.append(MARK.format(out=out_dir))
    return "\n".join(out), printed, announced


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", required=True, help="the finished run dir (queue.json, summary.txt, errors.txt)")
    ap.add_argument("--max-rows", type=int, required=True)
    ap.add_argument("--names", default="{}", help="github.display_names as JSON (login -> first name)")
    ap.add_argument("--teams", default="[]", help="github.owner_teams as JSON (a list of team slugs)")
    ap.add_argument("--now", default=None, help="header time 'YYYY-MM-DD HH:MM' (UTC); default: now")
    ap.add_argument("--no-trailer", action="store_true", help="omit the MARK line (the run is marked already)")
    a = ap.parse_args(argv)
    run = Path(a.run)
    try:
        queue = json.loads((run / "queue.json").read_text())
        summary = parse_summary((run / "summary.txt").read_text())
    except (OSError, ValueError) as e:
        print(f"brief.py: cannot read the run in {run}: {e}", file=sys.stderr)
        return 2
    if not isinstance(queue, list):
        print(f"brief.py: {run / 'queue.json'} is not a JSON array", file=sys.stderr)
        return 2
    try:
        errors = [ln.strip() for ln in (run / "errors.txt").read_text().splitlines() if ln.strip()]
    except OSError:
        errors = []
    try:
        names = json.loads(a.names or "{}")
    except ValueError:
        names = {}
    if not isinstance(names, dict):
        names = {}
    try:
        teams = json.loads(a.teams or "[]")
    except ValueError:
        teams = []
    teams = [t for t in teams if isinstance(t, str)] if isinstance(teams, list) else []
    now = a.now or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d %H:%M")
    text, printed, announced = render(queue, summary, errors, names, a.max_rows, now, str(run), not a.no_trailer, teams)
    try:
        (run / "brief.md").write_text(text + "\n")
        (run / "printed.json").write_text(json.dumps(printed))
        (run / "announced.json").write_text(json.dumps(announced))
    except OSError as e:
        print(f"brief.py: cannot write the brief into {run}: {e}", file=sys.stderr)
        return 2
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
