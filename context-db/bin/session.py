#!/usr/bin/env python3
"""session.py — maintain a session's self-reported entry in the live session registry.

Each active Claude session that works on an epic/feature keeps ONE file at
`<content-root>/sessions/<name>.md` describing what it is doing right now. Every
session writes ONLY its own file, so there is no write contention between sessions
(unlike a single shared file that everyone rewrites). `gen_sessions.py` aggregates
them into `<content-root>/SESSION_INDEX.md` — the one place a session reads to see
who else is active and whether it must coordinate.

Subcommands (each regenerates SESSION_INDEX.md):
  register  create/update this session's entry (upsert; preserves the free-text body — `--note` fills only `## Notes`);
            stamps `session_id` with $CLAUDE_CODE_SESSION_ID when set, so a hook handed that id finds the row, and
            `registered` with the time a NEW or ended lane (re)starts — a re-register of a live one keeps it
            (`--successor-of <name>` also ends that predecessor's row as `superseded by <name>` when it is `active`,
            12h+ stale with its owner gone — stats and ledger row included — else leaves it and says why — and
            copies the open rows of its `asks.tsv` (user_asks.py) into this session's, ids kept, once it is ended)
  touch     refresh heartbeat + updated only — the <=12h keep-alive
  end       mark the session ended; writes the `## Session stats` block into the body and
            (with --next FILE) the `## Next session` hand-off prompt — omit --next when the session has
            nothing to hand over, and pass --next none to withdraw a prompt already on file — and
            appends one row to sessions/_ledger.md (the cross-session cost/activity ledger)
  stats     print this session's stats (block) without touching the registry
  rename    --from <old> --to <new>: move sessions/<old>.md to <new>.md, rewrite the `session:`
            frontmatter and the `# Session: <name>` title, re-record the scratch session name, and
            when a heartbeat was running for <old>, restart heartbeat.sh under the new name with the same
            focus (best-effort — a heartbeat outside a live session has nothing to attach to and is reported,
            not fatal); refuses when
            <new> already has an entry or does not follow the session naming convention.

Every subcommand also refreshes the `stats:` field (one line: turns, context, tokens, rough
spend, PRs/tickets/sign jobs/drafts — see session_stats.py) when the session's transcript is
discoverable via $CLAUDE_CODE_SESSION_ID / --session-id; `--no-stats` skips it. Stats are
derived from the transcript with zero model turns, so the live registry row is always current.

The content root is kit_profile.context_root() (CONTEXT_ROOT, which the Makefile sets
from CONTEXT, else docs/layout.md's "Content root" default). Empty CLI values are treated as "leave
unchanged" so the Makefile can pass every flag unconditionally. Stdlib only.
"""
from __future__ import annotations
import argparse
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kit_profile as profile  # noqa: E402  — same dir
import frontmatter  # noqa: E402  — the one frontmatter parser
from fsutil import atomic_write, locked  # noqa: E402  — same dir
import user_asks  # noqa: E402  — same dir: the open user actions a successor inherits

# Heartbeats are stored in UTC; rendered to the terminal/ledger in the owner's local
# zone so they're easy to eyeball against the wall clock.
LOCAL_TZ, _ = profile.zone()  # WORKSPACE_TZ from settings.local.json env, else the env config's tz_default; UTC (+ one stderr line) when unknown

CTX = str(profile.context_root())  # the one content-root resolver
SESS_DIR = os.path.join(CTX, "sessions")

# Frontmatter fields, in emit order.
FIELDS = ["session", "session_id", "ref", "status", "lane", "role", "state", "expires", "epic", "repos",
          "working_on", "confirmed", "responsibilities", "stats", "registered", "heartbeat", "updated"]
SWARM_ROLES = ("orchestrator", "worker", "verifier")  # docs/swarm.md § Lifecycle
LANE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SWARM_STATES = ("running", "blocked-on-human", "blocked-on-peer", "standby", "retired")  # docs/swarm.md § Lifecycle
STATS_HEADING = "## Session stats"
ACTIVITY_HEADING = "## What this session did"
NEXT_HEADING = "## Next session"
NOTES_HEADING = "## Notes"
OPEN_PRS_HEADING = "## Open PRs"
LEDGER = os.path.join(SESS_DIR, "_ledger.md")   # `_` prefix: gen_sessions.py skips it
LEDGER_HEADER = """# Session ledger — one row per ended session (stats for geeks)

> Appended by `session.py end`; figures come from each session's transcript via
> `session_stats.py` (list-price estimate per model; `~$` = total (main+subagents) since
> 2026-09-22 — earlier rows are main-session only).

| Ended | Session | Epic | Turns | Hours | Ctx peak | Cache-read | Out | ~$ | Compactions | PRs | Tickets | Sign jobs | Drafts |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
"""
# The `ledger` type (types/ledger.json) is a doc like any other — it needs the frontmatter `ctx validate` requires
# on a doc, even though the type declares no required fields of its own. A brand new ledger starts with this block;
# an existing one written before this fix gets it prepended once (idempotent: a ledger that already starts with
# `---` is left alone).
LEDGER_FRONTMATTER = "---\ntitle: Session ledger\ntype: ledger\ndomain: sessions\n---\n\n"

DEFAULT_BODY = """# Session: {name}

<!-- What this session is doing right now, what it OWNS, and what another session
     must coordinate with it on before touching the same epic / PR / worktree.
     Override this whenever your responsibilities change.
     The Open PRs section appears here as `none` once the file is touched: replace that `none` (ctx_str_replace)
     with your list, never add a second Open PRs heading. -->
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _cfg_number(key: str, default: float) -> float:
    """A numeric `swarm.*` key, else `default` (an absent, null, negative or non-numeric value reads as the default)."""
    v = profile.get(key, default)
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else default


def standby_hours() -> float:
    """`swarm.standby_hours` (default 24): how long a `standby` row may idle before the sweep retires it."""
    return _cfg_number("swarm.standby_hours", 24)


def _stamp(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_stamp(v) -> datetime | None:
    try:
        return datetime.strptime(str(v), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _age_seconds(v) -> float | None:
    t = _parse_stamp(v)
    return None if t is None else (datetime.now(timezone.utc) - t).total_seconds()


EXIT_DUPLICATE_REGISTER = 3  # `register` refused: a second process holds the row
DUP_REGISTER_SECONDS = 300  # a re-register under a new ref inside this window of the last heartbeat is a second process


# A session name is a file stem under sessions/ (#132): `--name ../INDEX` must not write outside it.
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


# The naming convention for a NEW registration (owner decision 2026-09-27): `<lane>-<topic>[-n]` — lower-case
# kebab-case, at least two parts, at most 32 characters; the lane is the repo or area, the topic what the session
# owns, `-2`/`-3` a successor on the same lane. Names registered before the convention keep working.
CONVENTION_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)+$")
CONVENTION_MAX = 32


def check_convention(name: str) -> None:
    if not CONVENTION_RE.match(name) or len(name) > CONVENTION_MAX:
        sys.exit(f"session.py: {name!r} does not follow the session naming convention `<lane>-<topic>[-n]` — lower-case "
                 f"kebab-case, at least two parts, at most {CONVENTION_MAX} characters (e.g. `kit-hardening`, "
                 f"`kit-216-changelog`, `kit-weekly-2`); a successor on the same lane adds -2, -3")


def check_no_private_value(name: str) -> None:
    """Refuse a NEW session name (a fresh registration, or a rename's target — never a re-register under a name
    already on file) that embeds this environment's own repo/project name or its tracker key shape: the name is
    public — it ends every PR body and PR comment the session posts (`kit_profile.py footer`) — and a lane like
    `key-123-topic` or `<private-repo>-hardening` is exactly the leak a later audit of `public-text-check`'s
    scope found the convention's own "no private project in it" line only asked for, never enforced. Silent (no store,
    or one that fails to load) rather than fatal: a session must still be able to register before `env-init` has
    run. Existing names are grandfathered — this only runs where the caller has already decided the name is
    NEW."""
    try:
        cfg = profile.load(strict=False)
    except SystemExit:
        return
    if not cfg:
        return
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import leak_shapes  # noqa: E402  — same dir
    tracker = cfg.get("tracker") or {}
    kr = str(tracker.get("key_regex") or "").strip()
    if kr:
        try:
            if re.search(kr, name, re.IGNORECASE):
                sys.exit(f"session.py: {name!r} contains this environment's tracker key shape — a session name is "
                         f"public (the PR footer, `kit_profile.py footer`); pick a name that doesn't embed a tracker key")
        except re.error:
            pass  # kit-verify's finding, not this check's problem
    values = set()
    for repo in tracker.get("repos") or []:
        repo = str(repo).strip()
        if repo:
            values.add(repo)
            values.add(repo.rsplit("/", 1)[-1])
    for dom in cfg.get("domains") or []:
        if dom and str(dom).strip() not in profile.CORE_DOMAINS:
            values.add(str(dom).strip())
    for v in values:
        if len(v) < 4 or v.lower() in leak_shapes.GENERIC or v.lower() in leak_shapes.COMMON_REPO_NAMES:
            continue
        if re.search(r"(?<![a-z0-9])" + re.escape(v.lower()) + r"(?![a-z0-9])", name.lower()):
            sys.exit(f"session.py: {name!r} embeds this environment's own repo/project name ({v!r}) — a session "
                     f"name is public (the PR footer, `kit_profile.py footer`); pick a name that doesn't name it")


def record_name(name: str) -> None:
    """Remember this session's registry name in its own scratch dir, so `kit_profile.py session-name` / `footer`
    can say which session wrote a PR or a comment. Per session (`CLAUDE_CODE_SESSION_ID` keys the scratch dir);
    a failure only costs the footer its session part, so it is reported, never fatal. Only a name that follows the
    convention is recorded: the footer is public, and a grandfathered name was never chosen to be (it gets the bare
    footer until the lane re-registers under a conforming name). Only the workspace's live store may write it: a
    register against a fixture or walkthrough store (`CONTEXT_ROOT` elsewhere) must not overwrite the real
    session's name (#551)."""
    if not CONVENTION_RE.match(name) or len(name) > CONVENTION_MAX:
        return
    if not profile.is_live_store():
        print(f"session.py: not recording the footer name — registering against {profile.context_root()}, "
              f"not the live store", file=sys.stderr)
        return
    try:
        (profile.scratch() / "session-name").write_text(name + "\n", encoding="utf-8")
    except (OSError, profile.ScratchError) as e:
        print(f"session.py: could not record the session name for the PR footer ({e})", file=sys.stderr)


