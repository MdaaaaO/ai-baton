#!/usr/bin/env python3
"""cost_report.py — the user's own Claude Code spend against the work shipped.

Two modes, decided from the env config (`kit_profile.py get cost` + `systems.datalake`):

  org      `cost.spend_table` set and `systems.datalake` true → BILLED cost from the warehouse
           spend table (`sql` prints the two queries; `ingest` normalises the query results) plus an
           ANONYMOUS control (every other user in the table, aggregate per user-day, never named).
  private  otherwise → ESTIMATED list-price cost from the local Claude Code transcripts
           (`collect-private`: ~/.claude/projects/*/*.jsonl + subagents, priced per model like
           session_stats.py), optionally merged with a CSV export (`--csv`). No control.

Work units are PRs opened/merged (`work-prs`, GitHub search by the user's login) and tickets closed
(`work-tickets` for a GitHub tracker; for any other tracker the skill runs the env store's
`tracker.query resolved_by_me` through the tracker tool and saves a TSV — see SKILL.md). Every report opens with a **Basis** block: billed vs estimated, price
table, which work sources were reachable, control present or not, the rules applied.

Subcommands — exact flags are `cost_report.py <cmd> --help`; this list is names + shape only, so it
cannot drift the way a hand-kept flag list does:
  mode                 print the resolved mode + basis as JSON
  sql                  org mode: print the own-rows daily query and the control query
  propose-columns      org mode: DESCRIBE-result column names → a role mapping (score + alternatives)
  ingest               normalise query results (JSON array of row objects, any case) into daily/control JSON
  collect-private      local transcripts (+ optional CSV) → daily JSON, estimated at list price
  work-prs             GitHub search: PRs opened/merged by the user → a TSV
  work-tickets         tracker.kind == github only: tickets closed by the user → a TSV
  report               daily (+ control, prs, tickets, swarm ledgers) → the Basis-first Markdown/JSON report
  run                  private mode, one call: collect-private → work-prs → work-tickets → report (`make cost-report`)

Rules baked in: per-day rates use WEEKDAYS only (ISO 1–5);
work data is CAPPED at the last spend day; a phase list may name an excluded changeover day
(`X=YYYY-MM-DD..YYYY-MM-DD`, a one-day phase); the fixed-price basis reprices every token at ONE list price so the
habit metric (fixed $/Mout) is free of model routing; lines changed are never a denominator.
Stdlib only.
"""
from __future__ import annotations
import argparse
import contextlib
import csv
import glob
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parent.parent
sys.path.insert(0, str(KIT / "context-db" / "bin"))
import fsutil  # noqa: E402  (atomic_write — the engine's torn-write-free JSON writer)
import kit_profile as profile  # noqa: E402
import session_stats  # noqa: E402  (_cost, price_for, prices, priced_at, unpriced — the table is the env config's `cost.prices`, else built in)
import swarm  # noqa: E402  (the task ledger's one spend rule, for the swarm section)
import swarm_budget  # noqa: E402  (the four caps an assignment runs under)
import transcripts  # noqa: E402  (the shared transcript reader)

FIXED = session_stats.prices()[:4]  # (in, cache_write, cache_read, out) $/Mtok — the habit basis; honours
# SESSION_STATS_PRICES the same way session_stats.py's own CLI does, instead of always the built-in table
CHEAP = ("sonnet", "haiku")
HAIKU = ("haiku",)  # the cheapest tier on its own: `cheap%` cannot show a Sonnet→Haiku switch (both count as cheap)
RESERVED_BUCKET_NAMES = {"prior-7d", "rolling-7d"}  # the rolling-7 pair `report` always builds itself; a
# `--phase`/`cost.phases` entry reusing one of these names would silently merge into (or overwrite) it.
# A phase named like a week bucket (`YYYY-Wnn`, WK_RE below) is refused the same way — `--view weekly/all`
# keys `metrics` by the same string a `_iso_week()` bucket would use.
COLUMN_KEYS = ("date", "email", "model", "cost", "input", "output", "cache_read", "cache_write")
# Org mode has NO default column names or row filter: every warehouse has its own schema, and a default
# would silently build SQL for one environment's table. cost.columns + cost.filters are required there.
CSV_ALIASES = {  # private-mode CSV header → canonical field (lower-cased, non-alnum stripped)
    "date": "d", "day": "d", "spenddate": "d", "usagedate": "d", "timestamp": "d",
    "model": "model", "modelid": "model", "modelname": "model",
    "costusd": "usd", "cost": "usd", "usd": "usd", "amount": "usd",
    "inputtokens": "inp", "input": "inp", "uncachedinputtokens": "inp",
    "outputtokens": "outp", "output": "outp",
    "cachedinputtokens": "cached", "cachereadtokens": "cached", "cachereadinputtokens": "cached",
    "cachecreationtokens": "cwrite", "cachewritetokens": "cwrite", "cachecreationinputtokens": "cwrite",
}


# ----------------------------------------------------------------------------- config / mode
def cfg() -> dict:
    c = profile.get("cost", {}) or {}
    return c if isinstance(c, dict) else {}


def columns() -> dict:
    c = cfg().get("columns") or {}
    return {k: str(c.get(k) or "").strip() for k in COLUMN_KEYS}


def user_email() -> str:
    return str(cfg().get("email") or "").strip()


def missing_org_config() -> list[str]:
    """Every cost.* value org mode needs and does not have — the caller exits 2 with the list."""
    c = cfg()
    miss = [f"cost.columns.{k}" for k, v in columns().items() if not v]
    if "filters" not in c:
        miss.append("cost.filters (the predicate selecting Claude Code rows; \"\" for none)")
    if not user_email():
        miss.append("cost.email")
    return miss


def resolve_mode() -> dict:
    c = cfg()
    datalake = bool(profile.get("systems.datalake", False))
    table = str(c.get("spend_table") or "").strip()
    org = datalake and bool(table)
    return {
        "mode": "org" if org else "private",
        "cost_basis": "billed" if org else "estimated (list price per model, session_stats.py table)",
        "spend_table": table if org else None,
        "email": user_email() if org else None,
        "filters": (c.get("filters") if "filters" in c else None) if org else None,
        "missing": missing_org_config() if org else [],
        "control": "anonymous aggregate of every other user in the spend table (weekdays, per user-day)" if org else None,
        "tracker": profile.get("tracker.kind", "none"),
        "github_login": profile.identity("WORKSPACE_GITHUB_LOGIN"),  # plugin option, else settings.local.json env
        "github_org": profile.get("github.org", ""),
        "extra_repos": c.get("extra_repos", []),
        "phases": c.get("phases", []),
        "fixed_prices": {"input": FIXED[0], "cache_write": FIXED[1], "cache_read": FIXED[2], "output": FIXED[3]},
        "priced_at": session_stats.priced_at(),  # "" while SESSION_STATS_PRICES is in use
        "why": ("systems.datalake true and cost.spend_table set" if org else
                "no cost.spend_table (or systems.datalake false) → local transcripts"),
    }


# ----------------------------------------------------------------------------- org: column mapping
# What a `DESCRIBE TABLE` column is usually called per role. Exact match (case-insensitive, `_` = ` `) scores
# 1.0; a column whose tokens contain every token of a vocabulary entry scores 0.8; else difflib ratio. A role
# is `ok` when exactly one column matches exactly, else when exactly one scores 0.8 — anything else is a `?`
# the user settles (the manifest's verify clause: "propose by name similarity and confirm the ambiguous ones").
# `cache_creation_input_tokens` contains the tokens of `input_tokens`, so an exact `input_tokens` must win.
COLUMN_VOCAB = {
    "date": ["date", "day", "usage_date", "spend_date", "activity_date", "dt", "event_date"],
    "email": ["email", "user_email", "user", "actor_email", "member_email"],
    "model": ["model", "model_name", "model_id"],
    "cost": ["cost", "cost_usd", "spend", "spend_usd", "amount", "billed_usd", "usd"],
    "input": ["input_tokens", "input", "prompt_tokens", "uncached_input_tokens", "tokens_in", "in_tokens"],
    "output": ["output_tokens", "output", "completion_tokens", "tokens_out", "out_tokens"],
    "cache_read": ["cache_read_tokens", "cache_read_input_tokens", "cache_read", "cached_tokens", "cached_input_tokens"],
    "cache_write": ["cache_write_tokens", "cache_creation_tokens", "cache_creation_input_tokens", "cache_write"],
}


def _describe_names(rows: list[dict]) -> list[str]:
    """Column names out of a DESCRIBE/INFORMATION_SCHEMA result of any vendor: the first key that looks like one."""
    out: list[str] = []
    for r in _lower_keys(rows):
        for k in ("name", "column_name", "column", "field", "col_name"):
            if r.get(k):
                out.append(str(r[k])); break
    return out


