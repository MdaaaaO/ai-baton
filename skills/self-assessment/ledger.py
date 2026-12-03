#!/usr/bin/env python3
"""ledger.py — the self-assessment skill's report ledger: one copy-ready card per composed week on a
single self-contained HTML page (published as a private Artifact; URL in `self_assessment.ledger_url`).

    ledger.py card  <weeks/YYYY-Wnn.md> [--tag TEXT] [--mode MODE]  # print the card as JSON
    ledger.py build (--page index.html | --init) --week <file>... --out <html>
                    [--title T] [--eyebrow T] [--report-url URL] [--tag TEXT] [--mode MODE]
    ledger.py check <html>                       # ids unique, no local paths, no placeholders, ≥3 sections

`card` parses the week file: the frontmatter `title:` gives id + dates, `status:`/banner give the tag
(`composed <date>, week in progress …` while `status: active`; `back-filled <date>` when the
frontmatter says `provenance: back-fill`), the `## <report> update` block gives the sections (`**Heading**`
or `### Heading` lines, `- ` bullets, indented continuations) — `week-file` mode never writes that block,
so a week file composed in that mode falls back to its own `## ` sections instead (`--mode` overrides the
store's `self_assessment.report`, which is the default). `build` merges cards into the page's
`<script id="data">` JSON by id (replace or append, sorted by year+week) and refreshes the masthead.
`--init` starts from `ledger-template.html` next to this script. stdlib only, no network — the
publish itself is the Artifact tool (`url` = the configured ledger URL; without it on the first run).
"""
from __future__ import annotations

import argparse
import datetime as dt
import html as html_mod
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "context-db" / "bin"))
import kit_profile as profile  # noqa: E402
from outbound_lint import path_hit  # noqa: E402  the one local-path list

TEMPLATE = HERE / "ledger-template.html"
DATA_RE = re.compile(r'(<script id="data" type="application/json">)(.*?)(</script>)', re.S)
FM_RE = re.compile(r"\A---\n(.*?)\n---\n", re.S)
# A template placeholder that leaked into a composed week file: an angle-bracket hint (`<one sentence…>`,
# `<Evidence link>`, `<step 1's Monday>`), a literal ellipsis, or an unfilled `TBD`/`TODO` marker — none of
# these belong in a published card. `PLACEHOLDER_TAIL_RE` covers the non-bracket shapes; the angle-bracket
# shape is broad (`<[^<>]+>`, so it catches any hint) with three narrow exclusions checked in
# `_is_angle_placeholder` — a generic type directly after an identifier (`Option<T>`), a bare `<`/`>` with
# whitespace on both sides (a comparison, `p99 < 200ms and > 50ms`), and a real HTML tag with no spaces
# (`</script>`, `<br>`). `check_html` only ever runs this on the cards a build just composed (`new_ids`),
# never a previously published one.
PLACEHOLDER_TAIL_RE = re.compile(r"^\s*…\s*$|\s…\s*$|\bTBD\b|\bTODO\b")  # prose may still use "…" mid-sentence
# a date range's separator: an en dash, or a hyphen set off by spaces (a bare hyphen is part of an ISO date, 2026-10-05)
RANGE_SEP_RE = re.compile(r"\s+-\s+|\s*–\s*")
# The placeholders `ledger-template.html` carries (and `load_page`/`refresh_masthead` fill): only these are "unfilled"
# when left in a built page; any other `{{…}}` is a card's own text.
PAGE_PLACEHOLDER_RE = re.compile(r"\{\{(?:TITLE|EYEBROW|REPORT_LINK|N|RANGE)\}\}")
ANGLE_RE = re.compile(r"<[^<>]+>")
COMPARISON_ANGLE_RE = re.compile(r"(?<=\s)[<>](?=\s)")  # a bare </> flanked by whitespace: a comparison
GENERIC_TYPE_RE = re.compile(r"\w<[\w, ]+>")  # `Option<T>`, `List<int, str>` — a generic type, not a hint
HTML_TAG_RE = re.compile(r"\A</?[a-z]+>\Z")  # `</script>`, `<br>` — a real tag, not a hint
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)  # a scaffold's instructional comment, never bullet text