def check_name(name: str) -> str:
    if not NAME_RE.match(name or "") or ".." in name:
        sys.exit(f"session.py: invalid session name {name!r} — letters, digits, '.', '_', '-'; "
                 f"starts with a letter or digit; at most 64 characters")
    return name


def path_for(name: str) -> str:
    path = os.path.join(SESS_DIR, f"{check_name(name)}.md")
    if os.path.dirname(os.path.realpath(path)) != os.path.realpath(SESS_DIR):
        sys.exit(f"session.py: {name!r} resolves outside sessions/")
    return path


def one_line(v) -> str:
    """A frontmatter value is one line: a newline in WORKING=/RESP= text would start a forged field."""
    return " ".join(str(v).split("\n")).replace("\r", " ").strip()


def _archived_candidates(name: str) -> list:
    """`(heartbeat, filename)` for each sessions/archive/ file that is really `name`'s doc, oldest first.

    The sweep suffixes a taken name with the ended date (`<name>-YYYYMMDD[-n].md`), so a reused session name may
    have several archived files: the caller takes the newest by heartbeat (`max(...)`), never an older lane's doc."""
    adir = os.path.join(SESS_DIR, "archive")
    pat = re.compile(rf"^{re.escape(name)}(-(\d{{8}}|undated)(-\d+)?)?\.md$")  # archive_path's suffixes
    cands = []
    for fn in (os.listdir(adir) if os.path.isdir(adir) else []):
        if pat.match(fn):
            meta, _ = read_doc(os.path.join(adir, fn))
            meta = meta or {}
            # Same fallback as gen_sessions.parse (a doc without the field is its stem — only the unsuffixed
            # file can match), so a lane that merely starts with this name is never picked.
            if (meta.get("session") or os.path.splitext(fn)[0]) == name:
                cands.append((meta.get("heartbeat", ""), fn))
    return sorted(cands)


def _archive_dir(name: str) -> str:
    """`sessions/archive/<stem>` for the newest archived lane of `name` (`archive_path` suffixes a taken name with
    `-YYYYMMDD`, and the lane's directory follows its file's stem); the bare name when no archived doc is found."""
    cands = _archived_candidates(name)
    stem = max(cands)[1][:-3] if cands else name
    return os.path.join(SESS_DIR, "archive", stem)


def restore_from_archive(name: str) -> str:
    """The live path — moved back from sessions/archive/<name>.md when the sweep (gen_sessions.py) took it.

    A crashed session is ended by heartbeat.sh without a next-session prompt and archived once the grace
    window passes; the resumed session's `session-end … NEXT=` / `session-touch` must still find it, so the
    archive window only ever affects the index, never the hand-off. The next regen re-sweeps it if it still
    qualifies (no prompt supplied), so nothing is kept alive by accident."""
    live = path_for(name)
    if os.path.exists(live):
        return live
    cands = _archived_candidates(name)
    if cands:
        adir = os.path.join(SESS_DIR, "archive")
        _, fn = max(cands)
        try:
            os.replace(os.path.join(adir, fn), live)
        except FileNotFoundError:
            return live  # heartbeat.sh and the resumed session restored it in the same second — live is back
        print(f"restored {name}.md from sessions/archive/{fn}")
        stem = fn[:-3]
        _move_session_dir(os.path.join(adir, stem), os.path.join(SESS_DIR, name))
        _drop_review_claims(name)  # a swept lane's review/watch claims are not revived; it re-claims with CLAIM=
    return live


def read_doc(path: str):
    """Return (meta_dict, body_str), or (None, None) if the file does not exist. Values come back BARE
    (frontmatter.unquote): `write_doc` quotes a value on the way out whenever it needs to (working_on /
    responsibilities free text often contains ': '), and a value round-tripped through read → write must not
    pick up a second layer of quotes each time."""
    if not os.path.exists(path):
        return None, None
    with open(path, encoding="utf-8") as f:
        text = f.read()
    parts = frontmatter.split(text)
    if parts is None:
        return {}, text
    fm, body = parts
    meta = {k: frontmatter.unquote(v) for k, v in frontmatter.parse_flat(fm).items()}
    return meta, body.lstrip("\n")


def quoted_value(v) -> str:
    """`one_line(v)`, double-quoted when the bare value would not be a valid YAML plain scalar
    (frontmatter.plain_scalar_problem — covers a `: `, a leading `#` or a ` #` anywhere, a leading indicator
    character) — every field here goes through this on write, so free text (working_on, responsibilities,
    e.g. "fix the PR review comments") that happens to mention an issue reference never produces a
    frontmatter block a real YAML parser refuses or truncates."""
    s = one_line(v)
    return frontmatter.quote(s) if s and frontmatter.plain_scalar_problem(s) else s


def write_doc(path: str, meta: dict, body: str) -> None:
    os.makedirs(SESS_DIR, exist_ok=True)
    lines = ["---"]
    for k in FIELDS:
        lines.append(f"{k}: {quoted_value(meta.get(k, ''))}")
    for k, v in meta.items():  # a key this version does not know (a newer kit, a hand-added note) survives the next touch
        if k not in FIELDS:
            lines.append(f"{k}: {quoted_value(v)}")
    lines.append("---")
    # atomic: the heartbeat and the session write the same file; a reader never sees a torn one
    atomic_write(path, "\n".join(lines) + "\n\n" + body.strip() + "\n")


def _stats(a):
    """(stats_dict|None) for this session; None when disabled or no transcript is found."""
    if getattr(a, "no_stats", False):
        return None
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import session_stats
    return session_stats.stats_for(getattr(a, "session_id", "") or None)


def _apply_stats(meta: dict, st) -> None:
    if st is not None:
        import session_stats
        meta["stats"] = session_stats.fmt_line(st)