def propose_columns(names: list[str]) -> dict[str, dict]:
    import difflib
    def toks(s: str) -> set[str]:
        return set(re.split(r"[^a-z0-9]+", s.lower())) - {""}
    prop: dict[str, dict] = {}
    for role, vocab in COLUMN_VOCAB.items():
        scored = []
        for n in names:
            nl, nt = n.lower(), toks(n)
            best = 0.0
            for v in vocab:
                if nl == v or nl.replace(" ", "_") == v:
                    best = max(best, 1.0)
                elif toks(v) <= nt:
                    best = max(best, 0.8)
                else:
                    best = max(best, difflib.SequenceMatcher(None, nl, v).ratio() * 0.7)
            scored.append((round(best, 2), n))
        scored.sort(key=lambda x: (-x[0], x[1]))
        exact = [n for s, n in scored if s >= 1.0]
        strong = exact if len(exact) == 1 else ([n for s, n in scored if s >= 0.8] if not exact else exact)
        prop[role] = {"column": strong[0] if len(strong) == 1 else "", "score": "ok" if len(strong) == 1 else "?",
                      "alternatives": [f"{n} ({s})" for s, n in scored[:3] if s > 0]}
    # One column serves one role. Two roles that picked the same column (no plain input column, so `input` fell
    # back to `cache_read_input_tokens`, which `cache_read` also owns) are both demoted to `?` — the conflict
    # becomes the user's one question instead of billed input tokens silently being the cache-read tokens.
    owners: dict[str, list[str]] = {}
    for role, p in prop.items():
        if p["column"]:
            owners.setdefault(p["column"], []).append(role)
    for col, roles in owners.items():
        if len(roles) > 1:
            for role in roles:
                prop[role]["column"], prop[role]["score"] = "", "?"
                prop[role]["alternatives"].insert(0, f"{col} also claimed by {', '.join(r for r in roles if r != role)}")
    return prop


def cmd_propose_columns(a) -> int:
    with open(a.describe, encoding="utf-8") as fh:
        rows = json.load(fh)
    rows = rows if isinstance(rows, list) else rows.get("rows", [])
    if not all(isinstance(r, dict) for r in rows):
        print("DESCRIBE result rows are not objects (a connector that returns arrays) — re-save as row objects with a name/column_name field", file=sys.stderr)
        return 2
    names = _describe_names(rows)
    if not names:
        print("no column names in the DESCRIBE result (expected row objects with a name/column_name field)", file=sys.stderr)
        return 2
    prop = propose_columns(names)
    print("| role | column | score | alternatives |\n|---|---|---|---|")
    for role, p in prop.items():
        print(f"| {role} | {p['column'] or '<?>'} | {p['score']} | {', '.join(p['alternatives']) or '–'} |")
    mapping = {role: (p["column"] or "<?>") for role, p in prop.items()}
    open_ = [r for r, p in prop.items() if not p["column"]]
    print("\nkb.py config-set cost.columns '" + json.dumps(mapping) + "'")
    sys.stdout.flush()
    if open_:
        print(f"\n{len(open_)} role(s) ambiguous ({', '.join(open_)}) — confirm with the user in one question, fill the <?> slots, then run the line",
              file=sys.stderr)
        return 3
    print("\nevery role maps to exactly one column — run the line as printed", file=sys.stderr)
    return 0


# ----------------------------------------------------------------------------- org: SQL + ingest
def cmd_sql(a) -> int:
    if (rc := _check_since_until(a)) is not None:
        return rc
    m = resolve_mode()
    if m["mode"] != "org":
        print("not org mode: set cost.spend_table (kb.py config-set cost '{...}') and systems.datalake true", file=sys.stderr)
        return 2
    if m["missing"]:
        print("org mode needs these cost.* values (none has a default — column names and the row filter are "
              "this warehouse's, not the kit's): " + ", ".join(m["missing"]) +
              f"\n  columns: `kb.py discover cost.columns` (the DESCRIBE TABLE call) → save the rows as describe.json → "
              f"`cost_report.py propose-columns --describe describe.json` prints the mapping + the config-set line"
              f"\n  filters/email: kb.py config-set cost '{{...}}' (the predicate and the identity are the user's)",
              file=sys.stderr)
        return 2
    col = columns()
    ident = re.compile(r"^[A-Za-z_][\w$]*(\.[A-Za-z_][\w$]*)*$")
    bad = [f"{k}={v!r}" for k, v in {"spend_table": m["spend_table"], **{f"columns.{k}": v for k, v in col.items()}}.items() if not ident.match(v)]
    if bad:
        print("not a plain SQL identifier (letters, digits, _ $ . only; quoted identifiers are not supported): " + ", ".join(bad), file=sys.stderr)
        return 2
    email = m["email"].replace("'", "''")
    since = a.since or "2000-01-01"
    until = a.until or date.today().isoformat()
    flt = (m["filters"] or "").strip() or "TRUE"  # free SQL by design — the one value the operator writes as SQL
    where = f"({flt}) AND CAST({col['date']} AS DATE) BETWEEN '{since}' AND '{until}'"
    own = f"""-- own rows, daily × model (billed)
SELECT CAST({col['date']} AS DATE) AS d, {col['model']} AS model,
       SUM({col['cost']}) AS usd, SUM({col['input']}) AS inp, SUM({col['cache_read']}) AS cached,
       SUM({col['cache_write']}) AS cwrite, SUM({col['output']}) AS outp
FROM {m['spend_table']}
WHERE {where} AND LOWER({col['email']}) = LOWER('{email}')
GROUP BY 1, 2 ORDER BY 1, 2;"""
    control = f"""-- control: everyone else, daily aggregate — EVERY day, not just weekdays (see below) — no identities leave the warehouse.
-- Deliberately a plain date GROUP BY, not a week bucket: an engine's week-format function (ISO
-- year/week format elements in TO_CHAR, on some engines) can silently produce the same literal key for every row instead of
-- erroring, which collapses every week into one and passes a broken control through undetected. `ingest`
-- does the ISO-week bucketing itself, in Python, from this daily grain. Weekdays-only is filtered there too
-- (Python's own `date.isoweekday()`), not here — no engine-specific weekday function for this query to swap.
SELECT CAST({col['date']} AS DATE) AS d,
       COUNT(DISTINCT {col['email']}) AS users,
       SUM({col['cost']}) AS usd, SUM({col['input']}) AS inp, SUM({col['cache_read']}) AS cached,
       SUM({col['cache_write']}) AS cwrite, SUM({col['output']}) AS outp,
       SUM(CASE WHEN LOWER({col['model']}) LIKE '%sonnet%' OR LOWER({col['model']}) LIKE '%haiku%' THEN {col['output']} ELSE 0 END) AS cheap_outp
FROM {m['spend_table']}
WHERE {where} AND LOWER({col['email']}) <> LOWER('{email}')
GROUP BY 1 ORDER BY 1;"""
    print(own)
    print()
    print(control)
    return 0


def _lower_keys(rows: list) -> list[dict]:
    """Lower-case every row's keys; a row that is not an object (a null, a bare string) becomes {} so the
    caller's missing-column check skips and counts it."""
    return [{str(k).lower(): v for k, v in r.items()} if isinstance(r, dict) else {} for r in rows]


class StrictParseError(ValueError):
    """`_num`/`_day` could not parse a value a row claims is a number or a date. A ValueError subclass for a
    narrow reason: callers that only mean to skip a row with NO date/week column at all (e.g.
    `_control_week_key`'s `d`-is-blank case) check for that directly and never need to catch this; everywhere
    a value WAS present and failed to parse, this propagates up to `main()`, which turns it into one clean
    stderr line + exit 2 — never a silent 0.0 and never a traceback."""


def _parse_error(row: int | None, col: str | None, value, expected: str) -> StrictParseError:
    where = f"row {row}" if row is not None else "a row"
    which = f", column {col!r}" if col else ""
    return StrictParseError(f"{where}{which}: cannot parse {value!r} as {expected}")


# "$1,234.50", "1,234", "-$12.00 ", "12.5€" — a currency sign and/or thousands separators, explicitly accepted
# on top of whatever plain `float()` already parses; anything else that reaches here is a real parse failure.
_CURRENCY_RE = re.compile(r"^(?P<sign>[+-]?)(?:[$€£]\s*)?(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?:\s*[$€£])?$")


def _num(v, *, row: int | None = None, col: str | None = None) -> float:
    if v in (None, ""):
        return 0.0
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if not math.isfinite(v):
            raise _parse_error(row, col, v, "a finite number")
        return float(v)
    s = str(v).strip()
    try:
        f = float(s)
    except ValueError:
        pass
    else:
        if not math.isfinite(f):  # float() also reads "nan" / "inf" / "Infinity" — not an amount
            raise _parse_error(row, col, v, "a finite number")
        return f
    m = _CURRENCY_RE.match(s)
    if m:
        sign = -1.0 if m.group("sign") == "-" else 1.0
        return sign * float(m.group("num").replace(",", ""))
    raise _parse_error(row, col, v, "a number")


_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_FLAG_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _day(v, *, row: int | None = None, col: str | None = None) -> str:
    s = str(v)
    if not _DAY_RE.match(s):
        raise _parse_error(row, col, v, "a YYYY-MM-DD date")
    try:
        date.fromisoformat(s[:10])
    except ValueError:
        raise _parse_error(row, col, v, "a YYYY-MM-DD date") from None
    return s[:10]


def _check_since_until(a) -> int | None:
    """`--since`/`--until`, as real `YYYY-MM-DD` dates — one shared check so every subcommand that defines
    either flag fails the same way; a subcommand without one of the two (`getattr(..., None)`) just skips it.
    The shape is checked beside the calendar: `date.fromisoformat` alone also reads `20260901` and
    `2026-W36-1` on newer Pythons, and the value goes on into SQL text and string compares as typed.
    Returns 2 (the caller returns it straight on) on a bad value, else None."""
    for k in ("since", "until"):
        v = getattr(a, k, None)
        if not v:
            continue
        try:
            if not _FLAG_DAY_RE.fullmatch(v):
                raise ValueError(v)
            date.fromisoformat(v)
        except ValueError:
            print(f"--{k} wants YYYY-MM-DD, got {v!r}", file=sys.stderr)
            return 2
    return None


