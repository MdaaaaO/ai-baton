#!/usr/bin/env python3
"""session_stats.py — "stats for geeks" about ONE Claude Code session, from its transcript.

Reads the session's JSONL transcript (~/.claude/projects/<project>/<session-id>.jsonl — every
API request's `usage` block lives there) and derives cost + activity figures with no model
turn at all: turns, cached-prefix tokens, output tokens, peak/avg context, a rough list-price
spend, tool-call mix, compactions, subagents, and what the session did to the outside world
(PRs touched/opened, tickets touched/created/commented/transitioned, sign jobs enqueued,
Slack drafts/sends, pr-watch monitors armed). Ticket writes are counted from both tracker shapes: the
tracker MCP tools named in `tracker.mcp_tools` (create / comment / transition), and Bash commands for
GitHub issues — created: `gh issue create`, `gh api …/issues -X POST`; comments: `gh issue comment`,
`gh api …/issues/<n>/comments` (POST); transitions: `gh issue close|reopen`, `gh issue edit` with
`--add-label|--remove-label|--milestone|--remove-milestone`, `gh api …/issues/<n> -X PATCH`,
`gh api …/issues/<n>/labels` (POST/PUT/DELETE). A `gh api` body flag (`-f`/`-F`/`--field`/`--raw-field`/
`--input`) implies POST. Only a command at the start of a shell segment counts, not a `gh issue …` quoted
inside another command's text; a PR number through the issues endpoint counts too. The JSON key is `tracker`.

Used by session.py (registry `stats:` field on every register/touch/end, `## Session stats`
block + ledger row on `end`) and by heartbeat.sh (so a LIVE session's row carries current
figures). Also a CLI:

    session_stats.py [--session-id <uuid>] [--format line|block|json]

The session id defaults to $CLAUDE_CODE_SESSION_ID (set inside every Claude Code session and
inherited by the detached heartbeat). Missing id or transcript => exit 3, empty output; callers
treat that as "no stats", never as an error.

Spend is a LIST-PRICE ESTIMATE priced per API request by the model that served it, from the built-in table
(`MODEL_PRICES`: every model on the price page, as checked on `PRICED_AT`; Haiku 5.5 costs more on a prompt over 100,000
tokens). A cache write against the 1-hour TTL (`cache_creation.ephemeral_1h_input_tokens`) is billed at its own, higher
rate, not the 5-minute one. A model without a row counts at the default row (Opus 5.5) and is named in the block and in
`unpriced_models`. A workspace's own rows win: `cost.prices` in the env config (`models`, `default`, a `priced_at` date),
and SESSION_STATS_PRICES="in,cw,cr,out[,cw_1h]" over that `default`; a default row set either way also prices every
Opus, Fable and Mythos model. The 1h rate defaults to 2x the input price when a row has only 4 numbers. Subagents are
billed too: every Agent/fork child writes its own transcript under <project>/<session-id>/subagents/*.jsonl, and those
are summed into `subagents_cost` and `spend_total_usd_est` (main + subagents). Before 2026-09-22 the figure was
main-session only; subagents can cost more than the main session, so the total is the number to quote. Discounts/batch
are ignored.

Split hint: when the avg context over the last SESSION_STATS_SPLIT_WINDOW turns (default 20)
is >= SESSION_STATS_SPLIT_THRESHOLD tokens (default 150_000), `fmt_block`/`fmt_line` append one line
nudging a fresh session — a sustained fat prefix, not one busy turn. The window resets at every
auto-compact (a shrunk prefix starts counting from zero, not from stale pre-compaction turns). Silent
below a full window or below threshold. Stdlib only.
"""
from __future__ import annotations
import argparse
import functools
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime

import kit_profile as profile  # same dir — tracker regex, MCP tool names, tz default from the active profile
import transcripts  # same dir — the shared transcript reader (usage de-dup, subagent dirs)

# Transcript timestamps are UTC; the "Window" row is rendered in the owner's local
# zone so a session's stats block reads against their wall clock.
LOCAL_TZ, LOCAL_TZ_NOTE = profile.zone()  # UTC + a note on the Window row when WORKSPACE_TZ is unknown (one stderr line, in kit_profile)


# One definition of "session spend", quoted verbatim wherever a number is shown (SESSION_INDEX.md's
# footer, session-handoff, session-register): the row is the TOTAL (main + subagents) — what the
# ledger and cost-report already use; the per-session block breaks the two back out.
SPEND_BASIS = "TOTAL — main session + every subagent transcript, list-price estimate"

# List prices in $/Mtok, checked on PRICED_AT against https://platform.claude.com/docs/en/about-claude/pricing. A row reads
# input, cache write (5m TTL), cache read, output, cache write (1h TTL).
PRICED_AT = "2026-12-16"
DEFAULT_PRICES = (4.0, 5.0, 0.2, 20.0, 8.0)  # Opus 5.5; a model id without a row counts at it too
OLD_TEMPLATE_ROW = (15.0, 18.75, 1.5, 75.0, 30.0)  # `cost.prices.default` as the config template gave it until PRICED_AT
LONG_PROMPT = 100_000  # tokens; a request whose prompt is longer, cache reads and writes included, pays a model's second row
# (model-id substrings, prices[, prices over LONG_PROMPT]) — first match wins. An id ends with its version: `opus-5` is no row
# for a later opus-5-6, which `unpriced` then names, and `fable-5-2` none for a dated fable-5-20260601.
MODEL_PRICES = (
    ("fable-5-2|mythos-5-2", (8.0, 10.0, 0.2, 40.0, 16.0)),
    ("fable-5-1|mythos-5-1", (10.0, 12.5, 0.25, 50.0, 20.0)),
    ("fable-5|mythos-5", (10.0, 12.5, 1.0, 50.0, 20.0)),
    ("opus-5-5", DEFAULT_PRICES),
    ("opus-5|opus-4-8|opus-4-7|opus-4-6|opus-4-5", (5.0, 6.25, 0.5, 25.0, 10.0)),
    ("opus-4-1|opus-4-0|opus-4", (15.0, 18.75, 1.5, 75.0, 30.0)),
    ("sonnet-5-5", (2.0, 2.5, 0.1, 10.0, 4.0)),
    ("sonnet-5", (2.0, 2.5, 0.2, 10.0, 4.0)),
    ("sonnet-4-6|sonnet-4-5|sonnet-4-0|sonnet-4", (3.0, 3.75, 0.3, 15.0, 6.0)),
    ("haiku-5-5", (0.1, 0.125, 0.01, 0.5, 0.2), (0.5, 0.625, 0.05, 2.5, 1.0)),
    ("haiku-4-5", (1.0, 1.25, 0.1, 5.0, 2.0)),
)