def _replace_section(body: str, heading: str, content: str) -> str:
    """Replace (or append) a `## heading` section in the free-text body. Headings inside a fenced block (a pasted
    prompt that shows `## …`) are text, not sections: neither the heading nor the section end is matched there. Fences
    count only when they balance: stored free text with an odd number of ``` lines is read as before, fence-blind, so one
    stray fence can never hide the heading and turn a replace into a duplicate section.

    An empty `content` withdraws the section instead of leaving an empty one behind: an existing section is dropped
    entirely, and a missing one is left absent (a no-op) — used to clear a stored next-session prompt that has gone
    stale (`--next none`) rather than writing a blank one the reader would still trip over."""
    lines = body.rstrip("\n").split("\n")
    track = sum(1 for ln in lines if ln.lstrip().startswith("```")) % 2 == 0
    out, i, replaced, fence = [], 0, False, False
    while i < len(lines):
        if track and lines[i].lstrip().startswith("```"):
            fence = not fence
        if not fence and lines[i].strip() == heading:
            replaced = True
            if content:
                out += [heading, "", content, ""]
            i += 1
            inner = False
            while i < len(lines) and (inner or not lines[i].startswith("## ")):
                if track and lines[i].lstrip().startswith("```"):
                    inner = not inner
                i += 1
            continue
        out.append(lines[i]); i += 1
    if not replaced and content:
        out += ["", heading, "", content]
    return "\n".join(out).rstrip("\n") + "\n"


def _has_section(body: str, heading: str) -> bool:
    """Whether a `## heading` section exists in the free-text body — fence-blind, same rule as
    `_replace_section` (a heading quoted inside a pasted prompt's fenced block is text, not a section)."""
    lines = body.rstrip("\n").split("\n")
    track = sum(1 for ln in lines if ln.lstrip().startswith("```")) % 2 == 0
    fence = False
    for ln in lines:
        if track and ln.lstrip().startswith("```"):
            fence = not fence
        if not fence and ln.strip() == heading:
            return True
    return False


def _ensure_open_prs_heading(body: str) -> str:
    """Guarantee `## Open PRs` exists in the body — `none` when nothing is filled in — so
    session-register step 4 (a successor's re-arm step) can always find the heading and tell "no open
    PRs" apart from "this session never got to filling it in". Never touches an existing section: only
    a body with no `## Open PRs` heading at all gets one appended."""
    if _has_section(body, OPEN_PRS_HEADING):
        return body
    return _replace_section(body, OPEN_PRS_HEADING, "none")


def _is_stub(content: str) -> bool:
    """A section body that says nothing: blank, or the lone word `none` the scaffold writes."""
    return content.strip().lower() in ("", "none")


# Sections that hold the session's *current* state: of several duplicates the last one is the newest, so it wins.
LATEST_STATE_SECTIONS = (OPEN_PRS_HEADING, NEXT_HEADING)


def _merge_duplicate_sections(body: str) -> str:
    """Collapse repeated `## heading` sections into one, so a session file never carries two of the same name
    (the store's validator flags a duplicate heading). The first occurrence keeps its place; the contents are
    joined in order, a `none`-only (or blank) stub losing to any filled-in section and an identical repeat
    counting once. Nothing a session wrote is dropped, except in `LATEST_STATE_SECTIONS` (`## Open PRs`, `## Next
    session`): there the LAST non-empty duplicate wins in full (a bare `none` is content and beats an earlier stale
    list; a blank one falls back to the previous). A heading is matched on its stripped text, so an indented
    ` ## Open PRs` is the same heading, as in `_replace_section`. Fence handling matches `_replace_section`: a heading inside a
    balanced fenced block is text. A body with no duplicate is returned byte-for-byte unchanged, so this is safe to
    run on every write."""
    lines = body.rstrip("\n").split("\n")
    track = sum(1 for ln in lines if ln.lstrip().startswith("```")) % 2 == 0
    head, secs, fence = [], [], False   # secs: [heading, [content lines]]
    for ln in lines:
        if track and ln.lstrip().startswith("```"):
            fence = not fence
        if not fence and ln.strip().startswith("## "):
            secs.append([ln.strip(), []])
        elif secs:
            secs[-1][1].append(ln)
        else:
            head.append(ln)
    names = [h for h, _ in secs]
    if len(set(names)) == len(names):
        return body
    out, done = list(head), set()
    for h, _ in secs:
        if h in done:
            continue
        done.add(h)
        parts = ["\n".join(c).strip("\n") for hh, c in secs if hh == h]
        if h in LATEST_STATE_SECTIONS:
            content = next((x for x in reversed(parts) if x.strip()), "")
            out += [h, ""] + ([content, ""] if content else [])
            continue
        real = []
        for part in parts:
            if not _is_stub(part) and part not in real:
                real.append(part)
        content = "\n\n".join(real) if real else next((x for x in parts if x.strip()), "")
        out += [h, ""] + ([content, ""] if content else [])
    return "\n".join(out).rstrip("\n") + "\n"


def _normalize_body(body: str) -> str:
    """What every touch/end writes back: duplicate sections merged (existing files self-heal), then the
    `## Open PRs` heading guaranteed."""
    return _ensure_open_prs_heading(_merge_duplicate_sections(body))


def _ledger_append(meta: dict, st) -> None:
    import session_stats
    k = session_stats._k

    def g(*path, default=0):
        """A stats field by path, `default` when a producer (an older session_stats, a partial dict) left it out."""
        cur = st
        for part in path:
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    row = (f"| {profile.local_str(meta.get('heartbeat',''), LOCAL_TZ)} | `{meta.get('session','')}` | {meta.get('epic','') or '-'} | {g('turns')} | "
           f"{g('wall_hours', default=0.0)} | {k(g('context', 'peak'))} | {k(g('tokens', 'cache_read'))} | {k(g('tokens', 'output'))} | "
           f"{g('spend_total_usd_est', default=0.0):.0f} ({g('spend_usd_est', default=0.0):.0f}+{g('subagents_cost', 'spend_usd_est', default=0.0):.0f}) | "
           f"{g('compactions')} | {len(g('prs_touched', default=[]))} | {len(g('tickets_touched', default=[]))} | {g('sign_jobs')} | {g('slack', 'drafts')} |")
    with locked(LEDGER):  # two sessions ending at once must not interleave or both write the header/frontmatter
        if not os.path.exists(LEDGER):
            atomic_write(LEDGER, LEDGER_FRONTMATTER + LEDGER_HEADER + row + "\n")
            return
        with open(LEDGER, encoding="utf-8") as f:
            existing = f.read()
        if not existing.startswith("---"):  # a ledger from before this fix: give it frontmatter once
            atomic_write(LEDGER, LEDGER_FRONTMATTER + existing)
        with open(LEDGER, "a", encoding="utf-8") as f:
            f.write(row + "\n")


def _predecessor_open_prs(name: str) -> str:
    """The `predecessor <name> open PRs:` block a successor sees at registration (session-register step 4): the
    `## Open PRs` lines of the predecessor's file, read only (live file, else the archived one with the newest
    heartbeat — never restored). `none` is printed as is; a file without the heading is unknown, not empty."""
    live = path_for(name)
    cands = _archived_candidates(name)
    path = live if os.path.exists(live) else (os.path.join(SESS_DIR, "archive", cands[-1][1]) if cands else "")
    head = f"predecessor {name} open PRs:"
    tsv = _prs_tsv_rows(name)
    own = [ln for ln in tsv or [] if _row_role(ln) == "author"]
    other = [ln for ln in tsv or [] if _row_role(ln) != "author"]
    note = ""
    if other:  # `review`/`watch` claims (#784) are never watched: pr-watch would act unattended (update-branch) on a PR this lane does not own
        note = (f"\npredecessor {name} review/watch claims (not yours to watch or re-arm; re-claim with "
                f"CLAIM=<owner/repo#n>:review if you take the review over):\n" + "\n".join(other))
    # the machine-readable table `swarm.py render` keeps; the prose list is the fallback, also when the file holds no authored
    # row (claim rows only, or the header alone after a release: a `CLAIM=` made the file of a prose-only lane)
    if own:
        return head + " (prs.tsv)\n" + ("\n".join(own) or "none") + note
    if not path:
        return f"{head}\nunknown (no session file for {name} — check `gh pr list --author @me`)" + note
    _, body = read_doc(path)
    lines = (body or "").rstrip("\n").split("\n")
    for i, ln in enumerate(lines):
        if ln.strip() == OPEN_PRS_HEADING:
            sec = []
            for nxt in lines[i + 1:]:
                if nxt.startswith("## "):
                    break
                sec.append(nxt.rstrip())
            return head + "\n" + ("\n".join(x for x in sec if x.strip()) or "none") + note
    return f"{head}\nunknown (no {OPEN_PRS_HEADING} heading — check `gh pr list --author @me`)" + note