WK_RE = re.compile(r"^\d{4}-W\d{2}$")


def _control_week_key(r: dict, *, row: int | None = None) -> str | None:
    """A control row's ISO-week key: use `wk` verbatim when the row already carries one (an engine-specific
    week-bucketing query, e.g. ISO year-of-week and week functions), else compute it from `d` with Python's
    own `date.isocalendar()` (the portable `sql` daily control) — never trust a warehouse-formatted week
    string without checking its shape (see WK_RE below); `None` only when the row has NEITHER column — a
    genuinely dateless row, skipped and counted by the caller. A row that DOES carry a `d` but one that
    does not parse is not that case: `_day` raises StrictParseError, which is deliberately left to propagate
    (exit 2 naming this row), the same as every other malformed value in the file."""
    wk = str(r.get("wk") or "").strip()
    if wk:
        return wk
    d = str(r.get("d") or "").strip()
    if not d:
        return None
    return _iso_week(_day(d, row=row, col="d"))  # the one week-key definition `report` also uses


def cmd_ingest(a) -> int:
    """Query results are the warehouse's, not the kit's: a role the caller renamed, dropped, or a row a
    different shape entirely (a header row, a null) is skipped and counted, never a KeyError that
    discards every other row in the file."""
    with open(a.rows, encoding="utf-8") as fh:
        rows = _lower_keys(json.load(fh))
    daily = []
    skipped = 0
    for i, r in enumerate(rows, 1):
        if not r.get("d"):
            skipped += 1
            continue
        daily.append({"d": _day(r["d"], row=i, col="d"), "model": str(r.get("model") or ""),
                       "usd": _num(r.get("usd"), row=i, col="usd"), "inp": _num(r.get("inp"), row=i, col="inp"),
                       "cached": _num(r.get("cached"), row=i, col="cached"), "cwrite": _num(r.get("cwrite"), row=i, col="cwrite"),
                       "outp": _num(r.get("outp"), row=i, col="outp"), "billed": True})
    fsutil.atomic_write(a.out, json.dumps(daily, indent=0))
    msg = f"{len(daily)} daily rows → {a.out} ({min(r['d'] for r in daily)} .. {max(r['d'] for r in daily)})" if daily else "0 rows"
    print(msg + (f"; {skipped} row(s) skipped (no date column)" if skipped else ""))
    if a.control_rows:
        with open(a.control_rows, encoding="utf-8") as fh:
            crow = _lower_keys(json.load(fh))
        # A row may arrive daily (`d`, the portable `sql` control — bucketed into ISO weeks here) or already
        # weekly (`wk`, an engine-specific week query). Either way `users` is a per-row distinct-user count
        # that cannot be summed across days without double-counting a user active on more than one day in
        # the week, so the weekly `users` is the MAX of its daily values (a lower-bound estimate of the true
        # weekly distinct count — exact would need identities to leave the warehouse); `user_days` is exact,
        # since it is the sum of each row's own distinct-user count (one row's `users` IS that row's
        # distinct-user-day count when the row already spans no more than a single day).
        weekly: dict[str, dict] = {}
        cskipped = 0
        bad_wk: list[str] = []
        for i, r in enumerate(crow, 1):
            wk = _control_week_key(r, row=i)
            if not wk:
                cskipped += 1
                continue
            if not WK_RE.fullmatch(wk):
                bad_wk.append(wk)
                continue
            # Weekdays only: the SQL carries no weekday predicate of its own (no engine-specific function to
            # swap), so a row that arrived daily (its own `d`, not a pre-bucketed `wk`) is filtered here, the
            # same `_is_wday` test `report`'s buckets already use. A row that already arrived as `wk` (an
            # engine-specific weekly query the user wrote) has no single day left to check and stays as is.
            d_raw = str(r.get("d") or "").strip()
            if d_raw and not str(r.get("wk") or "").strip() and not _is_wday(_day(d_raw, row=i, col="d")):
                continue
            u = int(_num(r.get("users"), row=i, col="users"))
            acc = weekly.setdefault(wk, {"wk": wk, "users": 0, "user_days": 0, "usd": 0.0, "inp": 0.0,
                                          "cached": 0.0, "cwrite": 0.0, "outp": 0.0, "cheap_outp": 0.0})
            acc["users"] = max(acc["users"], u)
            acc["user_days"] += int(_num(r["user_days"], row=i, col="user_days")) if "user_days" in r else u
            for k in ("usd", "inp", "cached", "cwrite", "outp", "cheap_outp"):
                acc[k] += _num(r.get(k), row=i, col=k)
        if bad_wk:
            print("control row(s) with a week key that isn't YYYY-Wnn (a dialect's week-format function "
                  "didn't do what was expected — see the comment in `sql`'s control query): " +
                  ", ".join(sorted(set(bad_wk))[:5]), file=sys.stderr)
            return 2
        ctl = [weekly[k] for k in sorted(weekly)]
        fsutil.atomic_write(a.control_out, json.dumps(ctl, indent=0))
        print(f"{len(ctl)} control weeks → {a.control_out}" + (f"; {cskipped} row(s) skipped (no date/week column)" if cskipped else ""))
    return 0


# ----------------------------------------------------------------------------- private: transcripts (+ CSV)
def _iter_transcripts() -> list[str]:
    return transcripts.all_transcripts()


def _owner_zone() -> tuple[ZoneInfo, str]:
    """kit_profile.zone(): the owner's zone, or UTC for an unknown WORKSPACE_TZ — the Basis says which."""
    zone, note = profile.zone()
    return zone, (zone.key if not note else f"UTC (WORKSPACE_TZ {profile.tz()!r} is not a known zone)")


def _local_day(ts: str, zone: ZoneInfo) -> str:
    """UTC transcript timestamp → the owner's calendar day; a zone-less stamp is UTC; '' when unparsable."""
    if not ts:
        return ""
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return ts[:10]
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(zone).date().isoformat()


def _since_cutoff_ts(since: str | None) -> float | None:
    """`--since` day minus one day, as a UTC epoch floor — a file last written before this cannot hold a
    record on or after `since` in ANY timezone (one day of slack covers the owner's zone running ahead of
    or behind UTC); conservative on purpose, so a file is only ever skipped, never a record missed."""
    if not since:
        return None
    d = date.fromisoformat(since) - timedelta(days=1)
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()


def collect_private(since: str | None, until: str | None) -> tuple[list[dict], dict]:
    agg: dict[tuple[str, str], dict] = {}
    seen: set[str] = set()
    n_files = n_req = 0
    zone, zone_label = _owner_zone()
    cutoff = _since_cutoff_ts(since)
    for path in _iter_transcripts():
        if cutoff is not None:
            try:
                if os.path.getmtime(path) < cutoff:
                    continue  # too old to hold anything on/after --since: never opened, never counted
            except OSError:
                pass  # can't stat it — fall through and let usage_records's own OSError handling decide
        n_files += 1
        for o, m, u, _rid in transcripts.usage_records(path, seen):
            ts = _local_day(str(o.get("timestamp") or ""), zone)
            if not ts or (since and ts < since) or (until and ts > until):
                seen.discard(_rid)  # outside the window: not counted, and a later file may still carry it
                continue
            n_req += 1
            model = str(m.get("model") or "unknown")
            i, cw, cr, out = transcripts.tokens(u)
            k = (ts, model)
            row = agg.setdefault(k, {"d": ts, "model": model, "usd": 0.0, "inp": 0, "cached": 0, "cwrite": 0, "outp": 0, "billed": False})
            row["usd"] += session_stats._cost(u, model); row["inp"] += i; row["cached"] += cr; row["cwrite"] += cw; row["outp"] += out
    return sorted(agg.values(), key=lambda r: (r["d"], r["model"])), {"files": n_files, "requests": n_req, "day_boundary_tz": zone_label}


def read_csv(path: str) -> list[dict]:
    """Private-mode CSV: any header spelling in CSV_ALIASES; `cost` optional (estimated when absent)."""
    out = []
    with open(path, newline="", encoding="utf-8") as fh:
        rd = csv.DictReader(fh)
        keymap = {}
        for h in rd.fieldnames or []:
            norm = re.sub(r"[^a-z0-9]", "", h.lower())
            if norm in CSV_ALIASES:
                keymap[h] = CSV_ALIASES[norm]
        if "d" not in keymap.values():
            raise SystemExit(f"{path}: no date column recognised (accepted: {sorted(set(k for k, v in CSV_ALIASES.items() if v == 'd'))})")
        for i, r in enumerate(rd, 1):  # data rows, the header not counted
            if all(str(v or "").strip() == "" for v in r.values()):
                continue  # a fully blank row (a spreadsheet export's trailing artifact) carries nothing to parse
            row = {"d": "", "model": "unknown", "usd": None, "inp": 0.0, "cached": 0.0, "cwrite": 0.0, "outp": 0.0}
            for h, f in keymap.items():
                v = r.get(h)
                if f == "d":
                    row["d"] = _day(v, row=i, col=h)
                elif f == "model":
                    row["model"] = str(v or "csv")
                elif f == "usd":
                    row["usd"] = _num(v, row=i, col=h) if v not in (None, "") else None
                else:
                    row[f] = _num(v, row=i, col=h)
            if row["usd"] is None:
                p = session_stats.price_for(row["model"])  # a CSV row sums many requests: no prompt length to price by
                row["usd"] = (row["inp"] * p[0] + row["cwrite"] * p[1] + row["cached"] * p[2] + row["outp"] * p[3]) / 1e6
                row["billed"] = False
            else:
                row["billed"] = True
            out.append(row)
    return out