def _is_angle_placeholder(text: str) -> bool:
    masked = COMPARISON_ANGLE_RE.sub(" ", text)
    for m in ANGLE_RE.finditer(masked):
        span = m.group(0)
        if HTML_TAG_RE.match(span):
            continue
        start = m.start()
        if start > 0 and re.match(r"\w", masked[start - 1]) and GENERIC_TYPE_RE.match(masked, start - 1):
            continue
        return True
    return False


def is_placeholder(text: str) -> bool:
    return bool(PLACEHOLDER_TAIL_RE.search(text)) or _is_angle_placeholder(text)


def frontmatter(text: str) -> dict[str, str]:
    m = FM_RE.match(text)
    fm: dict[str, str] = {}
    if not m:
        return fm
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            fm[k.strip()] = v.strip().strip('"')
    return fm


def week_id(path: Path, fm: dict[str, str]) -> tuple[int, int]:
    m = re.search(r"(\d{4})-W(\d{2})", path.stem) or re.search(r"(\d{4})-W(\d{2})", fm.get("title", ""))
    if not m:
        sys.exit(f"{path}: cannot find YYYY-Wnn in the file name or title")
    return int(m.group(1)), int(m.group(2))


def week_dates(year: int, week: int) -> str:
    mon = dt.date.fromisocalendar(year, week, 1)
    sun = mon + dt.timedelta(days=6)
    return f"{mon:%a %b} {mon.day} – {sun:%a %b} {sun.day}, {sun.year}"


def _heading(line: str) -> str | None:
    """A `**Bold**` or `### H3` sub-heading inside the report block."""
    m = re.match(r"^\*\*(.+?)\*\*\s*$", line) or re.match(r"^###\s+(.+?)\s*$", line)
    return m.group(1).strip() if m else None


def _top_heading(line: str) -> str | None:
    """A week file's own `## Heading` (not `### …`, not the single `# Title`)."""
    m = re.match(r"^##\s+(.+?)\s*$", line)
    return m.group(1).strip() if m else None


def _sections(text: str, heading_of) -> list[dict]:
    sections: list[dict] = []
    cur = None
    for line in text.splitlines():
        name = heading_of(line)
        if name is not None:
            cur = {"heading": name, "bullets": []}
            sections.append(cur)
            continue
        if cur is None:
            continue
        if re.match(r"^\s*[-*]\s+", line):
            cur["bullets"].append(re.sub(r"^\s*[-*]\s+", "", line).strip())
        elif line.startswith("  ") and cur["bullets"] and line.strip():
            cur["bullets"][-1] += " " + line.strip()
        elif line.strip() and not cur["bullets"]:
            # a heading followed by one plain sentence (the "nothing beyond the above" case)
            cur["bullets"].append(line.strip())
    return [s for s in sections if s["bullets"]]


def parse_block(text: str, mode: str) -> list[dict]:
    """Sections of the report block: the last `## … update` heading to the next `## ` or EOF.
    `mode` is `self_assessment.report`. The block only exists in `lattice` mode (the `week-file`
    template omits it on purpose — the week file itself is the deliverable there), so a missing
    heading means different things depending which mode composed the file: in `week-file` mode it
    is expected — fall back to the week file's own `## ` sections and say so on stderr; any other
    mode is missing a block it should have, which is a real bug worth naming."""
    heads = [m for m in re.finditer(r"^## .*update.*$", text, re.M | re.I)]
    if not heads:
        if mode == "week-file":
            print("note: no `## … update` heading (expected — week-file mode omits it); "
                  "using the week file's own `## ` sections instead", file=sys.stderr)
            return _sections(HTML_COMMENT_RE.sub("", text), _top_heading)
        sys.exit(f"no `## … update` heading in the week file — required when self_assessment.report is {mode!r}")
    start = heads[-1].end()
    nxt = re.search(r"^## ", text[start:], re.M)
    block = text[start : start + nxt.start()] if nxt else text[start:]
    return _sections(block, _heading)