def _predecessor_user_asks(pred: str, name: str) -> str:
    """The `predecessor <pred> open user actions:` block a successor sees at registration, after copying them:
    the open rows of the predecessor's `asks.tsv` (live dir, else the archived one) go into `sessions/<name>/asks.tsv`
    with their ids, only when the predecessor's row is `ended` (a predecessor still writing would leave two copies),
    and a row the successor already holds is not copied twice. Closed rows stay in the predecessor's file. Prints the
    table of what the successor now holds open, or `none`; an unreadable file is said, never read as no item."""
    head = f"predecessor {pred} open user actions (asks.tsv):"
    rows = None
    for d in (os.path.join(SESS_DIR, pred), _archive_dir(pred)):
        f = os.path.join(d, user_asks.FILE)
        if os.path.isfile(f):
            try:
                rows = user_asks.read_file(f)
            except (OSError, UnicodeDecodeError, user_asks.Fail) as e:
                return f"{head}\nunreadable ({type(e).__name__}) — read sessions/{pred}/{user_asks.FILE} yourself"
            break
    pending = [r for r in rows or [] if user_asks.is_open(r)]
    if not pending:
        return head + "\nnone"
    live = path_for(pred)
    cands = _archived_candidates(pred)
    doc = live if os.path.exists(live) else (os.path.join(SESS_DIR, "archive", cands[-1][1]) if cands else "")
    meta = read_doc(doc)[0] if doc else None
    if (meta or {}).get("status") != "ended":
        return (f"{head} not copied: {pred} is not ended (copy them once it is: register again with --successor-of)\n"
                + user_asks.render_table(user_asks.ordered(pending)).rstrip("\n"))
    try:
        new = user_asks.carry(pending, name, SESS_DIR)
        mine = [r for r in user_asks.read(name, SESS_DIR) if user_asks.is_open(r)]
    except (OSError, UnicodeDecodeError, user_asks.Fail) as e:
        return f"{head} not copied ({type(e).__name__}: {e})\n" + user_asks.render_table(user_asks.ordered(pending)).rstrip("\n")
    return (f"{head} {len(new)} copied to sessions/{name}/{user_asks.FILE}, ids kept\n"
            + user_asks.render_table(user_asks.ordered(mine)).rstrip("\n"))


def _row_role(line: str) -> str:
    """The `role` of one `prs.tsv` data row: its sixth column, `author` when absent or empty (a five-column row)."""
    c = line.rstrip("\r").split("\t")
    return (c[5].strip() if len(c) >= 6 else "") or "author"