def cmd_collect_private(a) -> int:
    if (rc := _check_since_until(a)) is not None:
        return rc
    rows, stats = collect_private(a.since, a.until)
    src = {"transcripts": stats}
    if a.csv:
        csv_rows = read_csv(a.csv)
        if a.since or a.until:
            csv_rows = [r for r in csv_rows if (not a.since or r["d"] >= a.since) and (not a.until or r["d"] <= a.until)]
        # the CSV wins on days it covers (an export is closer to the bill than a transcript estimate)
        covered = {r["d"] for r in csv_rows}
        rows = [r for r in rows if r["d"] not in covered] + csv_rows
        rows.sort(key=lambda r: (r["d"], r["model"]))
        src["csv"] = {"path": a.csv, "rows": len(csv_rows), "days": len(covered),
                      "billed": all(r.get("billed") for r in csv_rows)}
    fsutil.atomic_write(a.out, json.dumps({"rows": rows, "source": src}, indent=0))
    span = f"{rows[0]['d']} .. {rows[-1]['d']}" if rows else "empty"
    print(f"{len(rows)} daily×model rows → {a.out} ({span}); {stats['requests']} API requests in {stats['files']} transcripts"
          + (f"; CSV {src['csv']['rows']} rows over {src['csv']['days']} days" if a.csv else ""))
    return 0


# ----------------------------------------------------------------------------- work units
# A `gh search`/`gh api` call that hits GitHub's primary or secondary rate limit fails outright (gh does not
# retry on its own); gh's stderr names it either with the phrase "rate limit" (primary: "API rate limit
# exceeded"; secondary: "secondary rate limit") or, on some gh versions, a bare "HTTP 429" status line. A
# plain 403 (SAML enforcement, a scope the token lacks, …) is not a rate limit and must run once and fail —
# and the digits "403"/"429" can appear anywhere in unrelated text (a repo name, a search query echoed back
# in a 422), so neither is matched as a bare number.
GH_RATE_LIMIT_RE = re.compile(r"rate limit|HTTP\s+429\b", re.IGNORECASE)
GH_RATE_LIMIT_ATTEMPTS = 4  # small and bounded: a scope/month that keeps failing should surface, not hang
GH_RETRY_DELAY_DEFAULT = 10.0  # doubled per wait: 10 + 20 + 40 s, past the one-minute window of the search limit


def _gh_retry_delay() -> float:
    """Base backoff (seconds) before retrying a rate-limited `gh` call; COST_REPORT_RETRY_DELAY overrides it
    — docs/env-vars.md § cost-report. Test-only: production runs on the default, tests set it near 0."""
    try:
        delay = float(os.environ.get("COST_REPORT_RETRY_DELAY", ""))
    except ValueError:
        return GH_RETRY_DELAY_DEFAULT
    return delay if math.isfinite(delay) and delay >= 0 else GH_RETRY_DELAY_DEFAULT


def _gh(args: list[str], *, context: str = "") -> str:
    """Run `gh`. A rate-limited call ("rate limit" or "HTTP 429" in stderr — never a bare 403) gets GH_RATE_LIMIT_ATTEMPTS tries
    total, the wait doubling from the base delay each time and announced on stderr (a silent minute looks
    like a hang). Any other failure (bad query, auth, timeout) is not retried. `context` names the
    scope/month/repo being fetched so the final error is specific, never a bare "gh failed"."""
    env = profile.gh_env(dict(os.environ))
    delay = _gh_retry_delay()
    r = None
    for attempt in range(1, GH_RATE_LIMIT_ATTEMPTS + 1):
        try:
            r = subprocess.run(["gh", *args], capture_output=True, text=True, env=env, timeout=60)
        except subprocess.TimeoutExpired:
            print(f"gh {' '.join(args[:3])} timed out after 60s" + (f" ({context})" if context else ""), file=sys.stderr)
            raise SystemExit(2)
        except OSError as e:  # gh not installed / not executable: the same skip path as a timeout, never a traceback
            raise SystemExit(f"gh not on PATH ({e.strerror or e})")
        if r.returncode == 0:
            return r.stdout
        if attempt < GH_RATE_LIMIT_ATTEMPTS and GH_RATE_LIMIT_RE.search(r.stderr or ""):
            wait = delay * 2 ** (attempt - 1)
            print(f"gh {' '.join(args[:3])} rate-limited" + (f" ({context})" if context else "") +
                  f" — waiting {wait:g}s, attempt {attempt} of {GH_RATE_LIMIT_ATTEMPTS}", file=sys.stderr)
            time.sleep(wait)
            continue
        break
    where = f" for {context}" if context else ""
    raise SystemExit(f"gh {' '.join(args[:3])} failed{where} ({r.returncode}): {r.stderr.strip()[:300]}")


def _default_since() -> str:
    """Earliest cost.phases start, else 365 days back — never all of history (the search cap is 1000 rows)."""
    starts = [str(p.get("start") or "") for p in (cfg().get("phases") or []) if isinstance(p, dict)]
    starts = [x for x in starts if x]
    return min(starts) if starts else (date.today() - timedelta(days=365)).isoformat()


def _months(since: str, until: str):
    """Yield (first, last) day pairs per calendar month covering since..until."""
    d0, d1 = date.fromisoformat(since), date.fromisoformat(until)
    cur = d0
    while cur <= d1:
        nxt = (cur.replace(day=1) + timedelta(days=32)).replace(day=1)
        yield cur.isoformat(), min(nxt - timedelta(days=1), d1).isoformat()
        cur = nxt


def _pr_row(repo: str, number: int, created_raw: str, closed_raw: str, state: str, merged: bool, zone: ZoneInfo) -> list:
    """One `work-prs` TSV row, GitHub's UTC `createdAt`/`closedAt` turned into the owner's calendar day —
    the same `zone` `collect_private` buckets transcript spend by, so a PR merged near local midnight lands
    on the day its spend does, not on whatever day UTC happened to be showing."""
    closed = _local_day(closed_raw, zone) if closed_raw and not closed_raw.startswith("0001") else ""  # gh emits year 0001 for "never"
    return [repo, number, _local_day(created_raw, zone), closed if merged else "", closed, state]