def make_card(path: Path, extra_tag: str = "", mode: str | None = None) -> dict:
    text = path.read_text(encoding="utf-8")
    fm = frontmatter(text)
    if mode is None:
        mode = profile.get("self_assessment.report", "week-file") or "week-file"
    year, week = week_id(path, fm)
    title = fm.get("title", "")
    m = re.search(r"—\s*(.+?)\s*(?:\(|$)", title)
    dates = m.group(1).strip() if m else week_dates(year, week)
    tags: list[str] = []
    sp = re.search(r"\(\s*(sprint:[^)]*)\)", title)
    if sp:
        tags.append(sp.group(1).strip())
    updated = fm.get("updated", "")
    # Provenance comes from the frontmatter, never from prose: a normal week may *mention* back-fill.
    if re.search(r"back-?fill", fm.get("provenance", ""), re.I):
        tags.append(f"back-filled {updated}".strip())
    elif fm.get("status", "") == "active":
        tags.append(f"composed {updated}, week in progress — re-check after the Monday re-run".strip())
    if extra_tag:
        tags.append(extra_tag)
    fri = dt.date.fromisocalendar(year, week, 5)
    return {
        "id": f"W{week:02d}",
        "year": year,
        "dates": dates,
        "tag": " · ".join(tags),
        "nudge": f"{fri:%a %b} {fri.day}",
        "sections": parse_block(text, mode),
    }


def card_year(c: dict) -> int:
    if "year" in c:
        return int(c["year"])
    m = re.search(r"(\d{4})\s*$", c.get("dates", ""))
    return int(m.group(1)) if m else 0


def sort_key(c: dict) -> tuple[int, int]:
    return card_year(c), int(re.sub(r"\D", "", c["id"]) or 0)


def load_page(args) -> str:
    if args.init:
        html = TEMPLATE.read_text(encoding="utf-8")
        esc = lambda t: html_mod.escape(t, quote=True)  # noqa: E731 — every insert is text or an attribute
        title = esc(args.title or "Update Ledger")
        eyebrow = esc(args.eyebrow or profile.identity("WORKSPACE_USER") or "Weekly updates")  # plugin option, else settings.local.json
        link = (
            f'<span><a href="{esc(args.report_url)}" target="_blank" rel="noopener">Open the update form ↗</a></span>'
            if args.report_url
            else ""
        )
        html = html.replace("{{TITLE}}", title).replace("{{EYEBROW}}", eyebrow).replace("{{REPORT_LINK}}", link)
        return html
    page = Path(args.page)
    if not page.is_file():
        sys.exit(f"{page}: no such file — re-fetch the page named by `self_assessment.ledger_url` (Artifact "
                 "read) before `ledger.py build`, or pass --init if this is the first run on this machine")
    return page.read_text(encoding="utf-8")


def refresh_masthead(html: str, data: list[dict]) -> str:
    n = len(data)
    html = html.replace("{{N}}", str(n))
    html = re.sub(r'(<b id="m-weeks">)[^<]*(</b>)', rf"\g<1>{n}\g<2>", html)
    html = re.sub(r'(<p class="standfirst">)\S+( weekly updates)', rf"\g<1>{n}\g<2>", html)
    if data:
        first, last = data[0]["dates"], data[-1]["dates"]
        start = re.sub(r"^\w{3}\s+", "", RANGE_SEP_RE.split(first, maxsplit=1)[0]).strip()
        end = RANGE_SEP_RE.split(last)[-1].strip()
        end = re.sub(r"^\w{3}\s+", "", end)
        rng = f"{start} – {end}"
        html = html.replace("{{RANGE}}", rng)
        html = re.sub(r'(<div class="mast-meta">\s*<span>)[^<]*(</span>)', rf"\g<1>{rng}\g<2>", html, count=1)
    return html