def _drop_review_claims(name: str) -> None:
    """Remove the `review`/`watch` rows of `sessions/<name>/prs.tsv` (a restored swept lane holds none of them)."""
    f = os.path.join(SESS_DIR, name, "prs.tsv")
    if not os.path.isfile(f):
        return
    with locked(f):  # the lock `write_claims` and `swarm.py render` take on the same file
        try:
            with open(f, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except (OSError, UnicodeDecodeError):
            return
        kept = [ln for ln in lines if ln.startswith("repo\t") or not ln.strip() or _row_role(ln) == "author"]
        if kept != lines:
            atomic_write(f, "".join(ln + "\n" for ln in kept))
    if kept != lines:
        print(f"dropped {len(lines) - len(kept)} review/watch claim row(s) of the restored {name} (re-claim with CLAIM=)")


def _prs_tsv_rows(name: str):
    """The data rows of `sessions/<name>/prs.tsv` (`repo<TAB>pr<TAB>head7<TAB>state<TAB>ticket[<TAB>role]`, as `swarm.py render` writes
    it; a `--claim` row adds the sixth column), live dir else the archived one; `None` when there is no such file."""
    for d in (os.path.join(SESS_DIR, name), _archive_dir(name)):
        f = os.path.join(d, "prs.tsv")
        if os.path.isfile(f):
            try:
                with open(f, encoding="utf-8") as fh:
                    lines = [ln.rstrip("\n") for ln in fh if ln.strip()]
            except OSError:
                return None
            return [ln for ln in lines if not ln.startswith("repo\t")]
    return None


def _ledgers():
    """Every swarm task ledger under `state/swarm/`, read as plain JSON (an unreadable file is skipped)."""
    for f in sorted(glob.glob(os.path.join(CTX, "state", "swarm", "*.json"))):
        try:
            with open(f, encoding="utf-8") as fh:
                led = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(led, dict) and isinstance(led.get("tickets"), dict):
            yield led


LIVE_TICKET = ("assigned", "claimed", "pr", "ready-to-merge", "blocked")  # a ticket someone still owes


def _owned(name: str, meta: dict):
    """(tickets, prs) a session still owns: the unfinished tickets of the ledgers it orchestrates, those whose worker is
    this lane, and the open PRs of its `prs.tsv`."""
    lane = (meta or {}).get("lane") or name
    tickets, prs = [], []
    for led in _ledgers():
        orch = led.get("session") == name
        for t, r in led["tickets"].items():
            w = (r.get("worker") or {}).get("name")
            if r.get("status") in LIVE_TICKET and (orch or w in (name, lane)):
                tickets.append(str(t))
                if r.get("pr") is not None and r.get("pr_state") == "open":
                    prs.append(f"{r.get('repo') or led.get('repo') or ''}#{r['pr']}")
    for ln in _prs_tsv_rows(name) or []:
        c = ln.split("\t")
        if len(c) >= 2 and _row_role(ln) == "author":  # a review/watch claim is not a PR this lane owns
            prs.append(f"{c[0]}#{c[1]}")
    return sorted(set(tickets), key=lambda x: (len(x), x)), sorted(set(prs))


def _owns_line(name: str, meta: dict) -> str:
    """`owns: <tickets, PRs>` — what a retired or superseded row still holds, so the owner can reassign it."""
    tickets, prs = _owned(name, meta)
    parts = [f"ticket {t}" for t in tickets] + [f"PR {p}" for p in prs]
    return f"owns: {', '.join(parts) if parts else 'none'}"


def _predecessor_assignments(pred: str) -> str:
    """The `live assignments` block a successor orchestrator sees at registration: every assigned, claimed or pr ticket of
    the ledgers the predecessor ran, minus workers whose registry row is standby, retired or ended. This script cannot call
    `ListAgents`, so it never decides live or ended from a heartbeat age: each row prints the worker's ref and heartbeat age
    and says to probe the ref (a live ref gets one `ASSIGN <ticket> rebrief=1`, a gone ref goes to `swarm.py resume`); with
    no peer list, a heartbeat older than `swarm.stall_minutes` is gone. A background-subagent worker dies with the session
    that spawned it, so once the predecessor's process is gone it goes to `swarm.py resume` with no probe."""
    head = f"live assignments of predecessor {pred}:"
    stall = int(_cfg_number("swarm.stall_minutes", 90))
    pred_alive = None  # read lazily: only a subagent row needs it
    out = []
    for led in _ledgers():
        if led.get("session") != pred:
            continue
        for t, r in led["tickets"].items():
            if r.get("status") not in ("assigned", "claimed", "pr"):
                continue
            wk = r.get("worker") or {}
            w = wk.get("name") or ""
            wmeta, _ = read_doc(path_for(w)) if w else (None, None)
            if wmeta and (wmeta.get("state") in ("standby", "retired") or wmeta.get("status") == "ended"):
                continue
            age = _age_seconds(wmeta.get("heartbeat", "")) if wmeta else None
            hb = f"registry heartbeat {int(age)}s old" if age is not None else "no registry heartbeat"
            ident = f"  {t} {r['status']} worker={w or '-'} ref={wk.get('ref') or '-'} kind={wk.get('kind') or '-'} ({hb})"
            if wk.get("kind") == "subagent":
                if pred_alive is None:
                    pred_alive = _owner_alive(pred)
                if not pred_alive:
                    out.append(f"{ident}\n  no probe: a background subagent dies with the session that spawned it, and {pred}'s process is gone: "
                               f"`swarm.py resume` classifies {t}")
                    continue
            out.append(f"{ident}\n  probe ref {wk.get('ref') or '-'} with `ListAgents`: live -> ASSIGN {t} rebrief=1 to {w or '(unassigned)'} once; "
                       f"gone -> `swarm.py resume` classifies {t}. No peer list: a heartbeat older than {stall} min is gone")
    return head + "\n" + ("\n".join(out) if out else "none")


def _owner_alive(name: str) -> bool:
    """Whether the claude process that owns a live session called `name` is still running: the same read
    `zombie-sweep.sh` makes — each heartbeat log's last `start name=<name> owner=<pid>` line, the pid's comm
    claude-shaped. Logs live under `_baton_tmp()`; no log or an unreadable one reads as not alive."""
    import glob
    for log in glob.glob(os.path.join(_baton_tmp(), "heartbeat-*.log")):
        try:
            with open(log, encoding="utf-8", errors="replace") as f:
                starts = [ln for ln in f if " start name=" in ln]
        except OSError:
            continue
        m = re.search(r" start name=(\S+) owner=(\d+)", starts[-1]) if starts else None
        if not m or m.group(1) != name:
            continue
        try:
            with open(f"/proc/{m.group(2)}/comm", encoding="utf-8") as f:
                comm = f.read().strip()
        except OSError:
            comm = ""
            try:
                os.kill(int(m.group(2)), 0)
                comm = "claude"  # no /proc here (not Linux): a live pid counts, as zombie-sweep's `ps` read would
            except (ProcessLookupError, ValueError):
                pass
            except PermissionError:
                comm = "claude"
        if comm and (comm in ("claude", "node") or re.match(r"\d+\.\d+\.\d+", comm)):
            return True
    return False


def _supersede_predecessor(name: str, successor: str, a=None, ref_gone: bool = False) -> None:
    """A successor registered over a predecessor that died without a handoff: an `active` row with no heartbeat
    for over `gen_sessions.STALE_HOURS`, whose owner process is gone, is marked `ended` (reason `superseded by
    <successor>`; `gen_sessions.archive_reason` then takes it at once) and gets the stats block and ledger row
    `end` would have written, best effort. A live owner (whatever the heartbeat age), a fresh heartbeat, a missing
    or unreadable one, or a status other than `active` leaves the row alone with one line saying why. Rows already
    ended, or absent, are not touched."""
    if name == successor:
        return
    path = path_for(name)
    meta, body = read_doc(path) if os.path.exists(path) else (None, "")
    if meta is None or meta.get("status") == "ended":
        return
    left = f"predecessor {name} left as is: "
    if meta.get("status") != "active":
        print(left + f"its status is `{meta.get('status')}`, only an `active` row is superseded", file=sys.stderr)
        return
    if _owner_alive(name):
        print(f"warning: {left}its owner process is still running — end it with `session.py end` if it is really gone", file=sys.stderr)
        return
    from gen_sessions import STALE_HOURS, age_hours  # lazy: gen_sessions imports this module
    age = age_hours(str(meta.get("heartbeat", "")))
    if age is None and not ref_gone:
        print(f"warning: {left}no readable heartbeat to judge it by", file=sys.stderr)
        return
    # `ref_gone`: the caller probed the harness's peer list and the predecessor's ref is not live — the verdict a stale
    # heartbeat gives, reached without waiting STALE_HOURS (a host restart brings a session back under a new ref)
    if not ref_gone and age <= STALE_HOURS:
        print(f"warning: {left}still active (heartbeat {age:.1f}h old, under {STALE_HOURS}h) — "
              f"end it with `session.py end` if it is really gone", file=sys.stderr)
        return
    meta["status"] = "ended"
    meta["ended_at"] = now_iso()
    meta["ended_reason"] = f"superseded by {successor}"
    meta["updated"] = today()
    body = _normalize_body(body)
    st = None
    sid = str(meta.get("session_id", "") or "")
    if sid and not getattr(a, "no_stats", False):
        try:
            import session_stats
            st = session_stats.stats_for(sid)
            if st is not None:
                _apply_stats(meta, st)
                body = _replace_section(body, STATS_HEADING, session_stats.fmt_block(st))
        except Exception as e:  # best effort: the row is ended either way
            print(f"stats for superseded {name} failed ({e}) — row ended without them", file=sys.stderr)
            st = None
    write_doc(path, meta, body)
    if st is not None:
        try:
            _ledger_append(meta, st)
        except Exception as e:
            print(f"ledger row for superseded {name} failed ({e}) — row ended without it", file=sys.stderr)
    print(f"ended predecessor {name} ({'its ref is not live' if ref_gone else 'stale'}, no handoff): superseded by {successor}")
    print(_owns_line(name, meta))


UNCONFIRMED = "unconfirmed: "


def _reconfirm_working_on(meta: dict, name: str) -> None:
    """A re-register (a resume) over a live row whose `working_on` no one has confirmed within `STALE_HOURS`: the fresh
    heartbeat this register writes must not vouch for an old focus. The text is kept, marked `unconfirmed: …`, and a line
    asks for `WORKING=`; a register or touch that names the focus clears the mark and stamps `confirmed`."""
    from gen_sessions import STALE_HOURS  # lazy: gen_sessions imports this module
    if not meta.get("confirmed"):  # a row written before `confirmed` existed: its focus is taken as confirmed
        meta["confirmed"] = now_iso()
        return
    age = _age_seconds(meta.get("confirmed", ""))
    old = str(meta.get("working_on", ""))
    if old.startswith(UNCONFIRMED) or (age is not None and age <= STALE_HOURS * 3600):
        return
    meta["working_on"] = UNCONFIRMED + old
    print(f"working_on of {name} was not confirmed since {meta.get('confirmed')}: marked `unconfirmed` "
          f"- pass WORKING=\"...\" to session-register (or session-touch) to say what it is doing now", file=sys.stderr)


CLAIM_RE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._/-]*)#([0-9]+):(author|review|watch|none)")
PRS_TSV_HEADER = "repo\tpr\thead7\tstate\tticket\trole"


def parse_claims(spec: str) -> list:
    """`CLAIM=<repo#n:role>[,<repo#n:role>...]` as `[(owner/repo, n, role)]`, `owner/repo` lower-cased; a bare repo takes
    `github.org`; role `none` releases a claim. Anything else (a bad shape, a role off author/review/watch/none, a `.` or
    `..` segment, a bare repo with no `github.org`) exits non-zero before any write."""
    out = []
    org = str(profile.get("github.org") or "").strip()
    for item in [x.strip() for x in spec.split(",") if x.strip()]:
        m = CLAIM_RE.fullmatch(item)
        if not m or m.group(1).count("/") > 1 or any(seg in ("", ".", "..") for seg in m.group(1).split("/")):
            sys.exit(f"session: --claim wants <owner/repo#n:role>[,...] with role author, review, watch or none, not {item!r}")
        repo = m.group(1)
        if "/" not in repo:
            if not org:
                sys.exit(f"session: --claim {item!r} names a bare repo and github.org is not set (kb.py config-set github.org <org>)")
            repo = f"{org}/{repo}"
        out.append((repo.lower(), int(m.group(2)), m.group(3)))
    return out