def _rates(raw) -> tuple[float, float, float, float, float] | None:
    """`raw` as one price row — 4 or 5 numbers (a 4-number row gets the 1h cache-write rate at 2x input, the
    ratio of the built-in table) — else None."""
    if not isinstance(raw, (list, tuple)) or len(raw) not in (4, 5):
        return None
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0 for x in raw):
        return None
    p = tuple(float(x) for x in raw)
    return p if len(p) == 5 else p + (p[0] * 2,)  # type: ignore[return-value]


@functools.lru_cache(maxsize=1)
def config_prices() -> dict:
    """The env config's `cost.prices` (`kit_profile.get`): `{"priced_at": "YYYY-MM-DD", "default": [in, cw, cr, out[, cw_1h]],
    "models": {"<model-id substring>": [...]}}`. Absent or malformed parts are dropped (one stderr line per malformed
    row), so the built-in table above stays the fallback for anything the config does not price:
    `{"priced_at": str, "default": row | None, "models": [(substring, row), ...]}`. Memoised per process — a test
    that changes the config calls `config_prices.cache_clear()`."""
    raw = profile.get("cost.prices", {})
    raw = raw if isinstance(raw, dict) else {}
    default = _rates(raw.get("default"))
    if raw.get("default") is not None and default is None:
        print("session_stats: cost.prices.default is malformed (need 4 or 5 non-negative numbers) — dropped, the built-in table is in use",
              file=sys.stderr)
    if default == OLD_TEMPLATE_ROW:  # a copy of the old template, which priced every Opus, Fable and Mythos model like this
        print("session_stats: cost.prices is the old template's block: it counts every Opus, Fable and Mythos model at the retired "
              "Opus 4.1 price — remove it from the env config to use the built-in table", file=sys.stderr)
    models = []
    for k, v in (raw.get("models") if isinstance(raw.get("models"), dict) else {}).items():
        if not k:
            continue
        if (r := _rates(v)) is None:
            print(f"session_stats: cost.prices.models.{k} is malformed (need 4 or 5 non-negative numbers) — dropped", file=sys.stderr)
            continue
        models.append((str(k).lower(), r))
    return {"priced_at": str(raw.get("priced_at") or ""), "default": default, "models": models}


def _env_prices() -> tuple[float, float, float, float, float] | None:
    """`SESSION_STATS_PRICES` as one price row, None when unset or unusable."""
    raw = os.environ.get("SESSION_STATS_PRICES", "")
    if raw:
        try:
            p = tuple(float(x) for x in raw.split(","))
            if len(p) == 5:
                return p  # type: ignore[return-value]
            if len(p) == 4:
                return p + (p[0] * 2,)  # 1h cache-write rate not given: 2x input, same ratio as the default table
        except ValueError:
            pass
    return None


def priced_at() -> str:
    """The date the default row in use was last checked against the published list prices: the config's for its own row,
    `PRICED_AT` for the built-in one, `""` for an env override."""
    cfg = config_prices()
    return "" if _env_prices() else cfg["priced_at"] if cfg["default"] else PRICED_AT


def prices() -> tuple[float, float, float, float, float]:
    """The default row: `SESSION_STATS_PRICES` first, then `cost.prices.default`, then `DEFAULT_PRICES`."""
    return _env_prices() or config_prices()["default"] or DEFAULT_PRICES


SPLIT_THRESHOLD_DEFAULT = 150_000  # tokens: an avg prefix at/above this over the window is "fat"
SPLIT_WINDOW_DEFAULT = 20  # turns: require a full window before judging a trend, not one busy turn


def _positive_int(raw: str, default: int) -> int:
    """`raw` as a positive integer, else `default` — empty, not a number, zero and negative all fall back, so
    a typo never turns the hint always-on or the window empty. The callers read the environment themselves,
    with the name as a literal, so the env-var doc check can see the read."""
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def split_threshold() -> int:
    """`SESSION_STATS_SPLIT_THRESHOLD` (tokens), else `SPLIT_THRESHOLD_DEFAULT` — same override shape as `prices()`."""
    return _positive_int(os.environ.get("SESSION_STATS_SPLIT_THRESHOLD", ""), SPLIT_THRESHOLD_DEFAULT)


def split_window() -> int:
    """`SESSION_STATS_SPLIT_WINDOW` (turns), else `SPLIT_WINDOW_DEFAULT`."""
    return _positive_int(os.environ.get("SESSION_STATS_SPLIT_WINDOW", ""), SPLIT_WINDOW_DEFAULT)


def _row(model: str | None, prompt: int = 0) -> tuple[float, float, float, float, float] | None:
    """`model`'s price row for a request of `prompt` input tokens, None when it has none. The workspace's rows win over the
    built-in ones: `cost.prices.models`, then a default row it sets (env or config), always its price for Opus, Fable and Mythos."""
    m = (model or "").lower()
    own = _env_prices() or config_prices()["default"]
    for key, p in config_prices()["models"] + [(k, own) for k in ("opus", "fable", "mythos") if own]:
        if key in m:
            return p
    m = m.replace(".", "-")  # a gateway's spelling: anthropic/claude-opus-4.8
    for ids, p, *long in MODEL_PRICES:
        if re.search(rf"(?:{ids})(?!\w|-\d{{1,2}}\b)", m):
            return long[0] if long and prompt > LONG_PROMPT else p
    return None


def price_for(model: str | None, prompt: int = 0) -> tuple[float, float, float, float, float]:
    return _row(model, prompt) or prices()