def cmd_work_prs(a) -> int:
    if (rc := _check_since_until(a)) is not None:
        return rc
    m = resolve_mode()
    login = m["github_login"]
    if not login:
        raise SystemExit("WORKSPACE_GITHUB_LOGIN is not set (`/plugin configure ai-baton` github_login or settings.local.json env) — needed for author:<login>")
    since, until = a.since or _default_since(), a.until or date.today().isoformat()
    zone, _zl = _owner_zone()
    scopes = []
    if m["github_org"]:
        scopes.append(f"org:{m['github_org']}")
    scopes += [f"repo:{r}" for r in m["extra_repos"]]
    if not scopes:
        raise SystemExit("neither github.org nor cost.extra_repos is set — nothing to search")
    seen = set()
    rows = []
    for scope in scopes:
        # gh search caps at 1000 rows per query and 30 calls/min: one query per scope × calendar month,
        # and a full page is an error, never a smaller count.
        for lo, hi in _months(since, until):
            q = f"author:{login} is:pr {scope} created:{lo}..{hi}"
            ctx = f"{scope} {lo}..{hi}"
            out = _gh(["search", "prs", *q.split(), "--limit", "1000", "--json", "repository,number,createdAt,closedAt,state,isDraft,url"], context=ctx)
            hits = json.loads(out or "[]")
            if len(hits) >= 1000:
                raise SystemExit(f"search cap hit for {scope} {lo}..{hi} (1000 rows) — PR counts would be truncated; "
                                 "narrow the scope (cost.extra_repos) or the window")
            merged_set: set[tuple[str, int]] = set()
            if any(r.get("state") == "closed" for r in hits):
                # older gh reports "closed" for merged PRs too: one is:merged search per scope-month settles it
                mout_ = _gh(["search", "prs", *q.split(), "is:merged", "--limit", "1000", "--json", "repository,number"], context=ctx)
                merged_set = {(r["repository"]["nameWithOwner"], r["number"]) for r in json.loads(mout_ or "[]")}
            for r in hits:
                if r.get("isDraft"):
                    continue  # a draft is not opened work yet — it cannot be merged without leaving draft first
                key = (r["repository"]["nameWithOwner"], r["number"])
                if key in seen:
                    continue
                seen.add(key)
                state = r.get("state", "")
                merged = state == "merged" or (state == "closed" and key in merged_set)  # a merged PR's closedAt is its merge time
                rows.append(_pr_row(key[0], r["number"], r["createdAt"], r.get("closedAt") or "", state, merged, zone))
    with open(a.out, "w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["repo", "number", "created", "merged", "closed", "state"])
        w.writerows(sorted(rows, key=lambda x: x[2]))
    print(f"{len(rows)} PRs → {a.out} (since {since})")
    return 0


def _ticket_row(repo: str, number: int, created_raw: str, closed_raw: str, labels: list[str], zone: ZoneInfo) -> list:
    """One `work-tickets` TSV row, same local-day conversion as `_pr_row` (and `collect_private`'s spend
    days) for GitHub's UTC `createdAt`/`closedAt`."""
    return [f"{repo}#{number}", _local_day(created_raw, zone), _local_day(closed_raw, zone), ",".join(labels), ""]


def cmd_work_tickets(a) -> int:
    if (rc := _check_since_until(a)) is not None:
        return rc
    kind = profile.get("tracker.kind", "none")
    if kind != "github":
        print(f"tracker.kind is {kind}: run the tracker query through its tool and save a TSV "
              "(key, created, resolved, type, parent) — reference/config.md § Tracker query has the shape", file=sys.stderr)
        return 2
    login = profile.identity("WORKSPACE_GITHUB_LOGIN")
    repos = profile.get("tracker.repos", []) or []
    if not login:
        raise SystemExit("WORKSPACE_GITHUB_LOGIN is not set (`/plugin configure ai-baton` github_login or settings.local.json env) — needed for assignee:<login>")
    if not repos:
        raise SystemExit("tracker.repos is empty — no repo to count closed issues in (a missing config is not 0 tickets)")
    since, until = a.since or _default_since(), a.until or date.today().isoformat()
    zone, _zl = _owner_zone()
    rows = []
    for repo in repos:
        out = _gh(["search", "issues", f"repo:{repo}", f"assignee:{login}", "is:issue", f"closed:{since}..{until}",
                   "--limit", "1000", "--json", "number,createdAt,closedAt,labels"], context=repo)
        hits = json.loads(out or "[]")
        if len(hits) >= 1000:
            raise SystemExit(f"search cap hit for {repo} (1000 rows) — ticket counts would be truncated; pass --since")
        for r in hits:
            rows.append(_ticket_row(repo, r["number"], r["createdAt"], r["closedAt"], [l["name"] for l in r.get("labels", [])], zone))
    with open(a.out, "w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["key", "created", "resolved", "type", "parent"])
        w.writerows(rows)
    print(f"{len(rows)} closed issues → {a.out}")
    return 0


# ----------------------------------------------------------------------------- report
def _is_wday(d: str) -> bool:
    return date.fromisoformat(d).isoweekday() <= 5


def _iso_week(d: str) -> str:
    y, w, _ = date.fromisoformat(d).isocalendar()
    return f"{y}-W{w:02d}"


def _model_unknown(model: str) -> bool:
    return str(model or "").strip().lower() in ("", "unknown", "csv")


def _cheap(model: str) -> bool:
    m = model.lower()
    return any(c in m for c in CHEAP)


def _haiku(model: str) -> bool:
    m = model.lower()
    return any(c in m for c in HAIKU)


class Bucket:
    def __init__(self, name: str, start: str, end: str):
        self.name, self.start, self.end = name, start, end
        self.usd = self.inp = self.cached = self.cwrite = self.outp = self.cheap_outp = self.haiku_outp = 0.0
        # weekday-only aggregates: every rate AND every ratio uses these, so the decomposition identity
        # $/wday = volume × habit × routing holds exactly; only the `usd` total column includes weekends
        self.wusd = self.winp = self.wcached = self.wcwrite = self.woutp = self.wcheap_outp = self.whaiku_outp = self.wunk_outp = 0.0
        self.days: set[str] = set(); self.wdays: set[str] = set()
        self.pr_open = self.pr_merged = self.tk_closed = 0
        self.repos: set[str] = set(); self.epics: set[str] = set()
        self.billed_rows = self.est_rows = 0

    def add(self, r: dict) -> None:
        self.usd += r["usd"]; self.inp += r["inp"]; self.cached += r["cached"]; self.cwrite += r["cwrite"]; self.outp += r["outp"]
        if _cheap(r["model"]):
            self.cheap_outp += r["outp"]
        if _haiku(r["model"]):
            self.haiku_outp += r["outp"]
        self.days.add(r["d"])
        if _is_wday(r["d"]):
            self.wdays.add(r["d"])
            self.wusd += r["usd"]; self.winp += r["inp"]; self.wcached += r["cached"]; self.wcwrite += r["cwrite"]; self.woutp += r["outp"]
            if _cheap(r["model"]):
                self.wcheap_outp += r["outp"]
            if _haiku(r["model"]):
                self.whaiku_outp += r["outp"]
            if _model_unknown(r["model"]):
                self.wunk_outp += r["outp"]
        if r.get("billed"):
            self.billed_rows += 1
        else:
            self.est_rows += 1

    def contains(self, d: str) -> bool:
        return self.start <= d <= self.end

    def metrics(self) -> dict:
        wd = len(self.wdays) or 0
        fixed = (self.winp * FIXED[0] + self.wcwrite * FIXED[1] + self.wcached * FIXED[2] + self.woutp * FIXED[3]) / 1e6
        mout = self.woutp / 1e6
        div = lambda a, b: (a / b) if b else None  # noqa: E731
        if self.billed_rows == 0 and self.est_rows == 0:
            basis = "no data"
        else:
            basis = "billed" if self.est_rows == 0 else ("estimated" if self.billed_rows == 0 else "mixed")
        return {
            "bucket": self.name, "start": self.start, "end": self.end, "days": len(self.days), "wdays": wd,
            "usd": round(self.usd, 2), "usd_per_wday": div(self.wusd, wd),
            "out_mtok": round(self.outp / 1e6, 3), "out_mtok_per_wday": div(mout, wd),
            "in_out": div(self.winp + self.wcwrite + self.wcached, self.woutp),
            "cached_per_out": div(self.wcached, self.woutp),
            "usd_per_mout": div(self.wusd, mout), "fixed_usd_per_mout": div(fixed, mout),
            # None (rendered –) when any weekday output has no model: unknown is not 0% cheap
            "cheap_share": None if self.wunk_outp else div(self.wcheap_outp, self.woutp),
            # the Haiku-only slice of the same denominator: the trial's keep/revert figure (#55)
            "haiku_share": None if self.wunk_outp else div(self.whaiku_outp, self.woutp),
            "unknown_model_outp": round(self.wunk_outp),
            "pr_open": self.pr_open, "pr_merged": self.pr_merged, "repos": len(self.repos), "tk_closed": self.tk_closed,
            "epics": sorted(self.epics),
            "usd_per_pr": div(self.usd, self.pr_open), "usd_per_tk": div(self.usd, self.tk_closed),
            "out_ktok_per_pr": div(self.outp / 1e3, self.pr_open),
            "cost_basis": basis,
        }


def load_daily(path: str) -> tuple[list[dict], dict]:
    with open(path, encoding="utf-8") as fh:
        o = json.load(fh)
    if isinstance(o, dict):
        return o.get("rows", []), o.get("source", {})
    return o, {}


def read_tsv(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def parse_phase(s: str) -> tuple[str, str, str]:
    m = re.fullmatch(r"([A-Za-z0-9_-]+)=(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})", s.strip())
    if not m:
        raise SystemExit(f"--phase wants NAME=YYYY-MM-DD..YYYY-MM-DD, got {s!r}")
    return m.group(1), m.group(2), m.group(3)


def decompose(b: dict, a: dict) -> dict | None:
    """$/wday change from bucket b (before) to a (after) = volume × habit × routing, log-additive."""
    need = ("usd_per_wday", "out_mtok_per_wday", "fixed_usd_per_mout", "usd_per_mout")
    if any(b.get(k) in (None, 0) or a.get(k) in (None, 0) for k in need):
        return None
    vol = a["out_mtok_per_wday"] / b["out_mtok_per_wday"]
    habit = a["fixed_usd_per_mout"] / b["fixed_usd_per_mout"]
    route = (a["usd_per_mout"] / a["fixed_usd_per_mout"]) / (b["usd_per_mout"] / b["fixed_usd_per_mout"])
    total = a["usd_per_wday"] / b["usd_per_wday"]
    lt = math.log(total)
    share = (lambda x: math.log(x) / lt if lt else None)
    avoided = a["out_mtok_per_wday"] * b["usd_per_mout"] - a["usd_per_wday"]
    return {"from": b["bucket"], "to": a["bucket"], "usd_per_wday_change": total - 1, "volume": vol - 1, "habit": habit - 1,
            "routing": route - 1, "share_volume": share(vol), "share_habit": share(habit), "share_routing": share(route),
            "avoided_usd_per_wday": avoided}


def pct(x) -> str:
    return "–" if x is None else f"{x * 100:+.0f}%"


def num(x, nd=0) -> str:
    if x is None:
        return "–"
    return f"{x:,.{nd}f}"


CLOSES_RE = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+([\w.-]+/[\w.-]+)?#(\d+)", re.I)
REVIEW_ROUND_STATES = ("CHANGES_REQUESTED", "COMMENTED")


def _in_window(ts: str | None, since: str | None, until: str | None) -> bool:
    """A UTC timestamp or date inside [since, until] by calendar day; an empty bound is open."""
    if not ts:
        return False
    d = str(ts)[:10]
    return (not since or d >= since) and (not until or d <= until)


# `gh pr list --json reviews` gives a review author a `login` only: GitHub-app reviewers come back as plain logins, with
# no `[bot]` suffix and no `is_bot`. These are the common ones; `--swarm-bot <login>` adds more.
SWARM_BOT_LOGINS = frozenset({"github-actions", "claude", "copilot", "copilot-pull-request-reviewer", "dependabot", "coderabbitai"})


def _is_bot(author: dict | None, bots: frozenset[str] = SWARM_BOT_LOGINS) -> bool:
    login = str((author or {}).get("login") or "")
    return (bool((author or {}).get("is_bot")) or login.endswith("[bot]") or login.startswith("app/")
            or login.lower() in bots)


def review_rounds(pr: dict, bots: frozenset[str] = SWARM_BOT_LOGINS) -> int:
    """Review rounds on a PR: the reviews in state CHANGES_REQUESTED or COMMENTED, left out those by the PR's own author
    and by bot accounts (`SWARM_BOT_LOGINS` plus `--swarm-bot`), counted as the distinct reviewed commits (`commit.oid`), so several comments on one commit are
    one round."""
    own = ((pr.get("author") or {}).get("login") or "").lower()
    commits = set()
    for r in pr.get("reviews") or []:
        who = ((r.get("author") or {}).get("login") or "").lower()
        if r.get("state") not in REVIEW_ROUND_STATES or _is_bot(r.get("author"), bots) or (own and who == own):
            continue
        commits.add((r.get("commit") or {}).get("oid") or "")
    return len(commits)


def _closes_row(key_repo: str, row: dict, led: dict) -> bool:
    """A `Closes` key names a ledger row: `<owner>/<repo>#n` must be the row's own repo (else the ledger's); a bare `#n` only
    counts for a row of the ledger's own repo or with none (the listed repo is the ledger's)."""
    mine, own = str(led.get("repo") or "").lower(), str(row.get("repo") or "").lower()
    return key_repo.lower() == (own or mine) if key_repo else own in ("", mine)


def swarm_pr_measures(led: dict, prs: list[dict] | None, since: str | None, until: str | None, bots: frozenset[str] = SWARM_BOT_LOGINS) -> dict | None:
    """Merged PRs and rework per ledger ticket, from `gh pr list --json number,body,mergedAt,reviews,author` output. A PR
    counts once per ticket it closes (the `Closes` key in its body, bare `#n` or the ticket row's own repo, else the ledger's). Rework is a merged
    PR with more than one review round (`review_rounds`). None when no PR list was supplied (the cells then print `–`)."""
    if prs is None:
        return None
    tickets, merged, rework = led["tickets"], {}, {}
    for pr in prs:
        if not _in_window(pr.get("mergedAt"), since, until):
            continue
        rounds = review_rounds(pr, bots)
        keys = {k for r, k in CLOSES_RE.findall(pr.get("body") or "") if k in tickets and _closes_row(r, tickets[k], led)}
        for key in keys:
            merged[key] = merged.get(key, 0) + 1
            if rounds > 1:
                rework[key] = rework.get(key, 0) + 1
    return {"merged": merged, "rework": rework}


def swarm_measures(led: dict, prs: list[dict] | None, since: str | None, until: str | None, bots: frozenset[str] = SWARM_BOT_LOGINS) -> dict:
    """The seven measures of one epic, from the ledger's log and decisions and from `gh`, never a worker's own claim:
    merged PRs, rework, stalls, re-plans, verifier fails, decisions asked and answered, spend against the cap."""
    def events(act: str) -> dict[str, int]:
        out: dict[str, int] = {}
        for e in led.get("log") or []:
            if e.get("act") == act and _in_window(e.get("at"), since, until):
                key = str(e.get("ticket") or "-")
                out[key] = out.get(key, 0) + 1
        return out
    decisions = led.get("decisions") or []
    gh = swarm_pr_measures(led, prs, since, until, bots)
    return {"merged_prs": None if gh is None else gh["merged"], "rework": None if gh is None else gh["rework"],
            "stalls": events("stall"), "replans": events("replan"), "verifier_fails": events("fail"),
            "decisions_asked": sum(_in_window(d.get("opened"), since, until) for d in decisions),
            "decisions_answered": sum(_in_window(d.get("closed"), since, until) for d in decisions)}


def swarm_epic(path: str, prs: list[dict] | None = None, since: str | None = None, until: str | None = None, bots: frozenset[str] = SWARM_BOT_LOGINS) -> dict:
    """One task ledger as the report's rows: the epic's spend against its cap, then one line per worker. A ledger holds
    only what `swarm_budget.py sweep` or `swarm.py progress --spent` wrote, so these figures are estimates. Raises on a
    file that is not a ledger."""
    led = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(led, dict) or led.get("schema") != swarm.SCHEMA or not isinstance(led.get("tickets"), dict):
        raise ValueError(f"not a schema {swarm.SCHEMA} ledger")
    budget, workers = swarm.budget_state(led), []
    for ticket, row in led["tickets"].items():
        caps = swarm_budget.row_caps(led, row)
        readings = list((row.get("spend") or {}).values())
        if not readings and (row["worker"].get("name") or row.get("spent")):
            readings = [{"worker": row["worker"].get("name"), "kind": row["worker"].get("kind"), "spent": row.get("spent") or 0}]
        workers += [{"ticket": ticket, "worker": r.get("worker"), "kind": r.get("kind"), "status": row["status"],
                     "spent": r.get("spent") or 0, "cap": caps["spend_usd"], "forks": r.get("forks"), "fork_cap": caps["forks"]}
                    for r in readings]
    return {"epic": led.get("key") or Path(path).stem, "spent": budget["spent"], "cap": budget["epic_usd"], "state": budget["state"],
            "over": len(budget["over"]), "workers": workers, "measures": swarm_measures(led, prs, since, until, bots)}


def swarm_ledgers(explicit: list[str] | None, prs_file: str | None = None, since: str | None = None, until: str | None = None, bots: frozenset[str] = SWARM_BOT_LOGINS) -> tuple[list[dict], str]:
    """The swarm section's epics and its Basis line. A file the user named must read, or the run exits 2 naming it. One found
    under the content root (`state/swarm/*.json`) that does not read is skipped, and the Basis says so. `prs_file` is a
    saved `gh pr list --json number,body,mergedAt,reviews` array; without it the gh-backed cells print `–`."""
    epics, skipped = [], []
    paths = explicit or sorted(glob.glob(os.path.join(glob.escape(str(profile.context_root() / "state" / "swarm")), "*.json")))
    fixed = None
    if prs_file:
        try:
            fixed = json.loads(Path(prs_file).read_text(encoding="utf-8"))
            if not isinstance(fixed, list):
                raise ValueError("not a JSON array")
        except (OSError, ValueError) as e:
            raise StrictParseError(f"--swarm-prs {prs_file}: {e}") from None
    for path in paths:
        try:
            epics.append(swarm_epic(path, fixed, since, until, bots))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            if explicit:
                raise StrictParseError(f"--swarm-ledger {path}: {e}") from None
            skipped.append(Path(path).name)
    window = f"{since or 'start'}..{until or 'now'}"
    basis = (f"{len(epics)} task ledger(s), list-price estimate, counted at each return and tick; measures from the ledger log and gh, window {window}" if epics else "no task ledger")
    return epics, basis + (f"; skipped, not a ledger: {', '.join(skipped)}" if skipped else "")


def _check_swarm_window(a) -> int | None:
    """`--swarm-since`/`--swarm-until` as real `YYYY-MM-DD` dates, and the window they give once the defaults fill in
    (until: `--until`, else today; since: 6 days before it) not inverted; 2 on a bad one, else None."""
    since, until = getattr(a, "swarm_since", None), getattr(a, "swarm_until", None)
    for k, v in (("swarm-since", since), ("swarm-until", until)):
        if v:
            try:
                if not _FLAG_DAY_RE.fullmatch(v):
                    raise ValueError(v)
                date.fromisoformat(v)
            except ValueError:
                print(f"--{k} wants YYYY-MM-DD, got {v!r}", file=sys.stderr)
                return 2
    until = until or getattr(a, "until", None) or date.today().isoformat()
    since = since or (date.fromisoformat(until) - timedelta(days=6)).isoformat()
    if since > until:
        print(f"the swarm window {since}..{until} is inverted (--swarm-since is after the end, --swarm-until or --until)", file=sys.stderr)
        return 2
    return None


def cmd_report(a) -> int:
    if (rc := _check_since_until(a)) is not None or (rc := _check_swarm_window(a)) is not None:
        return rc
    swarm_until = getattr(a, "swarm_until", None) or a.until or date.today().isoformat()
    swarm_since = getattr(a, "swarm_since", None) or (date.fromisoformat(swarm_until) - timedelta(days=6)).isoformat()
    swarm_epics, swarm_basis = swarm_ledgers(getattr(a, "swarm_ledger", None), getattr(a, "swarm_prs", None), swarm_since, swarm_until,
                                              SWARM_BOT_LOGINS | {b.lower() for b in getattr(a, "swarm_bot", None) or []})
    rows, source = load_daily(a.daily)
    if not rows:
        raise SystemExit("daily file has no rows")
    rows.sort(key=lambda r: r["d"])
    first, last = rows[0]["d"], rows[-1]["d"]
    if a.until and a.until < last:
        last = a.until
        rows = [r for r in rows if r["d"] <= last]
    mode = resolve_mode()
    # --- buckets
    buckets: list[Bucket] = []
    last_d = date.fromisoformat(last)
    r7s = (last_d - timedelta(days=6)).isoformat(); p7s = (last_d - timedelta(days=13)).isoformat(); p7e = (last_d - timedelta(days=7)).isoformat()
    if a.view in ("rolling7", "all"):
        buckets += [Bucket("prior-7d", p7s, p7e), Bucket("rolling-7d", r7s, last)]
    phases = [parse_phase(p) for p in (a.phase or [])] or [(str(p["name"]), str(p["start"]), str(p.get("end") or "")) for p in mode["phases"] if isinstance(p, dict) and p.get("name") and p.get("start")]
    # Checked only where phases are actually used: `rolling7` never builds a phase bucket, so a name that
    # would collide elsewhere is harmless there — reusing a reserved or week-shaped name is only a real
    # collision once it lands in the same `metrics` dict as `prior-7d`/`rolling-7d` or a `YYYY-Wnn` week.
    if a.view in ("phases", "all") and phases:
        names = {n for n, _, _ in phases}
        bad = sorted(names & RESERVED_BUCKET_NAMES) + sorted(n for n in names if WK_RE.fullmatch(n))
        if bad:
            print(f"phase name(s) {', '.join(bad)} collide with the reserved bucket names "
                  f"({', '.join(sorted(RESERVED_BUCKET_NAMES))}) or the weekly-bucket name shape (YYYY-Wnn)", file=sys.stderr)
            return 2
        buckets += [Bucket(n, s, e if e else last) for n, s, e in phases]
    if a.view in ("phases", "all") and not phases:
        buckets.append(Bucket("all", first, last))
    weeks: dict[str, Bucket] = {}
    for r in rows:
        for b in buckets:
            if b.contains(r["d"]):
                b.add(r)
        if a.view in ("weekly", "all"):
            wk = _iso_week(r["d"])
            if wk not in weeks:
                d0 = date.fromisoformat(r["d"]); mon = d0 - timedelta(days=d0.isoweekday() - 1)
                weeks[wk] = Bucket(wk, mon.isoformat(), min((mon + timedelta(days=6)).isoformat(), last))
            weeks[wk].add(r)
    allb = buckets + [weeks[k] for k in sorted(weeks)]
    # --- work overlay, capped at BOTH the first and the last spend day — a PR opened before the data starts
    # (or after it ends) inflates $/PR the same way in either direction, not only on the "after" side.
    prs = read_tsv(a.prs) if a.prs else []
    tks = read_tsv(a.tickets) if a.tickets else []
    for p in prs:
        c, mg = p.get("created", ""), p.get("merged", "")
        for b in allb:
            if c and first <= c <= last and b.contains(c):
                b.pr_open += 1; b.repos.add(p.get("repo", ""))
            if mg and first <= mg <= last and b.contains(mg):
                b.pr_merged += 1
    for t in tks:
        rs = t.get("resolved", "")
        if not rs or not first <= rs <= last or "epic" in [x.strip().lower() for x in str(t.get("type", "")).split(",")]:
            continue
        for b in allb:
            if b.contains(rs):
                b.tk_closed += 1
                if t.get("parent"):
                    b.epics.add(t["parent"])
    metrics = {b.name: b.metrics() for b in allb}
    # --- control
    control = []
    if a.control:
        with open(a.control, encoding="utf-8") as fh:
            control_rows = json.load(fh)
        for c in control_rows:
            ud = c.get("user_days") or 0; outp = c.get("outp") or 0
            fixed = (c["inp"] * FIXED[0] + c["cwrite"] * FIXED[1] + c["cached"] * FIXED[2] + outp * FIXED[3]) / 1e6
            control.append({"wk": c["wk"], "users": c.get("users"), "usd_per_user_day": c["usd"] / ud if ud else None,
                            "in_out": (c["inp"] + c["cwrite"] + c["cached"]) / outp if outp else None,
                            "usd_per_mout": c["usd"] / (outp / 1e6) if outp else None,
                            "fixed_usd_per_mout": fixed / (outp / 1e6) if outp else None,
                            "cheap_share": (c.get("cheap_outp") or 0) / outp if outp else None})
    # --- decompositions: rolling vs prior, then every ordered pair of NON-overlapping phases with >1 weekday
    #     (a 1-day changeover bucket such as X never takes part; overlapping phases like P0 ⊃ P0b are not compared)
    decomps = []
    if "prior-7d" in metrics and "rolling-7d" in metrics:
        d = decompose(metrics["prior-7d"], metrics["rolling-7d"]);  d and decomps.append(d)
    ph = sorted((metrics[n] for n, _, _ in phases if n in metrics and metrics[n]["wdays"] > 1), key=lambda x: (x["start"], x["end"]))
    for i, b_ in enumerate(ph):
        for a_ in ph[i + 1:]:
            if a_["start"] > b_["end"]:
                d = decompose(b_, a_);  d and decomps.append(d)
    # --- basis
    basis = {
        "mode": mode["mode"], "cost_basis": mode["cost_basis"], "spend_table": mode["spend_table"], "filters": mode["filters"],
        "source": source or None, "window": f"{first} .. {last}", "rates": "every rate and ratio is weekday-only (ISO 1–5): $/wday, Mout/wday, in/out, $/Mout, cheap%; only the $ total column includes weekends, so $/wday × volume × habit × routing is an exact identity",
        "fixed_prices_usd_per_mtok": mode["fixed_prices"], "priced_at": mode["priced_at"],
        "unpriced_models": session_stats.unpriced(r["model"] for r in rows if not r.get("billed") and not _model_unknown(r["model"])),
        "control": (f"{len(control)} weeks, anonymous aggregate per user-day" if control else "none"),
        "prs": (f"{len(prs)} PRs from GitHub search (author:{mode['github_login'] or '?'}), capped at {first}..{last}" if prs else "not supplied"),
        "tickets": (f"{len(tks)} tickets ({mode['tracker']}), closed by resolution date, capped at {first}..{last}" if tks else "not supplied"),
        "swarm": swarm_basis,
        "phases": [{"name": n, "start": s, "end": e} for n, s, e in phases] or "none (rolling 7 days vs the prior 7)",
        "skipped": ["lines changed as a denominator (never)", "per-epic billed cost (not attributable from billing)"]
                   + ([] if control else ["control (private mode has no peer table)"]),
        "names": "none — self-analysis; the control is an aggregate",
    }
    out = {"basis": basis, "buckets": [metrics[b.name] for b in buckets], "weeks": [metrics[k] for k in sorted(weeks)],
           "control": control, "decomposition": decomps, "swarm": swarm_epics}
    if a.json:
        fsutil.atomic_write(a.json, json.dumps(out, indent=1))
    md = render_md(out)
    if a.out:
        Path(a.out).write_text(md, encoding="utf-8")
        print(f"report → {a.out}" + (f", json → {a.json}" if a.json else ""))
    else:
        print(md)
    return 0


def render_md(o: dict) -> str:
    b = o["basis"]
    L = [f"# Claude Code cost report — {b['window']}", ""]
    L += ["## Basis", "", "| Factor | This run |", "|---|---|",
          f"| Mode | **{b['mode']}** |", f"| Cost | {b['cost_basis']}" + (f" from `{b['spend_table']}` ({b['filters']})" if b['spend_table'] else "") + " |",
          f"| Rates | {b['rates']} |",
          f"| Fixed price | in {b['fixed_prices_usd_per_mtok']['input']} · cache-write {b['fixed_prices_usd_per_mtok']['cache_write']} · cache-read {b['fixed_prices_usd_per_mtok']['cache_read']} · out {b['fixed_prices_usd_per_mtok']['output']} $/Mtok"
          + (f" (priced {b['priced_at']})" if b.get("priced_at") else "") + " |",
          *([f"| No price row | {', '.join(b['unpriced_models'])}: counted at the fixed price above |"] if b["unpriced_models"] else []),
          f"| Control | {b['control']} |", f"| PRs | {b['prs']} |", f"| Tickets | {b['tickets']} |", f"| Swarm | {b['swarm']} |",
          f"| Phases | {b['phases'] if isinstance(b['phases'], str) else ', '.join(p['name'] + ' ' + p['start'] + '..' + p['end'] for p in b['phases'])} |",
          f"| Skipped | {'; '.join(b['skipped'])} |", f"| Names | {b['names']} |", ""]
    hdr = "| Bucket | window | wdays | $ | $/wday | Mout/wday | in/out | $/Mout | fixed $/Mout | cheap% | haiku% | PRs open | merged | tk closed | $/PR | $/tk | basis |"
    sep = "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"
    row = lambda m: (f"| {m['bucket']} | {m['start']}..{m['end']} | {m['wdays']} | {num(m['usd'])} | {num(m['usd_per_wday'])} | "
                     f"{num(m['out_mtok_per_wday'], 2)} | {num(m['in_out'])} | {num(m['usd_per_mout'])} | {num(m['fixed_usd_per_mout'])} | "
                     f"{pct(m['cheap_share']).lstrip('+')} | {pct(m['haiku_share']).lstrip('+')} | {m['pr_open']} | {m['pr_merged']} | {m['tk_closed']} | {num(m['usd_per_pr'])} | {num(m['usd_per_tk'])} | {m['cost_basis']} |")  # noqa: E731
    foot = ("_`$` is the all-days total; every other column is weekday-only (ISO 1–5), so `$` ÷ output from this "
            "table does not reproduce `$/Mout`._")
    if o["buckets"]:
        L += ["## Buckets (rolling 7 days vs the prior 7, then phases)", "", hdr, sep] + [row(m) for m in o["buckets"]] + ["", foot, ""]
    if o["weeks"]:
        L += ["## Weekly overview", "", hdr, sep] + [row(m) for m in o["weeks"]] + ["", foot, ""]
        ep = [(m["bucket"], m["epics"]) for m in o["weeks"] if m["epics"]]
        if ep:
            L += ["Epics touched (closed tickets' parents): " + "; ".join(f"{w}: {', '.join(e)}" for w, e in ep), ""]
    if o["decomposition"]:
        L += ["## Decomposition of $/wday (cost = volume × habit × routing, log-additive shares)", "",
              "| From → to | Δ $/wday | volume (Mout/wday) | habit (fixed $/Mout) | routing (price ratio) | avoided $/wday |", "|---|---|---|---|---|---|"]
        L += [f"| {d['from']} → {d['to']} | {pct(d['usd_per_wday_change'])} | {pct(d['volume'])} | {pct(d['habit'])} | {pct(d['routing'])} | {num(d['avoided_usd_per_wday'])} |"
              for d in o["decomposition"]] + [""]
    if o["control"]:
        L += ["## Control (everyone else, weekdays, anonymous aggregate)", "", "| Week | peak daily users | $/user-day | in/out | $/Mout | fixed $/Mout | cheap% |", "|---|---|---|---|---|---|---|"]
        L += [f"| {c['wk']} | {c['users'] or '–'} | {num(c['usd_per_user_day'])} | {num(c['in_out'])} | {num(c['usd_per_mout'])} | {num(c['fixed_usd_per_mout'])} | {pct(c['cheap_share']).lstrip('+')} |"
              for c in o["control"]] + [""]
    if o["swarm"]:
        L += ["## Swarm (spend per epic and per worker, a list-price estimate, never a bill)", "",
              "| Epic | spent $ | cap $ | workers | over cap |", "|---|---|---|---|---|"]
        L += [f"| {e['epic']} | {num(e['spent'], 2)} | {num(e['cap'], 2)} | {len(e['workers'])} | {e['over'] + (e['state'] == 'over')} |" for e in o["swarm"]] + [""]
        L += ["### Swarm measures (the ledger and gh, never a worker's claim)", "",
              "| Epic | merged PRs | rework PRs | stalls | re-plans | verifier fails | decisions asked / answered | spend vs cap |", "|---|---|---|---|---|---|---|---|"]
        for e in o["swarm"]:
            m = e["measures"]
            tot = lambda d: "–" if d is None else str(sum(d.values()))
            spend = f"{num(e['spent'], 2)} / {num(e['cap'], 2)}" + (f" ({e['spent'] / e['cap']:.0%})" if e["cap"] else "")
            L.append(f"| {e['epic']} | {tot(m['merged_prs'])} | {tot(m['rework'])} | {tot(m['stalls'])} | {tot(m['replans'])} | "
                     f"{tot(m['verifier_fails'])} | {m['decisions_asked']} / {m['decisions_answered']} | {spend} |")
        L += ["", "_Merged PRs count once per ticket they close; rework is a merged PR with more than one review round (reviews in "
              "state CHANGES_REQUESTED or COMMENTED, not by the PR author or a bot, counted per reviewed commit); `–` means gh could not "
              "answer. Stalls, re-plans, verifier fails and decisions (asked / answered) are ledger events inside the window the Basis "
              "names; spend vs cap is the epic to date, not windowed._", ""]
        lines = [(e["epic"], w) for e in o["swarm"] for w in e["workers"]]
        if lines:
            L += ["| Epic | ticket | worker | kind | status | spent $ | cap $ | forks |", "|---|---|---|---|---|---|---|---|"]
            L += [f"| {epic} | {w['ticket']} | {w['worker'] or '–'} | {w['kind'] or '–'} | {w['status']} | {num(w['spent'], 2)} | {num(w['cap'], 2)} | "
                  f"{'–' if w['forks'] is None else w['forks']} / {'–' if w['fork_cap'] is None else w['fork_cap']} |" for epic, w in lines] + [""]
        L += ["_The epic's figure holds each orchestrator session, whose total already includes its subagent workers, so the worker lines do not sum to it._", ""]
    L += ["## Reading the metrics", "",
          "- **in/out** = (input + cache-write + cache-read) / output — prefix dragged per output token; the habit metric, lower is better.",
          "- **fixed $/Mout** reprices every token at one list price, so it moves only with habit, never with model routing.",
          "- **$/Mout** is billed (or estimated) $ per million output tokens — habit × routing.",
          "- **cheap%** = share of output tokens on Sonnet/Haiku — the routing signal.",
          "- **haiku%** = share of output tokens on Haiku alone (same weekday denominator) — a Sonnet→Haiku switch moves this, never cheap%.",
          "- **$/PR, $/ticket** are noisy under ~10 units; read them per phase, never on one week.",
          "- **avoided $/wday** = the after-period output priced at the before-period $/Mout, minus actual.", ""]
    return "\n".join(L)


def cmd_run(a) -> int:
    """The default report in one call (private mode): transcripts → PRs → tickets → the Basis-first report on stdout.
    The work units are optional, as in the SKILL: a source that cannot be reached is named on stderr and left out
    (the Basis says "not supplied"). Org mode needs the warehouse tool, which a script cannot call: it stops with 2."""
    if (rc := _check_since_until(a)) is not None:
        return rc
    if resolve_mode()["mode"] == "org":
        print("org mode: the spend rows come from the warehouse tool — follow SKILL.md § Default run "
              "(`cost_report.py sql`, then `ingest`); `run` covers private mode only", file=sys.stderr)
        return 2
    since = a.since or (date.today() - timedelta(weeks=10)).isoformat()
    if a.workdir:  # an explicit workdir is the caller's to keep; the default one is removed when the report is out
        return _run_in(a, since, Path(a.workdir))
    with tempfile.TemporaryDirectory(prefix="cost-report-") as tmp:
        return _run_in(a, since, Path(tmp))


def _run_in(a, since: str, work: Path) -> int:
    work.mkdir(parents=True, exist_ok=True)
    daily, prs, tickets = work / "daily.json", work / "prs.tsv", work / "tickets.tsv"
    # the collectors print "N rows → file" progress lines; stdout is the report alone (`make cost-report > report.md`)
    with contextlib.redirect_stdout(sys.stderr):
        rc = cmd_collect_private(argparse.Namespace(since=since, until=a.until, csv=a.csv, out=str(daily)))
    if rc:
        return rc
    sources: dict[str, str | None] = {}
    for name, fn, path in (("PRs", cmd_work_prs, prs), ("tickets", cmd_work_tickets, tickets)):
        try:
            with contextlib.redirect_stdout(sys.stderr):
                rc = fn(argparse.Namespace(since=since, until=a.until, out=str(path)))
        except SystemExit as e:
            # a bare SystemExit(2) (gh timeout) already printed its reason; its code is not a count
            print(f"{name} skipped: {e.code if isinstance(e.code, str) else 'see above'}", file=sys.stderr)
            rc = 1
        sources[name] = str(path) if rc == 0 else None
    return cmd_report(argparse.Namespace(daily=str(daily), control=None, prs=sources["PRs"], tickets=sources["tickets"],
                                         phase=None, view="all", until=a.until, out=None, json=None))


# ----------------------------------------------------------------------------- main
def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("mode")
    p = sub.add_parser("sql"); p.add_argument("--since"); p.add_argument("--until")
    p = sub.add_parser("propose-columns"); p.add_argument("--describe", required=True, help="DESCRIBE TABLE result as a JSON array of row objects")
    p = sub.add_parser("ingest"); p.add_argument("--rows", required=True); p.add_argument("--control-rows")
    p.add_argument("--out", default="daily.json"); p.add_argument("--control-out", default="control.json")
    p = sub.add_parser("collect-private"); p.add_argument("--since"); p.add_argument("--until"); p.add_argument("--csv"); p.add_argument("--out", default="daily.json")
    p = sub.add_parser("work-prs"); p.add_argument("--since"); p.add_argument("--until"); p.add_argument("--out", default="prs.tsv")
    p = sub.add_parser("work-tickets"); p.add_argument("--since"); p.add_argument("--until"); p.add_argument("--out", default="tickets.tsv")
    p = sub.add_parser("report"); p.add_argument("--daily", required=True); p.add_argument("--control"); p.add_argument("--prs"); p.add_argument("--tickets")
    p.add_argument("--phase", action="append", help="NAME=YYYY-MM-DD..YYYY-MM-DD (repeatable; default from cost.phases)")
    p.add_argument("--view", choices=["rolling7", "weekly", "phases", "all"], default="all"); p.add_argument("--until")
    p.add_argument("--swarm-ledger", action="append", help="a swarm's task ledger for the swarm section (repeatable; default: every ledger under the content root's state/swarm)")
    p.add_argument("--swarm-prs", help="a saved `gh pr list -R <owner/repo> --state merged --limit 200 --json number,body,mergedAt,reviews,author` array for the swarm measures (default: none, the gh-backed cells print `–`)")
    p.add_argument("--swarm-bot", action="append", metavar="LOGIN", help="a GitHub-app reviewer login to leave out of the rework count, beside the built-in ones (repeatable)")
    p.add_argument("--swarm-since", help="first day of the swarm measures' window (default: 6 days before --swarm-until)")
    p.add_argument("--swarm-until", help="last day of the window (default: --until, else today)")
    p.add_argument("--out"); p.add_argument("--json")
    p = sub.add_parser("run", help="private mode: collect-private, work-prs, work-tickets, report — the default run in one call")
    p.add_argument("--since", help="default: 10 weeks back"); p.add_argument("--until"); p.add_argument("--csv")
    p.add_argument("--workdir", help="where daily.json / prs.tsv / tickets.tsv land (default: a temp dir removed after the report)")
    a = ap.parse_args(argv)
    if a.cmd == "mode":
        print(json.dumps(resolve_mode(), indent=1)); return 0
    try:
        return {"sql": cmd_sql, "propose-columns": cmd_propose_columns, "ingest": cmd_ingest, "collect-private": cmd_collect_private, "work-prs": cmd_work_prs,
                "work-tickets": cmd_work_tickets, "report": cmd_report, "run": cmd_run}[a.cmd](a)
    except StrictParseError as e:
        # a row claimed a value was a number/date and it was not: one clean line, exit 2, never a traceback
        print(str(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