def write_claims(name: str, claims: list) -> set:
    """Upsert one six-column row per claim into `sessions/<name>/prs.tsv` (`repo pr head7 state ticket role`); role `none`
    removes that PR's claim row. Only a claim row (a non-empty `role` column) is ever replaced or removed: a row
    `swarm.py render` or a hand refresh wrote (no role, the session's own PR) is kept as it is and the claim on that PR is
    skipped with a note. A five-column header (and its rows, padded with an empty `role`) gains the sixth column, so the
    header and the rows agree. `swarm.py render` rewrites the file from its ledger and keeps every claim row (author,
    review, watch). Returns the `(repo, n)` of the claims it skipped.
    Rows match by the reader's normalised name (`owner/repo`, lower-cased; a bare repo takes `github.org`)."""
    f = os.path.join(SESS_DIR, name, "prs.tsv")
    with locked(f):  # the lock `swarm.py render` takes on the same file: neither write is lost
        try:
            with open(f, encoding="utf-8") as fh:
                lines = [ln.rstrip("\r\n") for ln in fh if ln.strip()]
        except FileNotFoundError:
            lines = []
        except (OSError, UnicodeDecodeError) as e:
            sys.exit(f"session: cannot read {f} to add the claim: {e}")
        if lines and lines[0].startswith("repo\t") and lines[0].count("\t") == 4:
            lines = [PRS_TSV_HEADER] + [ln + "\t" if ln.count("\t") == 4 else ln for ln in lines[1:]]
        if not lines:
            lines = [PRS_TSV_HEADER]

        import session_claims  # the reader's rule: a bare repo name takes `github.org`, names compare lower-cased
        org = str(profile.get("github.org") or "").strip()

        def key(ln):
            c = ln.split("\t")
            if len(c) < 2 or not c[1].strip().isdigit():
                return None
            return (session_claims.norm_repo(c[0], org) or c[0].strip().lower(), int(c[1]))

        fixed = {key(ln) for ln in lines if key(ln) and not ln.startswith("repo\t") and not (len(ln.split("\t")) >= 6 and ln.split("\t")[5].strip())}
        todo, skipped = [], set()
        for r, n, role in claims:
            if (r, n) in fixed:
                print(f"session: {r}#{n} is already a row of sessions/{name}/prs.tsv (not a claim row); kept as it is, claim skipped",
                      file=sys.stderr)
                skipped.add((r, n))
                continue
            todo.append((r, n, role))
        mine = {(r, n) for r, n, _ in todo}
        kept = [ln for ln in lines if key(ln) not in mine or ln.startswith("repo\t")]
        kept += [f"{r}\t{n}\t\tclaimed\t\t{role}" for r, n, role in todo if role != "none"]
        atomic_write(f, "\n".join(kept) + "\n")
    return skipped


def cmd_register(a) -> None:
    claims = parse_claims(getattr(a, "claim", "") or "")
    path = restore_from_archive(a.name)  # a successor re-registering a swept name continues that doc, not a new one
    meta, body = read_doc(path)
    if meta is None:  # a new registration: the name must follow the convention (existing ones are grandfathered)
        check_convention(a.name)
        check_no_private_value(a.name)
        meta, body = {}, DEFAULT_BODY.format(name=a.name)
    prev_ref, prev_hb = meta.get("ref", ""), meta.get("heartbeat", "")
    prev_live = meta.get("status") not in (None, "", "ended")
    meta["session"] = a.name
    meta.pop("ended_reason", None)  # a re-registered lane is no longer superseded
    # The harness session id, so a Claude Code hook — handed `session_id` on stdin, never the registry name — can
    # find this row (ctx_adapter.py's heartbeat and compact brief match on it). Only the harness's own variable
    # counts: --session-id / SESSION_ID may name another session's transcript for its stats.
    harness_id = os.environ.get("CLAUDE_CODE_SESSION_ID", "").strip()
    if harness_id:
        # The same session_id under a new ref while the row's heartbeat is fresh is a second process on one transcript: each
        # would re-spawn the workers, so the second stands down before any spawn or re-brief (session-register step 1).
        age = _age_seconds(prev_hb)
        if (not getattr(a, "ref_gone", False) and prev_live and meta.get("session_id") == harness_id and a.ref and prev_ref and a.ref != prev_ref
                and age is not None and age < DUP_REGISTER_SECONDS):
            print(f"DUPLICATE REGISTER: session_id {harness_id} is registering under ref {a.ref}, but {a.name} is held by "
                  f"ref {prev_ref} with a heartbeat {int(age)}s old — two processes on one transcript each re-spawn the "
                  f"workers. This process stands down: nothing was written and the row stays with {prev_ref} "
                  f"(exit {EXIT_DUPLICATE_REGISTER}): no spawn, no re-brief. Probe ref {prev_ref} with `ListAgents`: live -> stand down; "
                  f"gone (a resumed crash) -> register again with REF_GONE=1 (--ref-gone). With no peer list, retry after "
                  f"{DUP_REGISTER_SECONDS} s.",
                  file=sys.stderr)
            sys.exit(EXIT_DUPLICATE_REGISTER)
        meta["session_id"] = one_line(harness_id)
    if a.ref:    meta["ref"] = a.ref
    # A session that registers is active by definition: registering over an ended (or restored) doc reactivates
    # it, so the row shows under Active and the later session-end writes its stats + ledger row.
    fresh = meta.get("status") in (None, "", "ended")  # a new doc, or an ended/archived lane coming back to life
    meta["status"] = a.status or ("active" if meta.get("status") == "ended" else meta.get("status")) or "active"
    if meta["status"] != "ended":
        meta.pop("ended_at", None)   # a lane coming back to life is not ended; the next end writes a fresh one
    if getattr(a, "lane", ""):
        if not LANE_RE.fullmatch(a.lane):
            sys.exit(f"session: --lane is a name: letters, digits, `.`, `_` and `-`, starting with a letter or digit, not {a.lane!r}")
        meta["lane"] = a.lane
    if getattr(a, "role", ""):
        if a.role not in SWARM_ROLES:
            sys.exit(f"session: --role must be one of {', '.join(SWARM_ROLES)}, not {a.role!r}")
        meta["role"] = a.role
    if getattr(a, "state", ""):
        if a.state not in SWARM_STATES:
            sys.exit(f"session: --state must be one of {', '.join(SWARM_STATES)}, not {a.state!r}")
        meta["state"] = a.state
        # a standby row carries the time the sweep retires it; any other state has no expiry
        meta["expires"] = _stamp(datetime.now(timezone.utc) + timedelta(hours=standby_hours())) if a.state == "standby" else ""
    elif meta.get("state") == "retired":  # a lane registering again is not retired any more
        meta["state"] = ""
        meta["expires"] = ""
    if a.epic:   meta["epic"] = a.epic
    if a.repos:  meta["repos"] = a.repos
    if a.working is not None:
        meta["working_on"] = a.working
        meta["confirmed"] = now_iso() if a.working else ""
    elif not fresh and meta.get("working_on"):
        _reconfirm_working_on(meta, a.name)
    if a.resp:   meta["responsibilities"] = a.resp
    if a.note:   body = _replace_section(body, NOTES_HEADING, a.note)  # never the whole body: `## Open PRs` lives there
    body = _merge_duplicate_sections(body)
    _apply_stats(meta, _stats(a))
    meta["heartbeat"] = now_iso()
    if fresh:
        # When this lane (re)started: the one timestamp that says a successor picked a hand-off up after it ended
        # (gen_sessions.archive_reason). Never on touch/end, and not on a re-register of a lane that is already
        # live — its heartbeat moves on every touch, so a lane of that name that predates the hand-off would
        # otherwise look like a successor after its next keep-alive.
        meta["registered"] = meta["heartbeat"]
    meta["updated"] = today()
    write_doc(path, meta, body)
    record_name(a.name)
    print(f"registered {os.path.relpath(path, CTX)}")
    if claims:
        skipped = write_claims(a.name, claims)
        done = [f"{r}#{n}:{role}" for r, n, role in claims if (r, n) not in skipped]
        kept = [f"{r}#{n}" for r, n, _ in claims if (r, n) in skipped]
        if done:
            print(f"claims {', '.join(done)} written (sessions/{a.name}/prs.tsv; `none` released)")
        if kept:
            print(f"claims {', '.join(kept)} not written: the existing row (no role) was kept")
    if getattr(a, "successor_of", ""):
        pred = check_name(a.successor_of)
        _supersede_predecessor(pred, a.name, a, ref_gone=getattr(a, "ref_gone", False))
        print(_predecessor_open_prs(pred))
        print(_predecessor_assignments(pred))
        print(_predecessor_user_asks(pred, a.name))


def cmd_retire(a) -> None:
    """The sweep's retire step: every live row in registry state `standby` whose `expires` has passed becomes `retired`,
    and one `owns:` line says which tickets and PRs it still holds. A standby row without `expires` (written before the
    field) gets one, `swarm.standby_hours` after its last heartbeat. `--dry-run` writes nothing."""
    now = datetime.now(timezone.utc)
    n = 0
    for f in sorted(glob.glob(os.path.join(SESS_DIR, "*.md"))):
        name = os.path.basename(f)[:-3]
        meta, body = read_doc(f)
        if not meta or meta.get("status") == "ended" or meta.get("state") != "standby":
            continue
        exp = _parse_stamp(meta.get("expires", ""))
        if exp is None:
            hb = _parse_stamp(meta.get("heartbeat", "")) or now
            exp = hb + timedelta(hours=standby_hours())
            meta["expires"] = _stamp(exp)
            if not a.dry_run:
                write_doc(f, meta, body)
        if exp > now:
            continue
        n += 1
        print(f"{'would retire' if a.dry_run else 'retired'} {name} (standby past {standby_hours():g}h, since {_stamp(exp)})")
        print(f"  {_owns_line(name, meta)}")
        if a.dry_run:
            continue
        meta["state"], meta["expires"], meta["updated"] = "retired", "", today()
        write_doc(f, meta, body)