def unpriced(models) -> list[str]:
    """The ids in `models` without a price row: they count at the default row, so a report names them. An empty id and
    `<synthetic>`, the harness's marker on a message no model wrote, are no model."""
    return sorted(m for m in set(models) if m and m != "<synthetic>" and _row(m) is None)


def _cost(u: dict, model: str | None) -> float:
    """Cache writes are split by TTL: `cache_creation.ephemeral_1h_input_tokens` costs the 1h rate,
    everything else in `cache_creation_input_tokens` costs the 5m rate — a transcript with no TTL
    breakdown (older format) prices its whole cache-write total at the 5m rate, as before."""
    p_in, p_cw, p_cr, p_out, p_cw1h = price_for(model, sum(transcripts.tokens(u)[:3]))
    cc = u.get("cache_creation") or {}
    if cc:
        cw_5m = cc.get("ephemeral_5m_input_tokens") or 0
        cw_1h = cc.get("ephemeral_1h_input_tokens") or 0
    else:
        cw_5m = u.get("cache_creation_input_tokens") or 0
        cw_1h = 0
    return ((u.get("input_tokens") or 0) * p_in + cw_5m * p_cw + cw_1h * p_cw1h
            + (u.get("cache_read_input_tokens") or 0) * p_cr + (u.get("output_tokens") or 0) * p_out) / 1e6


def collect_subagents(path: str) -> dict:
    """Sum usage over every subagent transcript of the session (deduped per API request, priced
    per model). Cheap: usage lines only, no tool-call parsing."""
    files = transcripts.subagent_files(path)
    seen: set[str] = set()
    tok = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}
    models: Counter = Counter()
    spend = 0.0
    turns = 0
    for fp in files:
        for _o, m, u, _rid in transcripts.usage_records(fp, seen):
            turns += 1
            i, cw, cr, out = transcripts.tokens(u)
            tok["input"] += i
            tok["cache_write"] += cw
            tok["cache_read"] += cr
            tok["output"] += out
            spend += _cost(u, m.get("model"))
            if m.get("model"):
                models[m["model"]] += 1
    return {"files": len(files), "turns": turns, "tokens": tok, "spend_usd_est": round(spend, 2), "models": dict(models)}


def find_transcript(session_id: str) -> str | None:
    return transcripts.find_transcript(session_id)


def _ts(s: str | None):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


# Ticket keys look different per tracker (Jira `KEY-123` vs GitHub `#123`); the env config's
# config carries the regex (one capture group). No regex → nothing counts as a ticket.
_NEVER = re.compile(r"(?!x)x")


@functools.lru_cache(maxsize=1)
def ticket_re() -> re.Pattern:
    """`tracker.key_regex`, compiled on first use — never at import: a bad regex in the store must not take every
    registry command (session-register / touch / end, the heartbeat) down with it. It is reported once on stderr and
    no ticket is counted; kit-verify names the bad regex too."""
    rx = profile.get("tracker.key_regex") or ""
    if not rx:
        return _NEVER
    try:
        if not isinstance(rx, str):  # config-set takes any JSON value: `true`, a number, a list
            raise re.error(f"not a string but {type(rx).__name__} {rx!r}")
        return re.compile(rx)
    except re.error as e:
        print(f"session_stats: tracker.key_regex invalid ({e}) — tickets are not counted until it is fixed "
              f"(`kb.py config-set tracker.key_regex …`)", file=sys.stderr)
        return _NEVER


def _ticket_key(k: str) -> tuple:
    """Natural sort for any tracker: `KEY-123` → ('KEY', 123); `456` / `#456` → ('', 456)."""
    m = re.match(r"^#?([A-Za-z]*)-?(\d+)$", k)
    return (m.group(1), int(m.group(2))) if m else (k, 0)
# MCP tool-name suffixes that count as tracker writes (create / comment / transition) — the Jira-shaped tools.
# The GitHub-shaped writes (`gh issue …`, `gh api …/issues…`) are Bash commands, counted by `ticket_writes`.
_T = profile.get("tracker.mcp_tools") or {}
TRACKER_CREATE, TRACKER_COMMENT, TRACKER_TRANSITION = (_T.get(k) or None for k in ("create", "comment", "transition"))
PR_RE = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
# One anchored regex for every `gh` write verb: `-X POST` variants, `gh pr` and `gh issue` writes.
# `(?<![\w-])` (not `^`/`[;&|]`) so it matches after `&&`, inside `$(...)`, after a line continuation
# or a tab/newline between subcommand and verb — anywhere `gh` starts a fresh word — while still
# refusing a false hit inside a longer word (e.g. "weigh pr create"). `pr_verb` names the PR verb so
# `prs_opened` (a PR actually *opened*) can share this one match instead of a second regex.
# `api\b[^;|&]*?-X` (not `api\s+(?:-X\s+)?`) so an endpoint or other flags between `api` and the
# method flag don't hide it — `gh api repos/o/r/issues -f title=x -X POST`, the form GitHub CLI's
# own docs use, not just `gh api -X POST <endpoint>` — while `;`/`|`/`&` and a newline (unless the line ends in `\`,
# a continuation) still stop the match at a
# real command boundary, so a POST in an unrelated command chained after a read-only `gh api` call
# isn't miscounted as its write.
GH_WRITE_RE = re.compile(
    r"(?<![\w-])gh\s+(?:api\b(?:[^;|&\n]|\\\n)*?-X\s+(?:POST|PATCH|PUT|DELETE)"
    r"|pr\s+(?P<pr_verb>create|merge|review|comment|edit|ready|close|reopen)"
    r"|issue\s+(?:create|comment|edit|close|reopen))\b"
)
# a real enqueue: `enqueue.sh <topic> /abs/worktree …` — not `cat enqueue.sh` or a mention in a comment
ENQUEUE_RE = re.compile(r"enqueue\.sh\s+[a-z0-9][A-Za-z0-9._-]*\s+[/$\"']")