def build(args) -> None:
    html = load_page(args)
    m = DATA_RE.search(html)
    if not m:
        sys.exit("page has no <script id=\"data\"> block — not a ledger page")
    data = json.loads(m.group(2) or "[]")
    new_ids: set[tuple[int, str]] = set()
    for w in args.week:
        card = make_card(Path(w), args.tag, args.mode)
        new_ids.add((card["year"], card["id"]))
        data = [c for c in data if not (c["id"] == card["id"] and card_year(c) == card["year"])]
        data.append(card)
    data.sort(key=sort_key)
    # `</` → `<\/` so a bullet quoting "</script>" cannot terminate the data block.
    payload = json.dumps(data, ensure_ascii=False, indent=1).replace("</", "<\\/")
    html = html[: m.start(2)] + payload + "\n" + html[m.end(2) :]
    html = refresh_masthead(html, data)
    # Placeholder text and local paths are only ever checked on the cards this run just composed — an old, already
    # published card is never re-audited, so one legitimate `<`/`>` bullet that slipped past a stale
    # version of this check can never block every later build.
    problems = check_html(html, new_ids)
    if problems:
        # Never leave a publishable file behind on a failed check — a session that only sees the
        # file exists would republish it over the live ledger.
        rejected = Path(str(args.out) + ".rejected")
        rejected.write_text(html, encoding="utf-8")
        Path(args.out).unlink(missing_ok=True)
        print("\n".join("⚠ " + p for p in problems), file=sys.stderr)
        sys.exit(f"check failed — nothing written to {args.out} (inspect {rejected}); fix the week file, not the page")
    Path(args.out).write_text(html, encoding="utf-8")
    print(f"wrote {args.out} — {len(data)} cards: {', '.join(c['id'] for c in data)}")


def check_html(html: str, new_ids: set[tuple[int, str]] | None = None) -> list[str]:
    """`new_ids` scopes the placeholder and local-path checks to the cards a `build` just composed — `None` (the
    standalone `check` command, auditing a whole page by hand) checks every card, since there is no
    "this run" to narrow to."""
    m = DATA_RE.search(html)
    if not m:
        return ["no data block"]
    data = json.loads(m.group(2) or "[]")
    problems: list[str] = []
    seen: set[tuple[int, str]] = set()
    for c in data:
        key = (card_year(c), c["id"])
        if key in seen:
            problems.append(f"{c['id']}: duplicate card")
        seen.add(key)
        if len(c.get("sections", [])) < 3:
            problems.append(f"{c['id']}: only {len(c.get('sections', []))} section(s)")
        is_new = new_ids is None or key in new_ids  # an old card is never re-judged by a widened list
        for s in c.get("sections", []):
            for b in s["bullets"]:
                if is_new and path_hit(b):
                    problems.append(f"{c['id']}: local path in a bullet — {b[:60]}…")
                if is_new and is_placeholder(b):
                    problems.append(f"{c['id']}: placeholder text in a bullet — {b[:60]}…")
    left = sorted({m.group(0) for m in PAGE_PLACEHOLDER_RE.finditer(html)})
    if left:
        problems.append(f"unfilled {', '.join(left)} left in the page")
    return problems


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("card")
    c.add_argument("week")
    c.add_argument("--tag", default="")
    c.add_argument("--mode", default=None, help="self_assessment.report override (default: read from the store)")
    b = sub.add_parser("build")
    g = b.add_mutually_exclusive_group(required=True)
    g.add_argument("--page")
    g.add_argument("--init", action="store_true")
    b.add_argument("--week", nargs="+", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--title", default="")
    b.add_argument("--eyebrow", default="")
    b.add_argument("--report-url", default="")
    b.add_argument("--tag", default="")
    b.add_argument("--mode", default=None, help="self_assessment.report override (default: read from the store)")
    k = sub.add_parser("check")
    k.add_argument("html")
    args = ap.parse_args()
    if args.cmd == "card":
        print(json.dumps(make_card(Path(args.week), args.tag, args.mode), ensure_ascii=False, indent=1))
    elif args.cmd == "build":
        build(args)
    else:
        problems = check_html(Path(args.html).read_text(encoding="utf-8"))
        print("\n".join(problems) if problems else "OK")
        sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