def cmd_touch(a) -> None:
    path = restore_from_archive(a.name)
    meta, body = read_doc(path)
    if meta is None:
        sys.exit(f"no session entry {a.name}.md — run "
                 f"`make -C $BATON/context-db session-register NAME={a.name} …` first")
    meta["session"] = meta.get("session") or a.name  # a field-less doc must not be written back with a blank one
    if a.status:              meta["status"] = a.status
    if a.working is not None:
        meta["working_on"] = a.working
        meta["confirmed"] = now_iso() if a.working else ""
    elif a.working_if_empty and not meta.get("working_on"):
        # heartbeat.sh's own first touch: its short positional focus argument fills a blank
        # working_on, never overwrites one already on file.
        meta["working_on"] = a.working_if_empty
        meta["confirmed"] = now_iso()
    nxt = _next_prompt(a)
    if nxt is not None:
        body = _replace_section(body, NEXT_HEADING, nxt)
    body = _normalize_body(body)
    _apply_stats(meta, _stats(a))
    meta["heartbeat"] = now_iso()
    meta["updated"] = today()
    write_doc(path, meta, body)
    record_name(meta["session"])
    tail = " (+ next-session prompt)" if nxt else (" (next-session prompt withdrawn)" if nxt is not None else "")
    print(f"touched {os.path.relpath(path, CTX)} @ {profile.local_str(meta['heartbeat'], LOCAL_TZ)}" + tail)


def _next_prompt(a) -> str | None:
    """Contents of --next FILE: the paste-ready prompt for the successor session. `--next` left unset means
    "leave whatever is stored alone" (None); the literal value `none` withdraws a stored prompt instead of
    reading a file (returns "") — for a session that ends with nothing to hand over, or to clear an earlier
    prompt that turned out wrong or went stale."""
    f = getattr(a, "next", "") or ""
    if not f:
        return None
    if f.strip().lower() == "none":
        return ""
    with open(f, encoding="utf-8") as fh:
        txt = fh.read().strip("\n")
    if not txt:
        sys.exit(f"--next {f} is empty")
    return txt


def cmd_end(a) -> None:
    path = restore_from_archive(a.name)
    meta, body = read_doc(path)
    if meta is None:
        sys.exit(f"no session entry {a.name}.md")
    meta["session"] = meta.get("session") or a.name
    nxt = _next_prompt(a)
    if a.working is not None:
        meta["working_on"] = a.working
    if nxt is not None:
        body = _replace_section(body, NEXT_HEADING, nxt)
    body = _normalize_body(body)
    if meta.get("status") == "ended":
        # Already ended: allow the hand-off fields to be refined, but never a second ledger row.
        print(f"{a.name} already ended — no second ledger row", file=sys.stderr)
        if nxt is not None or a.working is not None:
            meta["updated"] = today()
            write_doc(path, meta, body)
            print(f"updated hand-off fields in {os.path.relpath(path, CTX)}"
                  + (" (next-session prompt withdrawn)" if nxt == "" else ""))
        return
    meta["status"] = "ended"
    meta["ended_at"] = meta["heartbeat"] = now_iso()   # ended_at: a later touch moves the heartbeat, never this
    meta["updated"] = today()
    st = _stats(a)
    if st is not None:
        import session_stats
        _apply_stats(meta, st)
        body = _replace_section(body, STATS_HEADING, session_stats.fmt_block(st))
        # Right after Session stats (new sections append to the body's current end, and Session stats
        # was just placed there): what the session did, derived from the same transcript, so a flush
        # reviews instead of recalls. Empty/no groups -> content "" -> _replace_section withdraws/skips
        # the heading instead of leaving it empty.
        groups = session_stats.activity_for(getattr(a, "session_id", "") or None)
        body = _replace_section(body, ACTIVITY_HEADING, "\n".join(session_stats.fmt_activity(groups)) if groups else "")
    write_doc(path, meta, body)
    if st is not None:
        _ledger_append(meta, st)  # after the doc: a failed doc write must not leave a ledger row for an un-ended session
    tail = " (+ next-session prompt)" if nxt else (" (next-session prompt withdrawn)" if nxt is not None else "")
    print(f"ended {os.path.relpath(path, CTX)}" + (" (+ stats block, ledger row)" if st is not None else " (no transcript found — no stats)")
          + tail)


def cmd_stats(a) -> None:
    st = _stats(a)
    if st is None:
        sys.exit("no stats: set CLAUDE_CODE_SESSION_ID / --session-id to a session whose transcript exists")
    import session_stats
    print(session_stats.fmt_block(st))


def _rename_title(body: str, old_name: str, new_name: str) -> str:
    """Rewrite the body's own `# Session: <old>` title line (DEFAULT_BODY's heading) to the new name.
    Free text elsewhere in the body is left untouched — a rename moves the registry entry, it is not a
    find-and-replace over whatever the session wrote about itself."""
    pattern = re.compile(rf"^# Session: {re.escape(old_name)}[ \t]*$", re.MULTILINE)
    return pattern.sub(f"# Session: {new_name}", body, count=1)


def _baton_tmp() -> str:
    """The per-user tmp dir heartbeat.sh keeps its pidfile/log under — `${TMPDIR:-/tmp}/ai-baton-<uid>`.
    Kept in sync by hand with heartbeat.sh's own `BATON_TMP` (bash and Python don't share one literal);
    this is deliberately NOT `kit_profile.scratch()`'s `ai-baton-kit-<uid>`, a different directory."""
    return os.path.join(os.environ.get("TMPDIR") or "/tmp", f"ai-baton-{os.getuid()}")


def _kill_heartbeat(name: str, session_id: str = "") -> bool:
    """Stop the CALLER's live heartbeat.sh for `name` (SIGTERM on the pid its pidfile names) and remove
    the pidfile. Returns whether one was found running — a stale pidfile (process already gone, e.g. the
    session crashed) is just cleaned up, silently. `session_id` is the caller's own harness session id:
    heartbeat.sh keys its pidfile by it, and by the name when there is none. A pidfile under the name is
    the caller's when the caller has no session id, or when that loop's log names the caller's id (a loop
    an older kit started under the bare name). Any other loop under the name belongs to another session
    registered under the same name, and is left running."""
    tmp = _baton_tmp()
    alive = False
    if session_id and _kill_pidfile(os.path.join(tmp, f"heartbeat-{session_id}.pid")):
        alive = True
    by_name = os.path.join(tmp, f"heartbeat-{name}.pid")
    if not session_id or _loop_session(by_name) == session_id:
        alive = _kill_pidfile(by_name) or alive
    return alive


def _loop_session(pidfile: str):
    """The harness session id a heartbeat loop was started with, read from the last start line of the
    log beside its pidfile: "" when the loop had none, None when the log does not say."""
    try:
        with open(pidfile[:-len(".pid")] + ".log", encoding="utf-8", errors="replace") as f:
            starts = [line for line in f if " start name=" in line]
    except OSError:
        return None
    m = re.search(r" session=(\S+)", starts[-1]) if starts else None
    if not m:
        return None
    return "" if m.group(1) == "none" else m.group(1)