# --- session-activity: what the session DID, derived from the same transcript, at flush time -------------
# Identifiers only (paths, PR/issue numbers, command verbs) — never the rest of a command or any tool
# result, so the leak scan never has a second surface to cover (#53). Each regex below anchors on the verb
# itself, the same `(?<![\w-])` guard GH_WRITE_RE uses, and captures a trailing number only where the verb
# always carries one (merge/comment/close take the item as an argument; create does not — a freshly created
# PR/ticket's number is not yet known from the command that made it, so it is reported without one).
ACTIVITY_LIMIT = 40  # at most this many output lines, headers included (Done #53)
# Segment-anchored (not `(?<![\w-])` like GH_WRITE_RE): `git` is common enough as plain text — "echo git
# commit" or a sentence mentioning it — that only a real command start should count. Matches right after
# `^`, `&&`, `;`, `||` or `|`, with an optional `-C <path>` between `git` and the verb, so `cd <dir> &&
# git commit …` and `git -C <dir> commit …` both count alongside the plain `git commit …` / `git push …`.
GIT_COMMIT_RE = re.compile(r"(?:^|&&|\|\||;|\|)\s*git(?:\s+-C\s+\S+)?\s+commit\b")
GIT_PUSH_RE = re.compile(r"(?:^|&&|\|\||;|\|)\s*git(?:\s+-C\s+\S+)?\s+push\b")
PR_CREATE_RE = re.compile(r"(?<![\w-])gh\s+pr\s+create\b")
PR_CREATE_API_RE = re.compile(r"(?<![\w-])gh\s+api\b(?:[^;|&\n]|\\\n)*?/pulls(?:[/?\s]|$)(?:[^;|&\n]|\\\n)*?-X\s+POST\b")
PR_MERGE_RE = re.compile(r"pr-merge\.sh\s+\S+\s+(\d+)")
PR_COMMENT_RE = re.compile(r"(?<![\w-])gh\s+pr\s+comment\s+(\d+)")
# Ticket-write shapes, ONE table feeding both the counters (`ticket_writes`) and the activity listing
# (`collect_activity`) so they cannot drift. `_GH` anchors on the start of a shell segment (`^`, `;`, `&`, `|`, `(`
# or a newline, optionally followed by `VAR=x` env prefixes), so a `gh issue ...` quoted inside another command's text
# (a commit message, a PR body) is not a write. `_REF` lets `-R o/r` / `--repo o/r` precede the issue number. A
# state change is a `close` / `reopen`, or an `edit` that moves a label or the milestone (the GitHub adapter's
# transitions); a backslash-newline continuation stays inside one command.
_GH = r"(?:^\s*|[;&|(\n]\s*)(?:\w+=\S*\s+)*gh\s+"
# `tracker_post.py post|edit <n>` (the checked tracker write, #795): the same segment anchor, an optional `python3`
_TP = r"(?:^\s*|[;&|(\n]\s*)(?:\w+=\S*\s+)*(?:python3?\s+(?:-\w+\s+)*)?\S*tracker_post\.py\s+"
TRACKER_POST_RE = re.compile(_TP + r"(?:post|edit)\b")
_REF = r"(?:\s+(?:-R|--repo)[\s=]+\S+)*"
_ARGS = r"(?:[^;|&\n]|\\\n)*?"
# (counter kind, activity label, regex with an optional `n` group for the issue number)
TICKET_SHAPES = tuple((kind, label, re.compile(rx)) for kind, label, rx in (
    ("created", "created", _GH + r"issue\s+create\b"),
    ("comment", "commented", _GH + r"issue\s+comment" + _REF + r"\s+(?P<n>\d+)"),
    ("transition", "closed", _GH + r"issue\s+close" + _REF + r"\s+(?P<n>\d+)"),
    ("transition", "reopened", _GH + r"issue\s+reopen" + _REF + r"\s+(?P<n>\d+)"),
    ("comment", "commented", _TP + r"post" + _REF + r"\s+#?(?P<n>\d+)"),
    ("transition", "edited", _TP + r"edit" + _REF + r"\s+#?(?P<n>\d+)" + _ARGS + r"--add-label\b"),
    ("transition", "edited", _GH + r"issue\s+edit" + _REF + r"(?:\s+(?P<n>\d+))?" + _ARGS
     + r"--(?:add-label|remove-label|milestone|remove-milestone)\b"),
))
_API_LABEL = {"created": "created", "comment": "commented", "transition": "updated"}
# `gh api` command segments, analysed in `_api_ticket_write` — the method is explicit (`-X`/`--method`) or implied
# POST by a body flag, and the endpoint decides which counter the call feeds.
API_CMD_RE = re.compile(_GH + r"api\b(?P<args>(?:[^;|&\n]|\\\n)*)")
_API_METHOD_RE = re.compile(r"(?:-X|--method)[\s=]+['\"]?([A-Za-z]+)")
_API_BODY_RE = re.compile(r"\s(?:-f|-F|--field|--raw-field|--input)\b")
_API_ISSUES_RE = re.compile(r"/issues(?:/(\d+))?(/comments|/labels\b[^\s'\"?]*)?['\"]?(?=\s|$|\?)")


def _api_ticket_write(segment: str) -> tuple[str, str | None] | None:
    """(`created` / `comment` / `transition`, issue number or None) for one `gh api` argument string, else None.
    Issue-collection POST = created; `/issues/<n>/comments` POST = comment; `/issues/<n>` PATCH = transition (state /
    labels / milestone); `/issues/<n>/labels` POST/PUT/DELETE = transition (labels moved)."""
    m = _API_METHOD_RE.search(segment)
    method = m.group(1).upper() if m else ("POST" if _API_BODY_RE.search(segment) else "GET")
    em = _API_ISSUES_RE.search(segment)
    if not em:
        return None
    num, sub = em.group(1), em.group(2)
    if method == "POST" and not num and not sub:
        return "created", None
    if method == "POST" and num and sub == "/comments":
        return "comment", num
    if method == "PATCH" and num and not sub:
        return "transition", num
    if method in ("POST", "PUT", "DELETE") and num and sub and sub.startswith("/labels"):
        return "transition", num
    return None


def ticket_events(cmd: str, tracker_post: bool = True) -> list[tuple[str, str]]:
    """(counter kind, activity line) for each ticket-write shape one Bash command contains — the single source
    `ticket_writes` (counters) and `collect_activity` (listing) both read, so they agree on every shape.
    `tracker_post=False` leaves out the `tracker_post.py post|edit` shapes: a call whose result was an error."""
    events: list[tuple[str, str]] = []
    for kind, label, rx in TICKET_SHAPES:
        if not tracker_post and rx.pattern.startswith(_TP):
            continue
        m = rx.search(cmd)
        if m:
            n = m.groupdict().get("n")
            events.append((kind, f"{label} #{n}" if n else label))
    for am in API_CMD_RE.finditer(cmd):
        hit = _api_ticket_write(am.group("args"))
        if hit:
            kind, n = hit
            events.append((kind, f"{_API_LABEL[kind]} #{n}" if n else _API_LABEL[kind]))
    return events


def ticket_writes(cmd: str, tracker_post: bool = True) -> set[str]:
    """Which ticket-counter kinds (`created`, `comment`, `transition`) one Bash command feeds — the GitHub-tracker
    shapes: `gh issue create|comment|close|reopen|edit --add-label|--remove-label|--milestone|--remove-milestone`
    and the `gh api …/issues…` forms. Only a command at the start of a shell segment counts, never a `gh issue …`
    quoted inside another command's text. A PR number through the issues endpoint counts too; the kit cannot tell
    them apart without a network call. A kind counts once per command however often it repeats, like every other
    per-call counter here."""
    return {kind for kind, _ in ticket_events(cmd, tracker_post)}