def _kill_pidfile(pidfile: str) -> bool:
    alive = False
    try:
        with open(pidfile, encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return False
    try:
        os.kill(pid, 0)  # existence check only — no signal sent yet
        alive = True
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except PermissionError:
        alive = True  # another user's process with our pid — leave it; still report "was running"
    try:
        os.remove(pidfile)
    except FileNotFoundError:
        pass
    return alive


def _restart_heartbeat(old_name: str, new_name: str, working: str, session_id: str = "") -> bool:
    """Stop the caller's heartbeat for the old name (if any) and, only when one was actually running, start
    a fresh one for the new name with the same focus. `session_id` is the caller's own harness session id,
    never the one on the row: two sessions registered under one name share that row, and its id is the id
    of whichever registered last. An ended (or archived, `restore_from_archive`-brought-back)
    session, or someone else's, has no heartbeat of its own to restart — starting one anyway would attach
    heartbeat.sh to the CALLER's `claude` process and `CLAUDE_CODE_SESSION_ID`, so every touch would write
    the caller's transcript stats into the renamed row, and the caller's own session-end would later end
    an entry that was never theirs. Best-effort otherwise: heartbeat.sh needs a `claude`/`node` ancestor
    process to attach to — a bare CLI invocation (no owning session, e.g. this being run outside a Claude
    session) fails that lookup; the failure is reported to stderr and never fails the rename itself."""
    was_running = _kill_heartbeat(old_name, session_id)
    if not was_running:
        print(f"session.py: no heartbeat of this session was running for {old_name} — none started for "
              f"{new_name} either (start one by hand if this session should have one)", file=sys.stderr)
        return False
    script = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            "..", "..", "skills", "session-register", "heartbeat.sh"))
    if not os.path.isfile(script):
        print(f"session.py: heartbeat.sh not found at {script} — start the new heartbeat by hand", file=sys.stderr)
        return False
    try:
        r = subprocess.run(["bash", script, new_name, working], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"session.py: could not restart the heartbeat for {new_name}: {e} — start it by hand", file=sys.stderr)
        return False
    if r.returncode != 0:
        detail = (r.stderr or r.stdout).strip()
        print(f"session.py: heartbeat restart for {new_name} did not start ({detail or 'no output'})"
              " — the old one was stopped — start it by hand", file=sys.stderr)
        return False
    if "already running" in r.stdout:  # exit 0, but nothing was started: a loop of this session is still up
        print(f"session.py: heartbeat for {new_name} was not started ({r.stdout.strip()})"
              " — stop that loop and start the new heartbeat by hand", file=sys.stderr)
        return False
    return True


def _move_session_dir(src: str, dst: str) -> None:
    """`sessions/<old>/` (the `prs.tsv` `swarm.py render` keeps) follows its row to the new name; never over an existing dir."""
    if os.path.isdir(src) and not os.path.exists(dst):
        shutil.move(src, dst)


def cmd_rename(a) -> None:
    old_path = restore_from_archive(a.old)
    meta, body = read_doc(old_path)
    if meta is None:
        sys.exit(f"session.py: no session entry {a.old}.md to rename")
    check_convention(a.new)  # a rename is a first-class registration under the new name
    check_no_private_value(a.new)
    new_path = path_for(a.new)
    if os.path.exists(new_path):
        sys.exit(f"session.py: rename target {a.new!r} already has an entry — pick another name, "
                 f"or end/archive it first")
    working = meta.get("working_on", "")
    meta["session"] = a.new
    body = _rename_title(body, a.old, a.new)
    meta["updated"] = today()
    write_doc(new_path, meta, body)
    try:
        os.remove(old_path)
    except FileNotFoundError:
        pass
    _move_session_dir(os.path.join(SESS_DIR, a.old), os.path.join(SESS_DIR, a.new))  # prs.tsv follows the name
    record_name(a.new)
    # the caller's own session id, not the row's: the row may carry another session's (see _restart_heartbeat)
    restarted = _restart_heartbeat(a.old, a.new, working, os.environ.get("CLAUDE_CODE_SESSION_ID", "").strip())
    print(f"renamed {os.path.relpath(old_path, CTX)} → {os.path.relpath(new_path, CTX)}"
          + (" (heartbeat restarted)" if restarted else " (heartbeat NOT restarted — see above)"))


def regen() -> None:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import gen_sessions
    gen_sessions.main([])  # never session.py's own argv
    sync_store()


def sync_store() -> None:
    """One context-sync pass after the registry changed (`ctx_sync.py run` — commit, pull --rebase, push when the
    store is its own git repository with a remote, a no-op otherwise; docs/context-sync.md). Its one line is
    printed so the caller sees `pushed …`, `push pending …` or the conflict it has to resolve; `off`/`clean` and any
    failure of the pass itself stay silent — the registry write already happened."""
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ctx_sync.py")
    try:
        r = subprocess.run([sys.executable, script, "run", "--quiet", "--timeout", "15"], capture_output=True,
                           text=True, timeout=120, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return
    line = (r.stdout.strip().splitlines() or [""])[-1]
    if line:
        print(line)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("register", "touch", "end", "stats"):
        sp = sub.add_parser(name)
        if name == "register":
            sp.add_argument("--successor-of", default="", help="the predecessor's session name: print its PR list (`prs.tsv`, "
                            "else `## Open PRs`) after registering (step 4 of session-register re-arms or drives each one) and copy "
                            "its open user actions (`asks.tsv`, ids kept) once it is ended; also ends that "
                            "row as `superseded by <name>` when it is `active`, its heartbeat is over 12h old and its owner "
                            "process is gone, else leaves it and says why")
        if name == "register":
            sp.add_argument("--ref-gone", action="store_true", help="the caller probed the harness's peer list and a ref is "
                            "not live: with --successor-of the predecessor is superseded without waiting STALE_HOURS "
                            "(a live owner process still stops it); without it, a same-session-id register over a fresh "
                            "row skips the duplicate-register check (the old ref is gone)")
        sp.add_argument("--name", required=(name != "stats"))
        sp.add_argument("--session-id", default="", help="transcript to derive stats from (default $CLAUDE_CODE_SESSION_ID)")
        sp.add_argument("--no-stats", action="store_true", help="do not refresh the stats field")
        sp.add_argument("--ref", default="")
        sp.add_argument("--status", default="")
        if name == "register":
            sp.add_argument("--lane", default="", help="the stable lane name a swarm message's from= carries (default: the name)")
            sp.add_argument("--role", default="", help="swarm role: orchestrator, worker or verifier")
            sp.add_argument("--state", default="", help="swarm state: " + " · ".join(SWARM_STATES))
            sp.add_argument("--claim", default="", help="PRs this session holds, `<repo#n:role>[,...]` (role author, review or "
                            "watch; `none` releases): six-column rows of sessions/<name>/prs.tsv; session_claims.py reads them")
        sp.add_argument("--epic", default="")
        sp.add_argument("--repos", default="")
        sp.add_argument("--working", default=None)   # None = unchanged; "" allowed to clear
        sp.add_argument("--working-if-empty", default="",
                        help="set working_on to this only when the registered value is still blank "
                             "(heartbeat.sh's own first touch, so its short focus argument never clobbers a "
                             "detailed one already on file)")
        sp.add_argument("--resp", default="")
        sp.add_argument("--note", default="", help="text for the body's `## Notes` section (replaces that section only)")
        sp.add_argument("--next", default="", help="file holding the paste-ready prompt for the successor session "
                        "(written to '## Next session'); 'none' withdraws a stored prompt instead")
    rt = sub.add_parser("retire", help="retire every standby row past its `expires` (swarm.standby_hours); prints owns: per row")
    rt.add_argument("--dry-run", action="store_true")
    rn = sub.add_parser("rename")
    rn.add_argument("--from", dest="old", required=True, help="the session's current registry name")
    rn.add_argument("--to", dest="new", required=True, help="the new name (must follow the naming convention)")
    a = p.parse_args()
    # Empty --working means "leave unchanged" (so a bare keep-alive touch never
    # wipes the current focus). The other optional fields already use truthiness. `rename` has no
    # --working of its own (getattr default keeps it out of the way).
    if getattr(a, "working", None) == "":
        a.working = None
    if a.cmd == "stats":
        cmd_stats(a)
        return 0
    if a.cmd == "retire":
        with locked(os.path.join(SESS_DIR, ".registry")):
            cmd_retire(a)
        if not a.dry_run:
            regen()
        return 0
    if a.cmd == "rename":
        check_name(a.old)
        # same registry lock as register/touch/end: a rename is a read-modify-write too (moves a file
        # another session's heartbeat.sh or session-touch could be mid-write on)
        with locked(os.path.join(SESS_DIR, ".registry")):
            cmd_rename(a)
        regen()
        return 0
    check_name(a.name)
    # one registry lock around read-modify-write: the session and its heartbeat.sh touch the same file
    with locked(os.path.join(SESS_DIR, ".registry")):
        {"register": cmd_register, "touch": cmd_touch, "end": cmd_end}[a.cmd](a)
    regen()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