def tool_results(records) -> dict[str, bool]:
    """tool_use_id -> is_error, from the `tool_result` blocks of the user records (a call with no entry has no result)."""
    out: dict[str, bool] = {}
    for o in records:
        if o.get("type") != "user":
            continue
        c = (o.get("message") or {}).get("content")
        for b in c if isinstance(c, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id"):
                out[b["tool_use_id"]] = bool(b.get("is_error"))
    return out


def call_outcome(results: dict[str, bool], call_id, inp: dict) -> str:
    """`ok`, `failed` or `unconfirmed` for one Bash call. No result (a cut transcript) or a background run (its
    immediate result says nothing about the command) is `unconfirmed`, never a success or a failure."""
    if call_id not in results or inp.get("run_in_background"):
        return "unconfirmed"
    return "failed" if results[call_id] else "ok"


def _nearest_repo(path: str) -> tuple[str, str]:
    """(repo name, path relative to it) for a file path touched by a Write/Edit/NotebookEdit call — the
    nearest ancestor directory carrying a `.git` entry (a plain repo's directory, or a worktree's `.git`
    FILE), its basename standing in for the repo. No such ancestor (a scratch file, a path outside any
    checkout): ("?", the path as given) rather than guessing."""
    d = os.path.dirname(os.path.abspath(path))
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return os.path.basename(d) or d, os.path.relpath(os.path.abspath(path), d)
        parent = os.path.dirname(d)
        if parent == d:
            return "?", path
        d = parent


def collect_activity(path: str) -> list[dict]:
    """What the session did, one pass over the raw transcript records (`transcripts.records` — the same
    reader `session_retro.py` walks; no second parser). Returns an ordered list of non-empty groups
    ({"header", "count", "lines"}) in the fixed order files / commits+pushes / PRs / tickets / drafts /
    compactions — a header with no matching activity is simply absent (Done #53). A PR line is a hint, not a fact:
    `merged` / `created` need a call whose result is no error; an error reads `failed`, no result or a background
    run reads `unconfirmed`, and `gh pr view --json state` = MERGED decides whether a PR landed."""
    files: list[tuple[str, str]] = []
    seen_files: set[tuple[str, str]] = set()
    commits: list[str] = []
    prs: list[str] = []
    tickets: list[str] = []
    drafts = 0
    compactions: list[str] = []

    records = list(transcripts.records(path))
    results = tool_results(records)

    for o in records:
        if o.get("isCompactSummary"):
            ts = o.get("timestamp")
            compactions.append(profile.local_str(ts, LOCAL_TZ) if ts else "?")
            continue
        if o.get("type") != "assistant":
            continue
        for b in (o.get("message") or {}).get("content") or []:
            if not isinstance(b, dict) or b.get("type") != "tool_use":
                continue
            name = b.get("name", "")
            inp = b.get("input") or {}
            if name in ("Write", "Edit"):
                p = inp.get("file_path")
                if p:
                    key = _nearest_repo(p)
                    if key not in seen_files:
                        seen_files.add(key); files.append(key)
            elif name == "NotebookEdit":
                p = inp.get("notebook_path")
                if p:
                    key = _nearest_repo(p)
                    if key not in seen_files:
                        seen_files.add(key); files.append(key)
            elif name == "Bash":
                cmd = (inp.get("command") or "").strip()
                if GIT_COMMIT_RE.search(cmd):
                    commits.append("commit")
                elif GIT_PUSH_RE.search(cmd):
                    commits.append("push")
                # a create or a merge counts only when its result is there and no error: `merge failed` for an
                # error, `merge unconfirmed` for no result or a background run (the line is a hint; `gh pr view
                # --json state` decides). A `pr-merge.sh` launched through a `Monitor` call is not seen here.
                outcome = call_outcome(results, b.get("id"), inp)
                if PR_CREATE_RE.search(cmd) or PR_CREATE_API_RE.search(cmd):
                    prs.append("created" if outcome == "ok" else f"create {outcome}")
                m = PR_MERGE_RE.search(cmd)
                if m:
                    prs.append(f"merged #{m.group(1)}" if outcome == "ok" else f"merge {outcome} #{m.group(1)}")
                m = PR_COMMENT_RE.search(cmd)
                if m:
                    prs.append(f"commented #{m.group(1)}")
                tickets.extend(line for _, line in ticket_events(cmd, results.get(b.get("id")) is not True))
            elif name.endswith("slack_send_message_draft"):
                drafts += 1

    groups = []
    if files:
        groups.append({"header": "Files edited", "count": len(files), "lines": [f"{r}: {p}" for r, p in files]})
    if commits:
        groups.append({"header": "Commits & pushes", "count": len(commits), "lines": list(commits)})
    if prs:
        groups.append({"header": "PRs", "count": len(prs), "lines": list(prs)})
    if tickets:
        groups.append({"header": "Tickets", "count": len(tickets), "lines": list(tickets)})
    if drafts:
        groups.append({"header": "Drafts", "count": drafts, "lines": []})
    if compactions:
        groups.append({"header": "Compactions", "count": len(compactions), "lines": list(compactions)})
    return groups


def fmt_activity(groups: list[dict], limit: int = ACTIVITY_LIMIT) -> list[str]:
    """Render `collect_activity`'s groups as `header (count)` + `- line` bullets, at most `limit` lines
    total. Over the limit: the header counts stay exact (the true total), and bullet lines come off the
    largest group first, then the next-largest, and so on — each one cut short with one `… (+N)` line
    standing in for the rest it hides — until the total fits. A group already down to a single line (or
    with none) can't be trimmed further and is skipped, so `limit` only binds when enough bullets exist
    to cut; never a silent drop with no `(+N)` marker."""
    total = sum(1 + len(g["lines"]) for g in groups)
    over = total - limit
    if over > 0 and groups:
        order = sorted(range(len(groups)), key=lambda i: len(groups[i]["lines"]), reverse=True)
        for gi in order:
            if over <= 0:
                break
            lines = groups[gi]["lines"]
            n = len(lines)
            if n <= 1:
                continue
            keep = max(0, n - over - 1)
            hidden = n - keep
            if hidden <= 0:
                continue
            groups[gi] = {**groups[gi], "lines": lines[:keep] + [f"… (+{hidden})"]}
            over -= n - (keep + 1)
    out = []
    for g in groups:
        out.append(f"{g['header']} ({g['count']})")
        out.extend(f"- {ln}" for ln in g["lines"])
    return out


def activity_for(session_id: str | None) -> list[dict] | None:
    """`collect_activity` for this session's transcript (session_id, else $CLAUDE_CODE_SESSION_ID); None
    when no id or no transcript is found — the caller decides how to say so."""
    sid = session_id or os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if not sid:
        return None
    path = find_transcript(sid)
    if not path:
        return None
    try:
        return collect_activity(path)
    except OSError as e:
        print(f"session_stats: transcript {path} unreadable ({e}) — no activity this time", file=sys.stderr)
        return None


def no_transcript_line(session_id: str | None) -> str:
    sid = session_id or os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    return f"session-activity: no transcript for {sid or 'unknown'} — flush from memory"


def collect(path: str) -> dict:
    """One pass over the transcript for turns/tools/timestamps/usage: a streamed request's usage
    is written on several assistant lines under the same request id, and only the LAST of them
    carries the real `output_tokens` (an earlier chunk always undercounts it), so each new line for
    an already-seen request id backs out that request's previous (smaller) contribution to the
    running totals before adding its own — the running totals always reflect the latest line seen
    for every request, without a second read of the file (a second read would race a transcript
    that's still growing, e.g. heartbeat.sh reading a live session: a request appended between the
    two reads would have its tool_use counted from the second but its usage missing from the
    first)."""
    contrib: dict[str, tuple[int, int, int, int, int, float, int]] = {}  # rid -> (i, cw, cr, out, think, cost, ctx) last added to the running totals
    ctx_series: list[int] = []  # per-turn context size, in turn order, deduped like contrib (a streamed chunk overwrites in place)
    rid_pos: dict[str, int] = {}  # rid -> its index in ctx_series
    compact_at: int | None = None  # ctx_series index of the most recent compaction — the split-hint window never reaches past it
    n_turns = 0
    tok_in = tok_cw = tok_cr = tok_out = tok_think = 0
    peak_ctx = 0
    ctx_sum = 0
    tools: Counter = Counter()
    models: Counter = Counter()
    compactions = 0
    api_errors = 0
    prompts = 0
    first_ts = last_ts = None
    prs_touched: set[tuple[str, str]] = set()
    prs_opened = 0
    tickets: set[str] = set()
    tk_created = tk_comments = tk_transitions = 0
    sign_jobs = 0
    slack_drafts = slack_sends = 0
    monitors = 0
    gh_writes = 0
    subagents = 0
    spend = 0.0

    # `tracker_post.py post|edit` calls counted so far, by tool_use_id: (kinds only they fed, whether they fed gh_writes);
    # an error result that arrives in the next user record takes them back (one pass over the file, #133)
    tp_pending: dict[str, tuple[set[str], bool]] = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            t = o.get("type")
            ts = _ts(o.get("timestamp"))
            if ts:
                first_ts = first_ts or ts
                last_ts = ts
            if o.get("isCompactSummary"):
                compactions += 1
                compact_at = len(ctx_series)  # an auto-compact shrank the real prefix — turns before this stop counting toward the hint
            if o.get("isApiErrorMessage"):
                api_errors += 1
            if t == "pr-link":
                if o.get("prRepository") and o.get("prNumber"):
                    prs_touched.add((str(o["prRepository"]), str(o["prNumber"])))
                continue
            m = o.get("message") or {}
            if t == "user":
                c = m.get("content")
                text = c if isinstance(c, str) else " ".join(
                    b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"
                ) if isinstance(c, list) else ""
                has_result = isinstance(c, list) and any(
                    isinstance(b, dict) and b.get("type") == "tool_result" for b in c
                )
                for b in c if isinstance(c, list) else []:
                    if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error") and b.get("tool_use_id") in tp_pending:
                        kinds, gw_fed = tp_pending.pop(b["tool_use_id"])
                        tk_created -= "created" in kinds
                        tk_comments -= "comment" in kinds
                        tk_transitions -= "transition" in kinds
                        gh_writes -= gw_fed
                if text and not has_result and not o.get("isMeta") and not text.lstrip().startswith(("<", "[SYSTEM")):
                    prompts += 1
                continue
            if t != "assistant":
                continue
            rid = o.get("requestId") or m.get("id")
            u = m.get("usage") or {}
            if rid and u:
                i, cw, cr, out = transcripts.tokens(u)
                think = (u.get("output_tokens_details") or {}).get("thinking_tokens") or 0
                cost = _cost(u, m.get("model"))
                ctx = i + cw + cr
                if rid in contrib:
                    pi, pcw, pcr, pout, pthink, pcost, pctx = contrib[rid]
                    tok_in -= pi; tok_cw -= pcw; tok_cr -= pcr; tok_out -= pout
                    tok_think -= pthink; spend -= pcost; ctx_sum -= pctx
                else:
                    n_turns += 1
                    if m.get("model"):
                        models[m["model"]] += 1
                contrib[rid] = (i, cw, cr, out, think, cost, ctx)
                tok_in += i; tok_cw += cw; tok_cr += cr; tok_out += out
                tok_think += think; spend += cost
                ctx_sum += ctx
                peak_ctx = max(peak_ctx, ctx)
                if rid in rid_pos:
                    ctx_series[rid_pos[rid]] = ctx  # a later chunk of the same request replaces it, not a new turn
                else:
                    rid_pos[rid] = len(ctx_series)
                    ctx_series.append(ctx)
            for b in m.get("content") or []:
                if not isinstance(b, dict) or b.get("type") != "tool_use":
                    continue
                name = b.get("name", "?")
                tools[name] += 1
                inp = b.get("input") or {}
                blob = json.dumps(inp, ensure_ascii=False)
                for repo, num in PR_RE.findall(blob):
                    prs_touched.add((repo, num))
                tickets.update(ticket_re().findall(blob))
                if name == "Agent":
                    subagents += 1
                elif name == "Monitor":
                    if "pr-watch" in inp.get("command", ""):
                        monitors += 1
                elif name == "Bash":
                    cmd = inp.get("command", "")
                    if ENQUEUE_RE.search(cmd):
                        sign_jobs += 1
                    tw = ticket_writes(cmd)
                    tp_only = tw - ticket_writes(cmd, tracker_post=False)
                    tk_created += "created" in tw
                    tk_comments += "comment" in tw
                    tk_transitions += "transition" in tw
                    gw = GH_WRITE_RE.search(cmd)
                    tp_gw = not gw and bool(TRACKER_POST_RE.search(cmd))
                    if tp_gw:
                        gh_writes += 1
                    if (tp_only or tp_gw) and b.get("id"):
                        tp_pending[b["id"]] = (tp_only, tp_gw)
                    if gw:
                        gh_writes += 1
                        if gw.group("pr_verb") == "create":
                            prs_opened += 1
                elif TRACKER_CREATE and name.endswith(TRACKER_CREATE):
                    tk_created += 1
                elif TRACKER_COMMENT and name.endswith(TRACKER_COMMENT):
                    tk_comments += 1
                elif TRACKER_TRANSITION and name.endswith(TRACKER_TRANSITION):
                    tk_transitions += 1
                elif name.endswith("slack_send_message_draft"):
                    slack_drafts += 1
                elif name.endswith("slack_send_message"):
                    slack_sends += 1

    p_in, p_cw, p_cr, p_out, p_cw1h = prices()
    sub = collect_subagents(path)
    hours = ((last_ts - first_ts).total_seconds() / 3600.0) if first_ts and last_ts else 0.0
    window = split_window()
    post_compact = ctx_series[compact_at:] if compact_at is not None else ctx_series  # turns since the last auto-compact
    recent = post_compact[-window:] if post_compact else []
    return {
        "session_id": os.path.splitext(os.path.basename(path))[0],
        "transcript": path,
        "started": first_ts.strftime("%Y-%m-%dT%H:%M:%SZ") if first_ts else "",
        "last": last_ts.strftime("%Y-%m-%dT%H:%M:%SZ") if last_ts else "",
        "wall_hours": round(hours, 1),
        "turns": n_turns,
        "prompts": prompts,
        "tokens": {"input": tok_in, "cache_write": tok_cw, "cache_read": tok_cr,
                   "output": tok_out, "thinking": tok_think},
        "context": {"peak": peak_ctx, "avg": int(ctx_sum / n_turns) if n_turns else 0},
        # not nested in "context": a split hint needs the last-N-turns average, window and turn count
        # together, and "context" above is asserted as an exact 2-key dict elsewhere (test_collect)
        "recent_prefix": {"avg": int(sum(recent) / len(recent)) if recent else 0, "window": window,
                           "turns": len(post_compact), "threshold": split_threshold()},
        "spend_usd_est": round(spend, 2),
        "subagents_cost": sub,
        "spend_total_usd_est": round(spend + sub["spend_usd_est"], 2),
        "prices_per_mtok": {"input": p_in, "cache_write": p_cw, "cache_read": p_cr, "output": p_out, "cache_write_1h": p_cw1h},
        "compactions": compactions,
        "api_errors": api_errors,
        "models": dict(models),
        "unpriced_models": unpriced([*models, *sub["models"]]),
        "tool_calls": sum(tools.values()),
        "tools_top": [(n.replace("mcp__claude_ai_", ""), c) for n, c in tools.most_common(8)],
        "subagents": subagents,
        "monitors_armed": monitors,
        "prs_touched": sorted(prs_touched),
        "prs_opened": prs_opened,
        "gh_writes": gh_writes,
        "tickets_touched": sorted(tickets, key=_ticket_key),
        "tracker": {"created": tk_created, "comments": tk_comments, "transitions": tk_transitions},
        "sign_jobs": sign_jobs,
        "slack": {"drafts": slack_drafts, "sends": slack_sends},
    }


def _k(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1e6:.1f}M"
    if n >= 1_000:
        return f"{n / 1e3:.0f}k"
    return str(n)


def split_hint(s: dict) -> str | None:
    """A one-line nudge when the prefix has stayed fat over the last `split_window()` turns — the
    session's own context, not what it has spent. `None` below a full window of turns (a single busy
    turn should never trigger this, only a sustained prefix), below `split_threshold()`, or when `s`
    carries no usable `recent_prefix` (missing, not a dict, or zero turns)."""
    rp = s.get("recent_prefix")
    if not isinstance(rp, dict) or not rp.get("turns"):
        return None
    window, turns, avg, threshold = rp.get("window", 0), rp.get("turns", 0), rp.get("avg", 0), rp.get("threshold", 0)
    if turns < window or avg < threshold:
        return None
    return (f"split hint: avg prefix {_k(avg)} over the last {window} turns ≥ {_k(threshold)} — "
            f"consider a fresh session (WORKSPACE.md § Cost & context hygiene: one scope per session)")


def fmt_line(s: dict) -> str:
    """One registry-cell line (no `|`, no newlines)."""
    tk = s["tokens"]
    line = (f"{s['turns']} turns · {s['wall_hours']}h · ctx peak {_k(s['context']['peak'])} avg {_k(s['context']['avg'])} · "
            f"cache-read {_k(tk['cache_read'])} · out {_k(tk['output'])} · "
            f"~${s['spend_total_usd_est']:.0f} (main {s['spend_usd_est']:.0f} + {s['subagents_cost']['files']} subagents {s['subagents_cost']['spend_usd_est']:.0f}) · "
            f"{s['compactions']} compactions · {s['tool_calls']} tool calls · "
            f"{len(s['prs_touched'])} PRs ({s['prs_opened']} opened) · {len(s['tickets_touched'])} tickets "
            f"({s['tracker']['created']} created, {s['tracker']['comments']} comments, {s['tracker']['transitions']} transitions) · "
            f"{s['sign_jobs']} sign jobs · {s['slack']['drafts']} Slack drafts")
    hint = split_hint(s)
    return f"{line} · {hint}" if hint else line


def fmt_block(s: dict) -> str:
    """Markdown table for a session file / context doc."""
    tk, ctx, j, p, sub = s["tokens"], s["context"], s["tracker"], s["prices_per_mtok"], s["subagents_cost"]
    stk = sub["tokens"]
    sub_models = ", ".join(f"{m.replace('claude-', '')} {c}" for m, c in sorted(sub["models"].items(), key=lambda x: -x[1])) or "—"
    prs = ", ".join(f"{r.split('/')[-1]}#{n}" for r, n in s["prs_touched"]) or "—"
    tickets = ", ".join(s["tickets_touched"]) or "—"
    tools = ", ".join(f"{n} {c}" for n, c in s["tools_top"]) or "—"
    unpriced_note = (f"; no price row for {', '.join(s['unpriced_models'])}: counted at the default "
                     f"${p['input']}/{p['cache_write']}/{p['cache_read']}/{p['output']} per Mtok in/cache-write/cache-read/out") if s["unpriced_models"] else ""
    rows = [
        ("Window", f"{profile.local_str(s['started'], LOCAL_TZ)} → {profile.local_str(s['last'], LOCAL_TZ)} ({s['wall_hours']}h){LOCAL_TZ_NOTE}"),
        ("Turns / prompts", f"{s['turns']} API turns · {s['prompts']} user prompts · {s['compactions']} compactions · {s['api_errors']} API errors"),
        ("Context", f"peak {_k(ctx['peak'])} · avg prefix {_k(ctx['avg'])}"),
        ("Tokens", f"cache-read {_k(tk['cache_read'])} · cache-write {_k(tk['cache_write'])} · uncached in {_k(tk['input'])} · out {_k(tk['output'])} (thinking {_k(tk['thinking'])})"),
        ("Rough spend", f"~${s['spend_total_usd_est']:.2f} TOTAL = main ~${s['spend_usd_est']:.2f} + subagents ~${sub['spend_usd_est']:.2f} — list price per model{unpriced_note}"),
        ("Subagents", f"{sub['files']} transcripts · {sub['turns']} API turns · cache-read {_k(stk['cache_read'])} · cache-write {_k(stk['cache_write'])} · out {_k(stk['output'])} · models: {sub_models}"),
        ("Tool calls", f"{s['tool_calls']} — {tools}"),
        ("Delegation", f"{s['subagents']} Agent calls · {s['monitors_armed']} pr-watch Monitor arms (incl. 30-min re-arms)"),
        ("PRs", f"{len(s['prs_touched'])} referenced · {s['prs_opened']} `gh pr create` calls · {s['gh_writes']} GitHub writes: {prs}"),
        ("Tickets", f"{len(s['tickets_touched'])} referenced · {j['created']} created · {j['comments']} comments · {j['transitions']} transitions: {tickets}"),
        ("Hand-offs", f"{s['sign_jobs']} sign-queue jobs · {s['slack']['drafts']} Slack drafts · {s['slack']['sends']} Slack sends"),
    ]
    out = ["| Stat | Value |", "|---|---|"]
    out += [f"| {k} | {v.replace('|', '/')} |" for k, v in rows]
    hint = split_hint(s)
    if hint:
        out.append("")
        out.append(f"> {hint}")
    return "\n".join(out)


def stats_for(session_id: str | None) -> dict | None:
    sid = session_id or os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if not sid:
        return None
    path = find_transcript(sid)
    if not path:
        return None
    try:
        return collect(path)
    except OSError as e:  # not "0 turns": say why there are no stats, then report none
        print(f"session_stats: transcript {path} unreadable ({e}) — no stats this time", file=sys.stderr)
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session-id", default="")
    ap.add_argument("--format", choices=("line", "block", "json"), default="block")
    ap.add_argument("--activity", action="store_true",
                    help="print the grouped session-activity block (files/commits/PRs/tickets/drafts/compactions) instead of the stats block")
    a = ap.parse_args()
    if a.activity:
        groups = activity_for(a.session_id or None)
        if groups is None:
            print(no_transcript_line(a.session_id or None))
            return 0
        for line in fmt_activity(groups):
            print(line)
        return 0
    s = stats_for(a.session_id or None)
    if s is None:
        print("session_stats: no session id / transcript found (set CLAUDE_CODE_SESSION_ID or --session-id)", file=sys.stderr)
        return 3
    if a.format == "json":
        print(json.dumps(s, indent=2))
    elif a.format == "line":
        print(fmt_line(s))
    else:
        print(fmt_block(s))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
