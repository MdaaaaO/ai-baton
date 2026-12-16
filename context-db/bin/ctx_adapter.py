#!/usr/bin/env python3
"""ctx_adapter.py — the kit's one adapter to ctx-store, the context-store CLI `ctx`.

The kit talks to ctx through its verbs only: it never reads or writes the store's own files (`ctx-store.json`,
`.ctx/`, `.audit/`), and `CTX_STORE` is an opaque locator it passes through, never a path it inspects. Whether a
store exists is ctx's answer (`NO_STORE`), not a file test here. The one exception is `adopt` (below).

Pin — `CTX_VERSION` below is the one place the kit names the ctx-store release it is written against, as its PyPI
version. It is fetched, not vendored: `install` reads PyPI's JSON for exactly that release, takes its
`py3-none-any` wheel and unzips it into a per-user cache directory whose path carries the version, so a bumped pin
never picks up an older copy; a `ctx` shim beside it runs that directory's `ctxstore` package (the wheel is
pure Python with no dependencies: no pip, no venv, no git). Both the shim and this adapter start the package isolated
(`python3 -I`): its modules come from that directory and the standard library, never from the folder a session stands
in. `CTX_WHEEL_SHA256` beside the version is the wheel's
sha256, taken from the file itself when the pin was bumped, never from PyPI's JSON (the same server as the file):
`install` hashes what it downloaded and refuses a wheel whose digest differs, naming both, before anything is
unpacked — a file replaced upstream after the kit was pinned to it is exactly what this catches. A wheel member
whose path is absolute or escapes the directory is refused too. `install` writes the version and digest it
installed next to the pinned `ctx` (`pin status`, below); `kit-health`'s ctx pin line reads it back, offline, so a
cache installed before a pin bump is reported without a second download.

Resolver — `$KIT_CTX` (a ctx executable; set but unusable means "not installed", never a silent fallback), else the
pinned install `${XDG_CACHE_HOME:-~/.cache}/ai-baton-kit/ctx-store/<version>/ctx`, else not installed.

Adopt — makes the content root a store and keeps its settings and type schemas at the kit's: `ctx init` hands over
`context-db/ctx-store/` with `--upgrade` (idempotent: a store file still holding what the last `init` wrote takes the
kit's new copy; one someone edited is kept and reported, exit 5, until `adopt --replace` takes the kit's), then
`ctx migrate --apply` (the docs of a type the kit moved to a new schema version, e.g. the chronological Session
log), `ctx validate` (findings printed) and `ctx validate --changed --adopt` (records every doc as it is). `--check`
is the read-only probe kit-health runs. The kit never writes a store file itself: `ctx-store.json` goes to `init`
whole, its `mcp` key included, so that key follows the same kept rule as every other. (A store adopted by an older
kit carries an `mcp` that kit wrote in itself: the next `adopt` finds it unchanged, but `init`'s own record of the
marker predates that write, so the first kit settings change after it reports `ctx-store.json` kept once —
`adopt --replace` takes the kit's and the record lines up from then on.)

Resolve rule — the `resolve` block of the `ctx-store.json` `adopt` hands `init` is seeded from the environment, not
shipped verbatim (`_resolve_rule`), so `ctx resolve <key>` finds the context doc wherever the kit runs: `key_regex` is
the env config's `tracker.key_regex` on a `jira` tracker (a `github` or `none` tracker keeps the shipped
`<owner>/<repo>#<n>` shape — its `tracker.key_regex` reads a bare `#<n>` and cannot match the repo-qualified key a
session's `epic:` field carries); `section` is the env config's `tracker.links_section` when set, else the first `## ` heading of the epic
template (the env store's `_templates/epic.md` override, else the engine's) that ends in `& links` — the shipped
`Tracker & links`, or one named after the tracker; picked by name, case-insensitive, `and` for `&` allowed — a template
without one keeps `Tracker & links`, with one stderr note; `fields` is `["key"]`, the `key:` frontmatter of an epic doc (a field
match wins; the section match is the fallback for a doc without one — it collides as soon as a sub-epic doc links its
parent there). `adopt --check` (with or without `--no-validate`) compares the store's own `ctx-store.json` with that
rule and prints one line per setting that differs, read-only:
  drift: resolve.<key_regex|section|fields> is <store value> in the store, <derived value> from <the env config|
  the epic template|the kit> —
  `python3 $BATON/context-db/bin/ctx_adapter.py adopt` (`--replace` when this store's ctx-store.json was edited here)
It has its own exit, 7 — not `behind`'s 6, whose remedy (a plain `adopt`) leaves a `ctx-store.json` edited here
alone and would loop; an `adopt` — `--replace` for a `ctx-store.json` edited here, which `init` keeps — writes the
derived rule and clears it. A store whose `ctx-store.json` is missing or unreadable reports no drift.
`sync-check.sh` (exit code only, at sync and session registration) warns on 7 and, when 7's stdout also carries a
`behind:` line, on behind too — so a store that is both is never read as current.

Behind — a full `adopt` also records, under the store's own ignored `state/` dir (`state/ctx-adapter/adopted-kit.json`
— `state/**` is in `ctx-store.json`'s own `ignore` list, so this is never a file `ctx` itself tracks or writes
through a verb): a digest of the kit's store settings and type schemas (`ctx-store.json` plus every `types/*.json`,
the same files `--settings`/`--types` hand `ctx init`), this kit's own release version (`.claude-plugin/plugin.json`'s
`version` — the field `kit_profile.plugin_install`/`kit-health.py`'s `kit_version` already read, reused here rather
than a second source), and, when `ctx init --upgrade` kept a locally edited store file (`differs`, exit 5, above),
the list of what it kept. `adopt --check` recomputes the digest and compares it with what is on record: a mismatch
is `behind`, exit 6 (`python3 $BATON/context-db/bin/ctx_adapter.py adopt` catches up) — unless the record names a
kit version strictly newer than this kit's own, in which case the store was adopted by a newer kit and this one is
the one out of date: one line `ahead: …` and exit 0, never `adopt`'s own advice, which would hand the store an
older kit's types. No recorded version, or one that does not parse, compares as unknown and falls back to `behind`
like any other mismatch. A digest match with a recorded `kept` list still reports it — one `differs:` line per
file, exit 5 — a kept file does not stop being a local edit just because nothing else about the store moved. No
record at all (a store adopted before any of this existed) is the least surprising case to treat as `behind`: one
plain `adopt` run (no `--check`) brings the record current, kept list, version and all. `adopt --check --no-validate`
answers the same `behind`/`ahead`/`differs` lines from the record alone, skipping `ctx validate` entirely — it needs
no ctx executable at all, so it can never take long or time out; "is this an adopted store" is then a file test
(the store's own `ctx-store.json` at the content root) rather than ctx's own answer, the one exception named above.
The same version record
also guards a plain `adopt`: one whose own kit is older than what the store last recorded refuses outright (exit
2, naming both versions, `--replace` overrides) rather than hand the store an older release's types — ctx-store's
own `init --upgrade` (0.8.0 on) never writes a type schema at a lower version than the installed one either: it keeps
it and reports it `kept: <file> (version N installed, M offered)` (`downgraded` in --json), handled like any kept file
below; this guard is the kit-version one, and refuses before `init` runs at all.

Hooks — `hook <name>` is what `hooks/hooks.json` (plugin) and `settings.json` (clone) run, with Claude Code's hook
JSON on stdin. Every hook is a silent no-op (exit 0, no output) when ctx is not installed, when no store is named
or found, or when anything in the adapter itself fails, so a machine that has not adopted ctx-store sees nothing:

  pre-tool-use         a Write/Edit/MultiEdit/NotebookEdit of a `*.md` doc under an adopted content root → deny,
                       naming the ctx tool to use instead; exempt: the index's skip dirs (bin _templates sessions
                       handoff memory state), dot dirs, the generated catalogs and what the kit's store settings
                       ignore. Anything else, or any error: no decision. Also, with no ctx needed: a work call
                       (any tool the hook's matcher names: Bash, the file writes, Agent, MCP) of a session
                       whose lane holds the lease `<scope>`, or of a session that works the epic `<scope>` unless its row says `role: orchestrator` (a subagent always),
                       while `state/swarm/STOP-<scope>` exists (`lease.py stop`) → deny with the reason; the outbox
                       send, inbox drain, ack, lease release and ending a task stay allowed. With no STOP file a
                       call that writes no file and is no post candidate exits before any store read. A post
                       candidate (`gh pr|issue` create/comment/edit/review/merge/close/reopen, a `gh api` write,
                       `gh release create|edit`, `git commit`, a GitHub or Slack MCP tool that writes) is linted
                       before it leaves (outbound_lint.py `extract` + `check_post`): a secret shape, an AI
                       attribution line or a chat send that is not a draft (unless `outbound.chat_send` is
                       `allow`) → deny naming the rule, never the token; a local path, a bare tracker key, a
                       missing session footer on a new PR, a chat format hit, or a text it could not read (a
                       body from another program's output, `$VAR`/`$(…)`, a missing file, a command that does
                       not parse) → `additionalContext` warnings ("not checked"), the call goes through; any
                       error in the lint → the call goes through and one hooks.log line
  post-tool-use        a Write/Edit under the content root → `ctx validate --changed --adopt`; a finding (exit 3)
                       comes back as `{"systemMessage": …}`; any exit but 0 or
                       NO_STORE (or a timeout) comes back as `ctx validate did not run: …`. Also run after a write
                       through a ctx MCP tool: a context-sync conflict an earlier pass left in the store
                       (ctx_sync.py's status file, #515) is prepended to — or is — the message, with or without ctx
  post-tool-use-async  the same trigger, or a write through a ctx MCP tool → `ctx touch --session <session_id>` (the
                       registry row `session register` stamped with the harness session id), then the kit's
                       catalogs INDEX.md (gen_index.py) and SESSION_INDEX.md (gen_sessions.py --no-archive) are
                       regenerated — with or without ctx — then one context-sync pass (`ctx_sync.py run`: commit,
                       pull --rebase, push, when the store is its own git repository with a remote; docs/context-sync.md);
                       a failure goes to the scratch dir's hooks.log only
  brief-registry       SessionStart startup|resume|clear → `ctx brief --registry`, byte-budgeted, led by the pending
                       context-sync conflict line when there is one (the pull itself is the hook entry before it,
                       `ctx_sync.py run --no-push`)
  brief-session        SessionStart compact → one owner line ("compacted — re-grounded from sessions/<name> and epic
                       <epic key>", the session row's own `epic:` frontmatter value verbatim, or "and no
                       context doc" when the row carries no `epic:` field at all), then `ctx brief --session
                       <session_id>` re-budgeted by this adapter — its frontmatter cut to
                       `session`/`epic`/`working_on`/`responsibilities` (`stats`, `heartbeat`, `session_id`,
                       `ref`, `updated` and the `sections` summary dropped outright, the fields a 2026-10-01
                       gap report found eating the budget before the body), its preamble (the `# Session:
                       <name>` title and the template's HTML comment, when that is all the preamble is — real
                       text there is kept) dropped, and its `##` sections led by `SECTION_PRIORITY` when
                       present, each priority section given its heading and head (`SECTION_HEAD_LINES`) before
                       any of them gets more — within `BRIEF_BUDGET`. Both are written and flushed to
                       stdout before any context-doc lookup is even attempted: only once they are on stdout
                       does this try to resolve the context doc the `epic:` field names through the store's
                       own `resolve` rule, then — when one resolved — fetch its key and the head of its
                       *Remaining work*, within a separate `EPIC_BUDGET`. Any of this adapter's own text cut to
                       fit a budget ends with a marker naming the doc to read for the rest, not a `--budget`
                       flag the hook's own reader has no way to raise. The whole hook has `COMPACT_DEADLINE`
                       seconds (under the hooks' own 10s `timeout`); the context-doc lookups (`resolve`/
                       `get`) run only while more than 1.5s of it remain before each one starts, every
                       one of them capped at `min(EPIC_LOOKUP_TIMEOUT, remaining)` recomputed right before
                       that call, never a single value reused across more than one — skipped or timed out, one
                       line `context doc: skipped (hook deadline)` stands in for that tail

The Bash route `ctx <verb> …` (the fallback when the ctx MCP tools are absent or fail) never reaches that hook, so
after a successful write verb (log, str_replace, insert, create, fm, new, move, rename, delete, maintain, migrate)
it runs the same sync pass itself: commit + push, the pass's one line (`pushed …`, `push pending …`, `conflict: …`)
on stderr, silent when sync is off or the store is not its own git repository. A sync failure never changes the
exit status; reads are untouched; `CTX_ADAPTER_NO_SYNC=1` skips the pass.

`maintain` also rotates a `type: log` doc's `log_section:` (log_rotate.py): ctx-store's own pass rotates only the
section its type schema names, and the kit's `log` type names none, so an oversized log doc with a `log_section:
<heading>` frontmatter field has that section's oldest entries moved to `archive/<folder>-<slug>-log.md` first — by
the Bash route just before ctx's pass, by the PostToolUse hook right after a `ctx_maintain` MCP call (its lines go to
the hooks log). The entries leave the source through ctx's own `str_replace`, under ctx's lock, so an entry appended
meanwhile is kept and a changed block is refused and retried next pass. `maintain` takes no options of its own
(no dry-run, no single-doc key): a command line with anything beyond `--json`, `--stdin` and `--now <ts>` is ctx's to
refuse and rotates nothing, `--store` names a store this pass cannot rotate, and `--json` sends the lines to stderr.
An oversized log doc without the field is named on stdout with the add-the-field hint.

The store a call names: `CTX_STORE` when set (ctx reads it itself), else `--store <content root>`
(kit_profile.context_root()) — a write always names its store. `adopt` and `pre-tool-use` always name the content root.

  python3 ctx_adapter.py version          # the pinned version, `api <CTX_API>` on a second line, `sha256
                                           # <CTX_WHEEL_SHA256>` on a third
  python3 ctx_adapter.py where            # the ctx executable; exit 1 when not installed
  python3 ctx_adapter.py install          # fetch the pinned release from PyPI into the pinned location (no-op when
                                           # present); exit 2, nothing installed, on a digest mismatch or no network
  python3 ctx_adapter.py pin              # the version and wheel sha256 `install` recorded at the pinned location;
                                           # exit 1 when nothing is installed or the copy predates this check
  python3 ctx_adapter.py adopt [--check [--no-validate]] [--replace]  # ctx init with the kit's settings; --check
                                           # only reports; --check --no-validate skips the whole-store `ctx
                                           # validate` and only compares the recorded digest — cheap, never touches ctx
  python3 ctx_adapter.py mcp              # the ctx MCP server on the store; each write tool call names its own `actor`
                                           # (the caller's registered session name) — MCP_ACTOR (or CTX_ACTOR) is
                                           # only the floor for a write that names none
  python3 ctx_adapter.py mcp-json <file>  # add that server to a .mcp.json (clone installs; never replaces an entry)
  python3 ctx_adapter.py ctx <verb> …     # run one ctx verb on the store (the Bash route when the MCP tools are absent);
                                           # CTX_ACTOR defaults to the registered session name when one is on file
  python3 ctx_adapter.py hook <name>      # one of the hooks above; hook JSON on stdin

Exit codes: 0 ok (one line `ahead: …` when `--check` finds the store last adopted by a newer kit than this one) ·
1 not installed · 2 usage or I/O error, one stderr line (a plain `adopt` also refuses this way, leaving the store
untouched, when the record names a kit version newer than this one's — `--replace` overrides it; `--no-validate`
without `--check` is the same usage error) · 3 adopted, with validation findings — a store that is also behind
still prints its own `behind:` and `drift:` lines alongside the findings, same exit code · 4 not adopted (`adopt --check`;
`--no-validate` answers this from a `ctx-store.json` file test at the content root rather than asking ctx) · 5
adopted, but a store file differs from the kit's — kept, one `differs:` line per file (`adopt --replace` takes the
kit's); `--check` reports the same files from its own record rather than re-running `ctx init` · 6 adopted, but the
store's recorded digest of the kit's settings/types is missing or stale, and no newer-kit record explains the gap
(`adopt --check` only — a plain `adopt` records a fresh one; `--no-validate` skips `ctx validate` entirely and only
compares the record, so findings cannot occur there — 0/5/6/7 still answer, and it never touches ctx) · 7 adopted,
but the store's own `ctx-store.json` carries a `resolve` rule other than the one derived here, one `drift:` line per
setting (`adopt --check` only; a store that is also behind prints both line kinds, `behind:` first, and answers 7;
the remedy is `adopt`, or `adopt --replace` when that file was edited here and `init` kept it). Precedence
when more than one would apply: 3 over 7 over 6 over 5 over 0. `ctx` and `mcp` exit as ctx does.
A hook always exits 0. Stdlib only.
"""
from __future__ import annotations
import os
import sys

_RAW_STDIN: str | None = None  # the hook input the fast path below already read, for `_payload` to reuse


def _post_candidate(data: dict) -> bool:
    """One cheap test on the tool name or the command text: could this call post something (a `gh api` write, a
    `gh pr|issue` create/comment/edit/review/merge/close/reopen, `gh release create|edit`, a `git commit`, a GitHub
    or Slack MCP tool whose name says it writes)? A false yes costs the full hook's start; a false no lets a post
    through unlinted, so the test is wide and `outbound_lint.extract` decides: a matched call is a post it reads,
    positively no post, or "not checked". The pattern is outbound_lint's `POST_CANDIDATE_RE` and `MCP_WRITE_RE`
    (a test holds them equal), copied so a call that is no post imports nothing; it reads in linear time, so a
    long command full of `git ` words costs no more here than an ordinary one. `re` is loaded by `json`."""
    import re
    name = data.get("tool_name")
    if not isinstance(name, str):
        return False
    if name.startswith("mcp__"):
        low = name.lower()
        return ("github" in low or "slack" in low) and bool(re.search(_MCP_WRITE, low.rsplit("__", 1)[-1]))
    if name != "Bash":
        return False
    ti = data.get("tool_input")
    cmd = ti.get("command") if isinstance(ti, dict) else None
    return isinstance(cmd, str) and bool(re.search(_POST_RE, cmd.replace("\\\n", "")))


# outbound_lint's `POST_CANDIDATE_RE` written out: its pieces (`_GH_API_AT`, `_GH_PR_AT`, `_GIT_AT`) have their one
# home there, and importing it here would load the lint on every call (a test holds the two strings equal).
_POST_RE = (r"(?<![\w.-])gh\s+(?!\s)(?:api\b(?:(?!(?<![\w.-])gh\s+api\b)[^\n])*?(?:\s-[fFX]|\s--(?:field|"
            r"raw-field|input|method)\b|\bgraphql\b)|(?:pr|issue)\s+(?!\s)(?:(?:(?!(?<![\w.-])gh\s+(?:pr|"
            r"issue)\s)[^\n;&|])*\s)?(?:create|comment|edit|review|merge|close|reopen)\b|release\s+(?:create|"
            r"edit)\b)|(?<![\w.-])git\b(?:(?!(?<![\w.-])git\b)[^\n])*?\bcommit\b")
_MCP_WRITE = (r"(?:^|_)(?:create|add|update|submit|send|post|reply|push|merge|schedule|comment|edit|"
              r"write|draft|review)(?:_|$)")


def _fast_pre_tool_use() -> None:
    """The PreToolUse hook runs on every work call, so its no-STOP path must cost little more than the interpreter's
    start. Before any heavy import: when the tool writes no file, is no post candidate (`_post_candidate`) and no
    `state/swarm/STOP-*` file exists, exit 0 with no output. Anything it cannot settle from the environment (an unusual content-root layout, bad input) falls
    through to the full hook, which decides the same way. The root rule below is the cheap cases of
    `kit_profile.context_root()`: `CONTEXT_ROOT`, the `.context/` beside the kit, `CLAUDE_PROJECT_DIR`."""
    global _RAW_STDIN
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return
        _RAW_STDIN = sys.stdin.read()
        import json
        data = json.loads(_RAW_STDIN or "{}")
        if not isinstance(data, dict) or data.get("tool_name") in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            return
        if _post_candidate(data):
            return  # a post: the full hook lints it (outbound_lint.py)
        root = os.environ.get("CONTEXT_ROOT", "").strip()
        if not root:
            kit = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
            for base in (os.path.dirname(kit), os.path.dirname(os.path.dirname(kit))):
                if os.path.isdir(os.path.join(base, ".context")):
                    root = os.path.join(base, ".context")
                    break
            else:
                proj = os.environ.get("CLAUDE_PROJECT_DIR", "").strip()
                if not (proj and os.path.isdir(os.path.join(proj, ".context"))):
                    return
                root = os.path.join(proj, ".context")
        try:
            with os.scandir(os.path.join(root, "state", "swarm")) as it:
                if any(e.name.startswith("STOP-") for e in it):
                    return
        except FileNotFoundError:
            pass
    except Exception:  # noqa: BLE001 — a hook never fails the session; the full hook decides
        return
    sys.exit(0)


if __name__ == "__main__" and sys.argv[1:3] == ["hook", "pre-tool-use"]:
    _fast_pre_tool_use()

import argparse
import contextlib
import fnmatch
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

CTX_VERSION = "0.8.1"  # the ctx-store release (its PyPI version) the kit's adapters are written against — bump here only
CTX_WHEEL_SHA256 = "4d9f5a984a05608aa9c37297b9caffa69a5c7e5f109b772568bf0a625682eb5e"  # sha256 of that release's
                         # `py3-none-any` wheel on PyPI — bump together with CTX_VERSION, from the downloaded file's
                         # own hash (`sha256sum ctx_store-<version>-py3-none-any.whl`), never from PyPI's JSON alone:
                         # that digest comes from the same server as the file, so it cannot be the pin
CTX_API = 1            # the ctx API `ctx --version` must report (its `(api N)` suffix) — bump only alongside a
                         # verb/output change the adapter now relies on; `ctx_adapter.py version`'s second line
                         # exposes it so kit-health can catch a pinned install answering a different one
CTX_REPO = "https://github.com/MdaaaaO/ctx-store"  # the upstream project (named, not fetched: `install` reads PyPI)
CTX_PYPI_JSON = "https://pypi.org/pypi/ctx-store/{version}/json"  # PyPI's JSON API for one release: its file list
KEPT_OLDER = re.compile(r"^(.+?) \(version (\d+) installed, (\d+) offered\)$")  # 0.8.0: a kept newer type
WHEEL_TAG = "-py3-none-any.whl"  # the one wheel `install` takes: pure Python, any interpreter, any platform
WHEEL_MAX_BYTES = 50 * 1024 * 1024  # a download larger than this is refused before it is hashed (the wheel is ~80KB)
BRIEF_BUDGET = 2048     # bytes of a SessionStart brief (ctx's default is 4096; the start of a session is prime context)
EPIC_BUDGET = 600       # bytes of a compact brief's context-doc tail (its key plus the head of its Remaining work)
REMAINING_WORK_HEAD = 8  # lines of a context doc's Remaining work section a compact brief carries
SESSION_RAW_BUDGET = 65536  # bytes `ctx brief --session --full` may answer with before this adapter filters and
                            # re-budgets it itself — large enough that no ordinary session doc is cut before that
EPIC_LOOKUP_TIMEOUT = 3  # seconds either extra ctx call (resolve, get) a compact brief makes may take: the session
                         # brief itself already has HOOK_TIMEOUT; these two are nice-to-have, not worth the same wait
SESSION_BRIEF_KEEP = ("session", "epic", "working_on", "responsibilities")  # the rest of a session doc's
    # frontmatter (stats, heartbeat, session_id, ref, updated) is what a 2026-10-01 gap report measured eating a
    # compact brief's budget before the body ever got any; this adapter keeps only these four fields, in this order
RESPONSIBILITIES_MAX = 160  # characters of a kept `responsibilities` field a compact brief carries
SECTION_PRIORITY = ("Open PRs", "Open decisions", "Assumptions", "Owns", "Worktrees")  # a compact brief's body
                    # leads with these `##` sections, in this order, when present; every other section (there may
                    # be none) keeps its original relative order after them
SECTION_HEAD_LINES = 4  # non-blank lines of a priority section, after its heading, a compact brief's first pass
                        # gives every one of them that is present, before its second pass spends whatever budget
                        # is left filling in further lines — the fix for a long first section spending a cut
                        # brief's whole budget before a later priority section ever got to show anything
SESSION_FM_LINE_KEYS = {"session", "session_id", "ref", "status", "epic", "repos", "working_on",
                        "responsibilities", "stats", "registered", "heartbeat", "updated", "sections"}  # every line `ctx brief`
    # prints between a session doc's header and its body: its frontmatter fields plus the derived `sections: …`
    # summary line, both in the same "key: value" shape — the set this adapter's parser recognises and stops at
HOOK_TIMEOUT = 8        # seconds one ctx call may take inside a hook (the hook entries allow 10)
COMPACT_DEADLINE = 8    # seconds the whole brief-session hook may spend, start to finish (also under the hooks'
                        # own 10s "timeout" in hooks/hooks.json and settings.json, with a margin a slow
                        # process-start or lock wait can eat into): a compact brief used to make up to four ctx
                        # calls in a row with no shared budget, so a harness kill could lose even the owner
                        # line and session brief it had already finished computing — this bounds the whole
                        # hook and the owner line plus session brief are flushed to stdout as soon as they are
                        # ready, so only a skipped context-doc lookup is ever at risk
LOCK_TIMEOUT = "3"      # CTX_LOCK_TIMEOUT for a hook's ctx call unless the user set one: a held lock must not stall a tool
MESSAGE_MAX = 1000      # characters of validate findings returned as the systemMessage
SYNC_NET_TIMEOUT = 20   # seconds one fetch or push of the context-sync pass may take inside the async hook (120 s entry:
                        # fetch + rebase + validate + push, with the two non-fast-forward retries, fit with room)
SYNC_LOCK_WAIT = 8      # seconds that pass waits for another session's pass on the same store before leaving it to it
WRITE_VERBS = ("log", "str_replace", "insert", "create", "fm", "new", "move", "rename", "delete", "maintain", "migrate",
               "memory")  # the `ctx <verb>` calls that change the store (`memory` writes it from stdin): each gets a
                          # catalog refresh and a sync pass (`_sync_after_write`)
CTX_VALUE_OPTIONS = ("--store", "--now")  # ctx's global options that take the next argument as their value
FILE_WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")  # the tools whose call can write a store doc
CONTEXT_TOOLS = ("file_path", "notebook_path")  # the tool_input fields that name the file a Write/Edit/NotebookEdit changed
BIN = Path(__file__).resolve().parent
KIT_ROOT = BIN.parent.parent  # context-db/bin -> context-db -> the kit root, where .claude-plugin/plugin.json lives
ENGINE_TEMPLATES = BIN.parent / "_templates"  # the engine's own doc templates (an env store may override one)
STORE_DATA = BIN.parent / "ctx-store"  # the kit's store settings + type schemas, handed to `ctx init` by `adopt`
ADOPT_TIMEOUT = 300     # seconds `adopt` gives one ctx call (a whole-store validate; not a hook)
INSTALL_TIMEOUT = 120   # seconds `install` gives the whole PyPI fetch, JSON and wheel (setup.sh runs it unattended)
MCP_ACTOR = "claude"    # CTX_ACTOR of the MCP server unless the user set one: the audit rows of the model's writes
# A write through the ctx MCP server's tools (plugin: mcp__plugin_<plugin>_ctx__…, a clone's .mcp.json: mcp__ctx__…).
CTX_WRITE_TOOL = re.compile(r"^mcp__(?:\w[\w-]*_)?ctx__ctx_(?:create|str_replace|insert|delete|rename|log|fm|new|move|maintain|migrate)$")
DENY_HINT = ("write it through the ctx tools instead: `ctx_str_replace` (one exact string), `ctx_insert` (after a line), "
             "`ctx_log` (a Session-log line), `ctx_fm` (a frontmatter field), `ctx_create` (the whole text), `ctx_new` "
             "(a new doc) — from Bash: `python3 $BATON/context-db/bin/ctx_adapter.py ctx <verb> …` (`ctx help <verb>`)")


def pinned_dir(version: str = CTX_VERSION) -> Path:
    cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(cache) / "ai-baton-kit" / "ctx-store" / version


def _usable(p: Path) -> bool:
    return p.is_file() and os.access(p, os.X_OK)


def resolve() -> tuple[Path | None, str]:
    """(the ctx executable, "") or (None, why not) — `$KIT_CTX`, else the pinned install."""
    override = os.environ.get("KIT_CTX", "").strip()
    if override:
        p = Path(override).expanduser()
        return (p, "") if _usable(p) else (None, f"KIT_CTX={override} is not an executable file")
    p = pinned_dir() / "ctx"
    if _usable(p):
        return p, ""
    return None, (f"ctx-store {CTX_VERSION} is not installed ({p}) — run `python3 {Path(__file__).name} install`, "
                  "or set KIT_CTX to a ctx executable")


PIN_STATUS_NAME = ".pin-status.json"  # beside the pinned `ctx`: what `install` found when it fetched this copy
# The program that runs the package in the directory given as the first argument, always under `-I`: the import path
# then holds that directory and the standard library, nothing of the caller's (working directory, PYTHONPATH, user
# site-packages), on every Python the kit supports (PYTHONSAFEPATH is 3.11+). `sys` is built in, so the directory is in
# front before the first module file loads.
START = ("import sys; sys.path.insert(0, sys.argv.pop(1)); import runpy; "
         'runpy.run_module("ctxstore", run_name="__main__", alter_sys=True)')
SHIM_MARK = "# ctx: ctx-store "  # the second line of every starter `install` wrote, whichever kit wrote it
SHIM = """#!/bin/sh
# ctx: ctx-store {version}, unpacked from {wheel} (sha256 {sha256}) by ai-baton's
# `ctx_adapter.py install`. It runs the unpacked wheel beside this file, so it needs no pip, venv or git.
# Generated: remove this directory and run `install` again rather than edit it.
p=$0
while [ -h "$p" ]; do
  l=$(readlink -- "$p")
  case $l in /*) p=$l ;; *) p=$(dirname -- "$p")/$l ;; esac
done
d=$(CDPATH= cd -P -- "$(dirname -- "$p")" && pwd -P) || exit 127
exec python3 -I -c '{start}' "$d" "$@"
"""


def _unpacked(ctx: Path) -> Path | None:
    """The starter behind `ctx` (symlinks followed) when it is one `install` wrote beside the package it unpacked, else
    None: any other executable `KIT_CTX` names is the user's own and runs as it is."""
    try:
        real = ctx.resolve()
        if (real.parent / "ctxstore" / "__main__.py").is_file() and SHIM_MARK in real.read_text(encoding="utf-8"):
            return real
    except (OSError, UnicodeDecodeError):
        pass
    return None


def _argv(ctx: Path) -> list[str]:
    """The command that starts `ctx`. An unpacked copy is started here, isolated, and never through the starter on
    disk: that file is the text of the kit that installed the copy, which may be an older one."""
    starter = _unpacked(ctx)
    return [sys.executable, "-I", "-c", START, str(starter.parent)] if starter else [str(ctx)]


def _refresh_starter(ctx: Path) -> None:
    """Rewrite the starter of an unpacked copy when it is not this kit's `SHIM` (the kit moved, the pin did not), so
    nobody who runs the path itself gets an older one. Atomic; OSError when it cannot be written."""
    starter = _unpacked(ctx)
    if starter is None:
        return
    rec = pin_status(starter.parent) or {}
    want = SHIM.format(version=rec.get("version") or CTX_VERSION, wheel=rec.get("wheel") or "an unrecorded wheel",
                       sha256=rec.get("sha256") or "unrecorded", start=START)
    if starter.read_text(encoding="utf-8") != want:
        sys.path.insert(0, str(BIN))
        from fsutil import atomic_write  # same dir
        atomic_write(str(starter), want)  # it keeps the file's mode, so the starter stays executable


def _write_pin_status(dest: Path, version: str, wheel: str, sha256: str) -> None:
    """Record, next to the pinned `ctx`, the release `install` unpacked there and the sha256 of the wheel it came
    from (equal to the pin, or `install` would have refused it) — atomically (temp file, then `os.replace`), so
    `pin_status` never reads a half-written file."""
    data = {"version": version, "wheel": wheel, "sha256": sha256}
    fd, tmp = tempfile.mkstemp(prefix=".pin-status-", suffix=".json.tmp", dir=str(dest))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, dest / PIN_STATUS_NAME)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def pin_status(dest: Path | None = None) -> dict | None:
    """The `{version, wheel, sha256}` record `install` wrote for the copy at `dest` (default: the pinned location
    for `CTX_VERSION`) — None when there is no copy there, or none this check can read (a record without a wheel
    digest predates it)."""
    dest = dest or pinned_dir()
    try:
        data = json.loads((dest / PIN_STATUS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("sha256") else None


def _fetch(url: str, deadline: float, what: str) -> bytes:
    """GET `url` with the standard library, all of it before `deadline` (time.monotonic()), at most WHEEL_MAX_BYTES.
    Every failure is an OSError fit to print: setup.sh runs `install` unattended, so a stalled network must fail,
    never hang — each read waits at most the time left, and the deadline is checked again between reads."""
    import http.client  # imported here, not at the top: every hook loads this module, and only `install` fetches
    import socket
    import urllib.error
    import urllib.request

    def stalled() -> OSError:
        return OSError(f"fetching {what} did not finish within {INSTALL_TIMEOUT}s (network stalled?)")
    left = deadline - time.monotonic()
    if left <= 0:
        raise stalled()
    req = urllib.request.Request(url, headers={"User-Agent": "ai-baton ctx_adapter.py"})
    chunks, size = [], 0
    try:
        with urllib.request.urlopen(req, timeout=left) as r:  # noqa: S310 — the result is checked against the pin
            while True:
                if time.monotonic() >= deadline:
                    raise stalled()
                chunk = r.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > WHEEL_MAX_BYTES:
                    raise OSError(f"{what} is larger than {WHEEL_MAX_BYTES} bytes — refusing to install")
                chunks.append(chunk)
    except (socket.timeout, TimeoutError):
        raise stalled() from None
    except urllib.error.URLError as e:  # an HTTPError (404, 503, …) is one too
        if isinstance(e, urllib.error.HTTPError):
            e.close()  # it holds the response open
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            raise stalled() from None
        raise OSError(f"fetching {what} failed: {getattr(e, 'code', None) or ''} {e.reason}".replace("  ", " ")) from None
    except http.client.HTTPException as e:  # a truncated or malformed response
        raise OSError(f"fetching {what} failed: {type(e).__name__} {e}") from None
    return b"".join(chunks)


def _wheel_url(index: str, version: str, deadline: float) -> tuple[str, str]:
    """(file name, URL) of the release's `py3-none-any` wheel, read from PyPI's JSON for it (`index`). Only the URL
    is taken from there: the digest the JSON also lists is never the pin (see CTX_WHEEL_SHA256)."""
    raw = _fetch(index, deadline, f"PyPI's file list for ctx-store {version}")
    try:
        files = json.loads(raw.decode("utf-8"))["urls"]
        wheels = [(f["filename"], f["url"]) for f in files
                  if isinstance(f, dict) and str(f.get("filename", "")).endswith(WHEEL_TAG) and f.get("url")]
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise OSError(f"PyPI's file list for ctx-store {version} ({index}) is not the JSON it should be") from None
    if not wheels:
        raise OSError(f"PyPI lists no {WHEEL_TAG.lstrip('-')} wheel for ctx-store {version} ({index}) — "
                      "refusing to install anything else")
    return wheels[0]


def _unpack_wheel(data: bytes, dest: Path) -> None:
    """Unzip a wheel into `dest`, refusing the whole wheel — before anything is written — when any member's path is
    absolute or would land outside `dest` (zip slip). A wheel is a zip of plain files, so nothing else is needed."""
    import io  # imported here for the same reason as `_fetch`'s
    import zipfile
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise OSError(f"the wheel is not a zip file: {e}") from None
    with zf:
        members = zf.infolist()
        root = dest.resolve()
        for m in members:
            name = m.filename
            parts = PurePosixPath(name).parts
            if (name.startswith(("/", "\\")) or "\\" in name or re.match(r"[A-Za-z]:", name) or ".." in parts
                    or not (root / name).resolve().is_relative_to(root)):
                raise OSError(f"wheel member {name!r} is absolute or escapes the install directory — "
                              "refusing to install")
        for m in members:
            target = dest / m.filename
            if m.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(m) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def install(version: str = CTX_VERSION, sha256: str = CTX_WHEEL_SHA256, dest: Path | None = None,
            index: str = CTX_PYPI_JSON) -> Path:
    """Fetch ctx-store `version` from PyPI into `dest` (default: the pinned location): PyPI's JSON for that release
    (`index`) names its `py3-none-any` wheel; the wheel's own sha256 must equal `sha256` (the pin), or nothing is
    installed and the error names both digests. The wheel is unzipped (`_unpack_wheel`, zip-slip refused) into a
    temporary sibling, a `ctx` shim (`SHIM`) is written beside it, `ctx --version` must report `version`, the
    record (`_write_pin_status`) is written, and only then is the directory renamed into place, so an interrupted
    fetch never leaves a half copy the resolver would take. The whole fetch has INSTALL_TIMEOUT seconds; every
    failure is an OSError. Already present: nothing is fetched or re-checked and no record is written (a stale cache is
    kit-health's `pin` line to catch, see `ctx_pin_check` in kit-health.py — its fix removes the copy first); only a
    starter an older kit left there is replaced (`_refresh_starter`)."""
    dest = dest or pinned_dir(version)
    if _usable(dest / "ctx"):
        _refresh_starter(dest / "ctx")
        return dest
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        raise OSError(f"no wheel digest is pinned for ctx-store {version} (CTX_WHEEL_SHA256 is {sha256!r}) — "
                      "refusing to install a wheel nothing vouches for")
    deadline = time.monotonic() + INSTALL_TIMEOUT
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".fetch-", dir=dest.parent))
    try:
        name, url = _wheel_url(index.format(version=version), version, deadline)
        data = _fetch(url, deadline, name)
        got = hashlib.sha256(data).hexdigest()
        if got != sha256:
            raise OSError(f"{name} has sha256 {got}, not the pinned {sha256} — the file on PyPI is not the one the "
                          "kit was pinned to; refusing to install")
        src = tmp / "ctx-store"
        src.mkdir()
        _unpack_wheel(data, src)
        if not (src / "ctxstore" / "__main__.py").is_file():
            raise OSError(f"{name} has no ctxstore/__main__.py — not a ctx-store wheel")
        shim = src / "ctx"
        shim.write_text(SHIM.format(version=version, wheel=name, sha256=got, start=START), encoding="utf-8")
        shim.chmod(0o755)
        v = subprocess.run([str(shim), "--version"], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
        if v.returncode != 0 or version not in v.stdout.split():
            raise OSError(f"the fetched ctx reports {v.stdout.strip() or v.stderr.strip()!r}, not {version}")
        _write_pin_status(src, version=version, wheel=name, sha256=got)
        try:
            os.replace(src, dest)
        except OSError:
            if not _usable(dest / "ctx"):  # a concurrent install won the rename: theirs is as good as ours
                raise
            return dest  # theirs stands, record included
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return dest


# ── adopt ───────────────────────────────────────────────────────────────────────────────────────────────────────
def _code(r: subprocess.CompletedProcess) -> str:
    """The error code of a failed ctx call (`NO_STORE`, `NO_SUCH_DOC`, …), "" when there is none."""
    m = re.match(r"[A-Z_]+", r.stderr.strip())
    return m.group(0) if m and r.returncode != 0 else ""


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


ADOPT_DIGEST_REL = Path("state") / "ctx-adapter" / "adopted-kit.json"  # under the store's own ignored `state/**`
    # (ctx-store.json's `ignore` list) — a record this adapter owns, never a file `ctx` tracks or writes through a verb


def _kit_data_digest() -> str:
    """sha256 over the kit's store settings (`ctx-store.json`) and every type schema under `STORE_DATA/types`,
    one relative name then its bytes, types sorted by filename — the same files `adopt` hands `ctx init`
    (`--settings`/`--types`), so a kit release that edits either changes this digest.
    `adopt --check` compares it with what the last `adopt` on this store recorded (`_recorded_state`) to
    report the store `behind`, without re-running `ctx init` or touching a store file itself."""
    h = hashlib.sha256()
    h.update(b"ctx-store.json\0")
    h.update((STORE_DATA / "ctx-store.json").read_bytes())
    for p in sorted((STORE_DATA / "types").glob("*.json")):
        h.update(f"types/{p.name}\0".encode("utf-8"))
        h.update(p.read_bytes())
    return h.hexdigest()


def _epic_template_text() -> str:
    """The epic template a new context doc is scaffolded from: the env store's override
    (`reference/env/_templates/epic.md`, `kit_profile.template`) when it ships one, else the engine's own."""
    sys.path.insert(0, str(BIN))
    import kit_profile  # same dir
    path = kit_profile.template("epic") or ENGINE_TEMPLATES / "epic.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


TRACKER_SECTION = "Tracker & links"  # the shipped title of the epic template's tracker-links section


LINKS_HEADING = re.compile(r"(?:^|\s)(?:&|and)\s+links$", re.IGNORECASE)  # a heading that ends in `& links` / `and links`


def _configured_section() -> str:
    """The env config's `tracker.links_section` (the epic template's tracker-links heading, spelled as the
    template spells it) when it is a non-blank string, else ""."""
    sys.path.insert(0, str(BIN))
    import kit_profile  # same dir
    value = kit_profile.get("tracker.links_section")
    return value.strip() if isinstance(value, str) else ""


def _tracker_section(headings: list[str], configured: str = "") -> str:
    """The section a context doc lists its tracker links under: `configured` (the env config's
    `tracker.links_section`) when set, else the first `## ` heading that ends in `& links` (`and` for `&`
    allowed, case-insensitive), as the template spells it — the shipped `Tracker & links`, or one an environment
    names after its tracker. None matches — an env template that dropped or renamed it — falls back to the
    shipped title, never to whichever heading comes first, with one stderr note: `ctx resolve` then matches a
    section the docs made from that template do not carry, which is the template's fault to fix."""
    if configured:
        return configured
    for h in headings:
        if LINKS_HEADING.search(re.sub(r"\s+", " ", h.strip())):
            return h.strip()
    print(f"ctx_adapter.py: the epic template has no `## {TRACKER_SECTION}` heading (nor another ending in "
          f"`& links`) — resolve.section stays `{TRACKER_SECTION}`; add the heading to the template, or set "
          "`tracker.links_section` in the env config", file=sys.stderr)
    return TRACKER_SECTION


def _resolve_rule() -> dict:
    """The `resolve` rule this store should carry: the kit's shipped one (`STORE_DATA/ctx-store.json`) with
    what the environment knows laid over it, so `ctx resolve <key>` finds the context doc in every environment.
    - `key_regex`: a `jira` tracker's own `tracker.key_regex` (the shape its keys have in this environment), when
      it is a valid regex. A `github` tracker keeps the shipped `<owner>/<repo>#<n>` shape: its `tracker.key_regex`
      reads the bare `#<n>` out of free text and cannot match the repo-qualified key a session's `epic:` field and a
      context doc's links carry; `none` has no keys to derive from.
    - `section`: the env config's `tracker.links_section`, else the epic template's (`_epic_template_text`)
      first `& links` heading (`_tracker_section`), where a doc lists its tracker links; the fallback match, since
      a doc linking its parent there matches the parent's key too. Picked by name, never by position: a template
      that dropped it keeps the shipped title.
    - `fields`: the shipped `["key"]` — a field match wins over a section match, and an epic doc's own `key:`
      frontmatter names exactly one doc per key."""
    sys.path.insert(0, str(BIN))
    import kit_profile  # same dir
    import type_template
    rule = dict(json.loads((STORE_DATA / "ctx-store.json").read_text(encoding="utf-8")).get("resolve") or {})
    rx = kit_profile.get("tracker.key_regex")
    if kit_profile.get("tracker.kind") == "jira" and isinstance(rx, str) and rx.strip():
        try:
            re.compile(rx)
            rule["key_regex"] = rx
        except re.error:
            pass  # a broken env regex must not break the store: the shipped shape stays, and kit-health names the config
    rule["section"] = _tracker_section(type_template.heading_list(_epic_template_text()), _configured_section())
    return rule


def _store_settings() -> dict:
    """The kit's `ctx-store.json` with `_resolve_rule()` in place of its generic `resolve` — what `adopt` hands
    `ctx init --settings`."""
    data = json.loads((STORE_DATA / "ctx-store.json").read_text(encoding="utf-8"))
    data["resolve"] = _resolve_rule()
    return data


def _resolve_drift(root: Path) -> list[str]:
    """One `drift:` line per `resolve` setting in the store's own `ctx-store.json` that differs from
    `_resolve_rule()` — the case where `ctx resolve <key>` answers `NO_SUCH_DOC` on a store whose rule predates
    the env config (or the env config moved since). Read-only; [] when the store file is missing or does not
    parse (not assessable here: `adopt` itself reports an unadopted store)."""
    try:
        have = json.loads((root / "ctx-store.json").read_text(encoding="utf-8")).get("resolve")
    except (OSError, ValueError, AttributeError):
        return []
    have = have if isinstance(have, dict) else {}
    shipped = json.loads((STORE_DATA / "ctx-store.json").read_text(encoding="utf-8")).get("resolve") or {}
    out = []
    for name, want in _resolve_rule().items():
        if have.get(name) != want:
            # where the derived value comes from: the env config only for a key_regex that differs from the
            # shipped one (a jira tracker's) and for a configured links section; the epic template for the
            # section otherwise; the kit for what it ships as is
            if name == "section":
                source = "the env config" if _configured_section() else "the epic template"
            else:
                source = "the kit" if want == shipped.get(name) else "the env config"
            out.append(f"drift: resolve.{name} is {json.dumps(have.get(name))} in the store, "
                       f"{json.dumps(want)} from {source} — `python3 $BATON/context-db/bin/ctx_adapter.py "
                       "adopt` (`--replace` when this store's ctx-store.json was edited here)")
    return out


def _parse_semver(text: str) -> tuple[int, ...] | None:
    """`'0.7.0'` / `'v0.7.0'` -> `(0, 7, 0)`; None for anything else (blank, a pre-release, a `+N` suffix) — a
    version that cannot be parsed compares as unknown, never numerically, both for this kit's own version and a
    recorded one (`adopt`'s version-skew check, below, falls back to `behind` rather than guess an ordering)."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text.strip())
    return tuple(int(x) for x in m.groups()) if m else None


def _kit_version() -> str:
    """This kit's own release version, `.claude-plugin/plugin.json`'s `version` field verbatim (e.g. `"0.7.0"`) —
    the same file `kit_profile.plugin_install`/`kit-health.py`'s `kit_version()` read for the same purpose,
    reused here rather than a second source; present on every install mode (plugin, clone, dev checkout), since
    the manifest ships in the kit itself. "" when the file is missing or does not parse — `_parse_semver("")` is
    None, so that compares as unknown, same as a store's own missing or unparseable record."""
    try:
        data = json.loads((KIT_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(data.get("version") or "")


def _adopt_state_path(root: Path) -> Path:
    return root / ADOPT_DIGEST_REL


def _kept_line(f: str, older: dict) -> str:
    """The one `differs:` line for a kept store file — `older` maps a file kept for a newer installed version to
    `(installed, offered)`. Shared by `adopt` and `_check_record` so the two never word it differently."""
    if f in older:
        return (f"differs: {f} — kept (the store has version {older[f][0]}, the kit offers {older[f][1]}); "
                "update the kit, or `ctx_adapter.py adopt --replace` to downgrade")
    return f"differs: {f} — kept (edited here); `ctx_adapter.py adopt --replace` takes the kit's"


def _write_adopt_digest(root: Path, kept: list[str] | None = None, older: dict | None = None) -> None:
    """Record `_kit_data_digest()`, this kit's own version (`_kit_version`) and, when `ctx init --upgrade` kept a
    locally edited store file this run (`kept`, the same list `adopt` already prints `differs:` lines for), that
    list too — under the store's ignored `state/` dir, atomically (temp file in the same directory, then
    `os.replace` — the same pattern as `_write_pin_status`). Called once a full `adopt` has actually run `ctx
    init`/`migrate --apply` (never on an early-return error), so the record always reflects settings and types
    `ctx` was just handed, whatever `ctx validate` finds in the docs afterwards — `kept` is recorded right
    alongside the digest, not hidden behind it, so a `--check` that finds the digest clean still sees a kept
    file: a kept file must not read as clean just because nothing else about the store moved since. `older`
    (`{file: (installed, offered)}`, the kept files that are a newer installed type version) is recorded as
    `kept_older` so `--check` words those lines exactly as the run that kept them did."""
    path = _adopt_state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {"digest": _kit_data_digest(), "version": _kit_version()}
    if kept:
        data["kept"] = list(kept)
        if older:
            data["kept_older"] = {f: list(v) for f, v in older.items() if f in kept}
    fd, tmp = tempfile.mkstemp(prefix=".adopted-kit-", suffix=".json.tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _recorded_state(root: Path) -> dict | None:
    """The `{digest, version, kept, kept_older}` the last `adopt` on this store recorded (`kept` only when it kept
    a file, `kept_older` only when one was kept for a newer installed version; older records carry neither, nor a
    `version`), or None — no record at all (a store adopted before this existed, or whose
    file does not parse). Either way `adopt --check` reports the store `behind` unless the record names a newer
    kit (see `adopt`): a missing record is the least surprising case to treat as behind, since one plain `adopt`
    run is all it takes to write a fresh one, and staying silent would mean a store that drifted from the kit
    right after this feature shipped goes unreported until something else happens to touch it."""
    try:
        data = json.loads(_adopt_state_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _check_record(root: Path) -> tuple[bool, bool, bool]:
    """Compare the store's recorded adopted-kit state (`_recorded_state`) with this kit's own
    (`_kit_data_digest`/`_kit_version`), printing the same `behind:`/`ahead:`/`differs:`/`drift:` line(s) either
    `adopt --check` or its cheap `--no-validate` sibling answers with, and returning `(behind, differs, drift)` for
    the caller's exit code. One implementation so the two readers can never disagree on
    wording. `drift` (the store's `resolve` rule is not the derived one) is its own flag because its remedy is not
    `behind`'s: a plain `adopt` leaves a `ctx-store.json` edited here alone, so it can loop on `--replace`."""
    rec = _recorded_state(root)
    if (rec or {}).get("digest") != _kit_data_digest():
        # the digest alone cannot tell "the kit moved on" from "a newer kit already adopted this store" — only
        # the recorded version can: strictly newer than this kit's own means this kit is the one behind, not the
        # store, so say that instead of pointing `adopt` at it (that would downgrade it)
        rec_version = str((rec or {}).get("version") or "")
        rec_v, own_v = _parse_semver(rec_version), _parse_semver(_kit_version())
        if rec_v is not None and own_v is not None and rec_v > own_v:
            print(f"ahead: the store was adopted by kit {rec_version} — this kit is {_kit_version() or 'unknown'}; "
                  "update the kit")
            return False, False, False
        print("behind: the store's settings or types predate the kit's — "
              "`python3 $BATON/context-db/bin/ctx_adapter.py adopt`")
        drift = _resolve_drift(root)
        for line in drift:
            print(line)
        return True, False, bool(drift)
    # the digest matches, but a store file `ctx init --upgrade` kept (edited here) at the last full `adopt`
    # still differs from the kit's own copy — a kept file does not stop being a local edit just because nothing
    # else about the store moved since
    kept = (rec or {}).get("kept") or []
    older = (rec or {}).get("kept_older")
    older = {f: v for f, v in older.items() if isinstance(v, list) and len(v) == 2} if isinstance(older, dict) else {}
    for f in kept:
        print(_kept_line(f, older))
    # the record is current, but the store's `resolve` rule may still not be the one the env config derives (the
    # env config moved since the last `adopt`, or the store file was edited): `ctx resolve` then misses the doc
    drift = _resolve_drift(root)
    for line in drift:
        print(line)
    return False, bool(kept), bool(drift)


def adopt(check: bool = False, replace: bool = False, no_validate: bool = False) -> int:
    root = _context_root()
    if not root.is_dir():
        print(f"ctx_adapter.py adopt: no content root at {root} — run setup.sh first", file=sys.stderr)
        return 2
    if no_validate:
        # the cheap mode (--check only, enforced by the CLI): a record comparison alone, never ctx — so it can
        # never take long or time out. "Is this an adopted store" is then a file test (the store's own
        # `ctx-store.json` at the content root), the one exception to the module header's own rule, instead of
        # asking ctx for `NO_STORE`
        if not (root / "ctx-store.json").is_file():
            print(f"not adopted: {root} is not a ctx store — run `python3 $BATON/context-db/bin/ctx_adapter.py adopt`")
            return 4
        behind, differs, drift = _check_record(root)
        return 7 if drift else 6 if behind else 5 if differs else 0
    ctx, why = resolve()
    if ctx is None:
        print(why, file=sys.stderr)
        return 1
    store = ["--store", str(root)]
    differs, blocked = False, []
    if not check and not replace:
        # a kit older than the one the store last recorded would hand it older types — since ctx-store 0.8.0
        # `init --upgrade` keeps a type at its higher installed version itself (reported `kept: … (version N
        # installed, M offered)`), but this adapter still refuses before `init` ever runs: the kit-version guard
        # is the earlier, louder one, and `--replace` is the one explicit way to downgrade
        rec_version = str((_recorded_state(root) or {}).get("version") or "")
        own_version = _kit_version()
        rec_v, own_v = _parse_semver(rec_version), _parse_semver(own_version)
        if rec_v is not None and own_v is not None and rec_v > own_v:
            print(f"ctx_adapter.py adopt: the store was last adopted by kit {rec_version}, newer than this kit "
                  f"({own_version or 'unknown'}) — `adopt --replace` to take the kit's types anyway", file=sys.stderr)
            return 2
    if check:
        r = _ctx(ctx, store, "validate", timeout=ADOPT_TIMEOUT)
        if _code(r) == "NO_STORE":
            print(f"not adopted: {root} is not a ctx store — run `python3 $BATON/context-db/bin/ctx_adapter.py adopt`")
            return 4
    else:
        with tempfile.TemporaryDirectory(prefix="ctx-adopt-") as tmp:
            settings = Path(tmp) / "ctx-store.json"
            settings.write_text(json.dumps(_store_settings(), indent=2) + "\n", encoding="utf-8")
            r = _ctx(ctx, store, "init", "--settings", str(settings), "--types", str(STORE_DATA / "types"),
                     "--replace" if replace else "--upgrade", timeout=ADOPT_TIMEOUT)
        if r.returncode != 0:
            print(f"ctx_adapter.py adopt: ctx init failed: {(_lines(r.stderr) or [f'exit {r.returncode}'])[0]}",
                  file=sys.stderr)
            return 2
        out = _lines(r.stdout)
        print((out or [f"ok: store {root}"])[0])
        # a `kept:` line is a store file edited here (it stays) or, since ctx-store 0.8.0, a type schema the store
        # holds at a higher version than the kit offers: `kept: <file> (version N installed, M offered)` — the
        # recorded name is always the bare file
        kept, older = [], {}
        for ln in out:
            if ln.startswith("kept:"):
                m = KEPT_OLDER.match(ln.split(":", 1)[1].strip())
                kept.append(m.group(1) if m else ln.split(":", 1)[1].strip())
                if m:
                    older[m.group(1)] = (m.group(2), m.group(3))
        differs = bool(kept)
        for f in kept:
            print(_kept_line(f, older))
        # a type the kit moved to a new schema version leaves its docs MIGRATION_PENDING, and ctx refuses writes to
        # those: bring them along now (ctx's migrations are idempotent; a doc it cannot migrate is a finding below)
        m = _ctx(ctx, store, "migrate", "--apply", timeout=ADOPT_TIMEOUT)
        for ln in _lines(m.stdout):
            print(f"migrated: {ln}")
        blocked = _lines(m.stderr) if m.returncode == 3 else []  # a doc invalid on its own cannot take the step
        if m.returncode not in (0, 3):
            print(f"ctx_adapter.py adopt: ctx migrate failed: {(_lines(m.stderr) or [f'exit {m.returncode}'])[0]}",
                  file=sys.stderr)
            return 2
        r = _ctx(ctx, store, "validate", timeout=ADOPT_TIMEOUT)
    if r.returncode not in (0, 3):
        print(f"ctx_adapter.py adopt: ctx validate failed: {(_lines(r.stderr) or [f'exit {r.returncode}'])[0]}",
              file=sys.stderr)
        return 2
    findings = _lines(r.stderr) if r.returncode == 3 else []
    print(f"store {root}: " + (_lines(r.stdout) or ["ok"])[0])
    for f in findings:
        print(f"finding: {f}")
    for f in [] if check else blocked:
        print(f"finding: migrate: {f} (fix the doc, then re-run adopt)")
    findings = findings + ([] if check else blocked)
    behind = drift = False
    if check:
        # a mismatch (including no record at all — see `_recorded_state`) usually says the store's settings or
        # types predate the kit's — `findings` (exit 3) still wins, then `drift` (7), `behind` (6), `differs` (5)
        behind, differs, drift = _check_record(root)
    else:
        a = _ctx(ctx, store, "validate", "--changed", "--adopt", timeout=ADOPT_TIMEOUT)
        print("adopt: " + ((_lines(a.stdout) or ["ok"])[0] if a.returncode in (0, 3) else
                           (_lines(a.stderr) or [f"exit {a.returncode}"])[0]))
        if a.returncode not in (0, 3):
            return 2
        try:
            _write_adopt_digest(root, kept, older)  # the init/migrate/validate flow above actually ran: the record is current
        except OSError as e:
            print(f"warn: could not record the adopted digest under state/ ({e}) — adopt --check will keep "
                  "reading this store as behind")
    return 3 if findings else 7 if drift else 6 if behind else 5 if differs else 0


# ── the MCP server and the Bash route ──────────────────────────────────────────────────────────────────────────
def _null_mcp(why: str) -> int:
    """An MCP server with no tools, for a project without a ctx or a content root: the plugin's server is started in
    every project, and a failed server there would be noise. It answers initialize, tools/list and ping."""
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if not isinstance(m, dict) or "id" not in m:
            continue  # a notification
        method = m.get("method")
        if method == "initialize":
            params = m.get("params") if isinstance(m.get("params"), dict) else {}
            res: dict = {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                         "serverInfo": {"name": "ctx", "version": "none"}, "instructions": why}
            out = {"jsonrpc": "2.0", "id": m["id"], "result": res}
        elif method in ("tools/list", "ping"):
            out = {"jsonrpc": "2.0", "id": m["id"], "result": {"tools": []} if method == "tools/list" else {}}
        else:
            out = {"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": f"{why}"}}
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()
    return 0


def run_ctx(args: list[str], mcp: bool = False) -> int:
    """Exec ctx on the store (`CTX_STORE`, else `--store <content root>`). The MCP server's own CTX_ACTOR default
    is MCP_ACTOR — a per-tool-call `actor` (the store's `mcp.actors` pattern) is what the owner rule and the audit
    row actually see, so this is only the floor for a write that names none. The Bash fallback
    (`ctx_adapter.py ctx <verb> …`) has no per-call actor, so it defaults CTX_ACTOR to this session's registered
    name (`kit_profile.py session-name`) when one is on file — an unregistered session still falls through to
    ctx's own default ($USER/$LOGNAME)."""
    ctx, why = resolve()
    root = _context_root()
    store = _store_args(root)
    if ctx is None or store is None:
        why = why or f"no content root at {root}"
        if mcp:
            return _null_mcp(f"ctx-store is not available here: {why}")
        print(f"ctx_adapter.py ctx: {why}", file=sys.stderr)
        return 1
    env = dict(os.environ)
    if mcp:
        env.setdefault("CTX_ACTOR", MCP_ACTOR)
    elif "CTX_ACTOR" not in env:
        sys.path.insert(0, str(BIN))
        import kit_profile  # same dir
        name = kit_profile.session_name()
        if name:
            env["CTX_ACTOR"] = name
    plan = _maintain_plan(args) if not mcp and _verb(args) == "maintain" and not {"-h", "--help"} & set(args) else None
    if plan is not None:  # --json keeps stdout a JSON document: the report lines go to stderr
        _rotate_logs(ctx, store, root, env, (lambda line: print(line, file=sys.stderr)) if plan["json"] else print,
                     plan["today"])
    sys.stdout.flush()
    cmd = [*_argv(ctx), *store, *args]
    if mcp or not _syncs_after(args, env):
        os.execve(cmd[0], cmd, env)
        return 0  # not reached
    rc = subprocess.run(cmd, env=env, check=False).returncode  # noqa: S603 — the resolved ctx
    if rc == 0:
        _sync_after_write(root)
    return 128 - rc if rc < 0 else rc  # a signal death is -N: exit 128+N like a shell, not 256-N


def _maintain_plan(args: list[str]) -> Optional[dict]:
    """What the kit's rotation may take from a `ctx maintain` command line: `{"today": <YYYY-MM-DD or None>,
    "json": <bool>}`, or None when it must not rotate. ctx's `maintain` has no options of its own (no dry-run, no
    single-doc key): beyond the globals `--json`, `--stdin`, `--now <ts>` and `--store <path>`, an extra word or option
    is a usage error that ctx answers itself, so nothing is rotated ahead of it; `--store` names a store this pass
    does not know the root of."""
    plan: dict = {"today": None, "json": False}
    it = iter(args)
    seen = False
    for a in it:
        if a == "--":
            return None
        name, _, inline = a.partition("=")
        if name in CTX_VALUE_OPTIONS:
            value = inline or next(it, "")
            if name == "--store":
                return None
            m = re.match(r"\d{4}-\d{2}-\d{2}", value)
            plan["today"] = m.group(0) if m else None
        elif a in ("--json", "--stdin"):
            plan["json"] = plan["json"] or a == "--json"
        elif not seen and a == "maintain":
            seen = True
        else:
            return None
    return plan if seen else None


def _ctx_ops(ctx: Path, store: list[str], env: dict) -> tuple[Callable[[str, str], None], Callable[[str, str], None]]:
    """(write, remove) for log_rotate.rotate_store, both through ctx so its lock and audit trail stay in charge:
    `write(key, text)` is `ctx create <key> --from <file>` (a whole doc), `remove(key, old)` is `ctx str_replace`
    of the exact text `old` by nothing, which ctx runs against the doc's current text and refuses (`NO_MATCH`)
    when `old` is no longer there once. Both raise OSError with ctx's own message."""

    def run(args: list[str], stdin: Optional[str] = None) -> None:
        r = subprocess.run([*_argv(ctx), *store, *args], env=env, check=False, input=stdin,  # noqa: S603
                           capture_output=True, text=True, timeout=ADOPT_TIMEOUT)
        if r.returncode != 0:
            raise OSError((_lines(r.stderr) or [f"ctx {args[0]} exit {r.returncode}"])[-1])

    def write(key: str, text: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "doc.md"
            src.write_text(text, encoding="utf-8")
            run(["create", key, "--from", str(src)])

    def remove(key: str, old: str) -> None:  # a JSON payload on stdin: the block can pass the argv size limit
        run(["--stdin", "str_replace"], json.dumps({"doc": key, "old": old, "new": ""}))

    return write, remove


def _rotate_logs(ctx: Path, store: list[str], root: Path, env: dict, say: Callable[[str], None],
                 today: Optional[str] = None) -> None:
    """The kit's half of `maintain` (log_rotate.py): rotate every oversized `type: log` doc that names a
    `log_section:` through `_ctx_ops`, and `say` each report line. Never raises — ctx's own pass is what the
    caller runs next."""
    try:
        sys.path.insert(0, str(BIN))
        import log_rotate  # same dir
        keep = int(_store_settings().get("maintain", {}).get("keep_log", log_rotate.KEEP_LOG))
        write, remove = _ctx_ops(ctx, store, env)
        for line in log_rotate.rotate_store(root, write, remove, keep=keep, today=today):
            say(line)
    except Exception as e:  # noqa: BLE001 — a failed pass must not stop ctx's own maintain
        say(f"log: rotation skipped — {e}")


def _verb(args: list[str]) -> str:
    """The ctx verb of a command line: its first argument that is not an option or an option's value (`--store <path>`
    and `--now <ts>` take the next argument; `--store=<path>` carries its own). A bare `--` ends the options: no verb."""
    it = iter(args)
    for a in it:
        if a == "--":
            return ""
        if a in CTX_VALUE_OPTIONS:
            next(it, None)
        elif not a.startswith("-"):
            return a
    return ""


def _syncs_after(args: list[str], env: dict) -> bool:
    """True when this `ctx <verb>` call is a write that gets a context-sync pass after it (`CTX_ADAPTER_NO_SYNC=1`
    turns that off — the tests, a caller that syncs itself)."""
    return _verb(args) in WRITE_VERBS and env.get("CTX_ADAPTER_NO_SYNC", "") not in ("1", "true", "yes")


def _sync_after_write(root: Path) -> None:
    """The ctx-store PostToolUse hook's pass (`refresh_catalogs`, then ctx_sync.run, in that order) for the Bash route,
    which that hook never sees — a stale INDEX.md must not be what gets committed. A store with `context.sync` on
    and its own git repository with a remote is committed and pushed, and the pass's one line (`pushed …` / `push pending …` / `conflict: …`) goes to stderr; a pass with nothing to say
    (`clean`/`off`) is silent. A failed pass never changes the exit status of the write that already landed."""
    try:
        import ctx_sync  # same dir
        refresh_catalogs(root)
        # the hook's bounds, so the worst case fits the Bash tool's 2-minute window (the defaults are 25 s / 15 s)
        _, line = ctx_sync.run(root, timeout=SYNC_NET_TIMEOUT, lock_wait=SYNC_LOCK_WAIT)
        if not line.startswith(("clean", "off")):
            print(f"context sync: {line}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001 — the write succeeded; report, never fail
        print(f"context sync: {e}", file=sys.stderr)


def mcp_json(path: Path) -> int:
    """Add the ctx server to a project `.mcp.json` (a clone's workspace root; a plugin install ships it in plugin.json).
    An existing `ctx` entry is the user's and is kept."""
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError) as e:
        print(f"ctx_adapter.py mcp-json: cannot read {path}: {e}", file=sys.stderr)
        return 2
    servers = data.setdefault("mcpServers", {}) if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        print(f"ctx_adapter.py mcp-json: {path} has no mcpServers object", file=sys.stderr)
        return 2
    if "ctx" in servers:
        print(f"{path}: the ctx server is already there")
        return 0
    servers["ctx"] = {"command": "python3", "args": [str(Path(__file__).resolve()), "mcp"]}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    print(f"{path}: added the ctx server")
    return 0


# ── hooks ─────────────────────────────────────────────────────────────────────────────────────────────────────
def _payload() -> dict:
    if _RAW_STDIN is None and (sys.stdin is None or sys.stdin.isatty()):
        return {}
    try:
        data = json.loads((sys.stdin.read() if _RAW_STDIN is None else _RAW_STDIN) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _context_root() -> Path:
    sys.path.insert(0, str(BIN))
    import kit_profile  # same dir
    return kit_profile.context_root()


def _store_args(root: Path) -> list[str] | None:
    """The store a hook's call names: nothing when CTX_STORE is set (ctx reads it), else `--store <content root>`;
    None when there is neither (no content root on disk) — the hook then does nothing."""
    if os.environ.get("CTX_STORE", "").strip():
        return []
    return ["--store", str(root)] if root.is_dir() else None


def _ctx(ctx: Path, store: list[str], *args: str, timeout: float = HOOK_TIMEOUT) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.setdefault("CTX_LOCK_TIMEOUT", LOCK_TIMEOUT)
    return subprocess.run([*_argv(ctx), *store, *args], env=env, capture_output=True, text=True, timeout=timeout,
                          stdin=subprocess.DEVNULL)


def _targets(payload: dict, root: Path) -> list[str]:
    """The files the tool call names that lie under the content root, as paths relative to it (symlinks resolved:
    `memory/`, the harness auto-memory symlink, resolves outside the root)."""
    ti = payload.get("tool_input")
    if not isinstance(ti, dict):
        return []
    base = payload.get("cwd") if isinstance(payload.get("cwd"), str) else os.getcwd()
    real_root = os.path.realpath(root)
    out = []
    for field in CONTEXT_TOOLS:
        f = ti.get(field)
        if isinstance(f, str) and f:
            p = os.path.realpath(os.path.join(base, os.path.expanduser(f)))
            if os.path.commonpath([p, real_root]) == real_root:
                out.append(os.path.relpath(p, real_root).replace(os.sep, "/"))
    return out


def _changed_under(payload: dict, root: Path) -> bool:
    """True when the tool call changed a file under the content root."""
    return bool(_targets(payload, root))


def _exempt(rel: str) -> bool:
    """A path under the content root a model tool may write: not a `*.md` doc, a dot dir, one of the index's skip
    dirs, a generated catalog, or a pattern the kit's store settings mark `generated` or `ignore` (no ctx verb
    writes those)."""
    import gen_index  # same dir (on sys.path via _context_root): the index's skip dirs are the one list
    parts = rel.split("/")
    if not rel.endswith(".md") or rel == "." or any(x.startswith(".") for x in parts):
        return True
    if set(parts[:-1]) & gen_index.SKIP_DIRS or rel in ("INDEX.md", "SESSION_INDEX.md") or parts[-1] in gen_index.SKIP_FILES:
        return True
    settings = json.loads((STORE_DATA / "ctx-store.json").read_text(encoding="utf-8"))
    return any(fnmatch.fnmatch(rel, g) for g in [*settings.get("generated", []), *settings.get("ignore", [])])


def _deny(payload: dict, ctx: Path, root: Path) -> str:
    docs = [t for t in _targets(payload, root) if not _exempt(t)]
    if not docs:
        return ""
    key = docs[0][:-3]
    r = _ctx(ctx, ["--store", str(root)], "get", key)
    if r.returncode != 0 and _code(r) != "NO_SUCH_DOC":
        return ""  # NO_STORE (not adopted) or any other answer: no decision — fail open
    tool = payload.get("tool_name") if isinstance(payload.get("tool_name"), str) else "this tool"
    reason = (f"`{docs[0]}` is a doc in the adopted ctx store (key `{key}`), so {tool} may not write it — "
              f"{DENY_HINT}. Direct writes stay open under sessions/, state/, memory/ and the other index skip dirs.")
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                              "permissionDecisionReason": reason}})


def _stop_deny(payload: dict) -> str:
    """A deny with the reason when a swarm STOP file (`lease.py stop`) covers this session: its lane holds the lease
    `<scope>` or works the epic `<scope>`. The calls docs/swarm.md lets through a STOP (outbox send, inbox drain,
    ack, lease release, ending the task) are never denied. Any failure: no decision."""
    try:
        root = _context_root()
        with os.scandir(root / "state" / "swarm") as it:  # the common path: no STOP file, no store read, no import
            if not any(e.name.startswith("STOP-") for e in it):
                return ""
        import lease  # same dir (on sys.path via _context_root)
        if lease.exempt_call(str(payload.get("tool_name", "")), payload.get("tool_input")):
            return ""
        agent = payload.get("agent_id")  # named only on a subagent's call; the main session's has none
        reason = lease.stop_for(root, _session_id(payload), agent.strip() if isinstance(agent, str) else "")
    except Exception:  # noqa: BLE001 — a hook never fails the session
        return ""
    if not reason:
        return ""
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                              "permissionDecisionReason": reason}})


def _outbound(payload: dict) -> str:
    """The outbound lint on a post this call makes (outbound_lint.py `extract` and `check_post`): a deny with the
    rules it broke (never the token), else the warnings as `additionalContext` the model reads, else nothing.
    Any error — in extract, the lint, the env store — lets the call through and writes one line to hooks.log; so
    does a body it could not read, which is also a warning."""
    name = payload.get("tool_name")
    if not isinstance(name, str) or not (name == "Bash" or name.startswith("mcp__")):
        return ""
    post = None
    try:
        sys.path.insert(0, str(BIN))
        import outbound_lint  # same dir
        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else ""
        post = outbound_lint.extract(name, payload.get("tool_input"), cwd)
        if post is None:
            return ""
        verdict = outbound_lint.check_post(post)
    except BaseException as e:  # noqa: BLE001 — SystemExit too (a broken store): the lint fails open, logged
        what = post["what"] if isinstance(post, dict) else name
        _log(f"outbound lint did not run on {what} ({type(e).__name__}) — the call went through unchecked")
        return ""
    if verdict["unchecked"]:
        _log(f"outbound lint: {post['what']}: not checked — {', '.join(verdict['unchecked'])} unreadable")
    if verdict["deny"]:
        reason = (f"outbound lint refused `{post['what']}` (docs/architecture.md § Outbound lint): "
                  + "; ".join(verdict["deny"]) + ". Fix what it names and run the call again.")
        if verdict["warn"]:
            reason += " Also: " + "; ".join(verdict["warn"])
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                  "permissionDecisionReason": reason}})
    if verdict["warn"]:
        note = (f"outbound lint warnings on `{post['what']}` (the call went through; fix and edit the post if they "
                "matter): " + "; ".join(verdict["warn"]))
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}})
    return ""


def _log(line: str) -> None:
    """One line to the scratch dir's hooks.log (the SessionStart hook's log); never raises."""
    try:
        import kit_profile
        log = kit_profile.scratch() / "hooks.log"
        if not log.is_symlink():
            with open(log, "a", encoding="utf-8") as f:
                f.write(f"ctx_adapter.py: {line}\n")
    except Exception:  # noqa: BLE001 — the log is best effort
        pass


def refresh_catalogs(root: Path) -> None:
    """Regenerate the kit's catalogs (INDEX.md, SESSION_INDEX.md) after a change under the content root. The sweep of
    ended sessions into the archive is left to `session-*`; a failure is logged, never shown."""
    env = dict(os.environ, CONTEXT_ROOT=str(root))
    for args in (["gen_index.py"], ["gen_sessions.py", "--no-archive"]):
        try:
            r = subprocess.run([sys.executable, str(BIN / args[0]), *args[1:]], env=env, cwd=BIN, capture_output=True,
                               text=True, timeout=HOOK_TIMEOUT, stdin=subprocess.DEVNULL)
            if r.returncode != 0:
                _log(f"{args[0]} exit {r.returncode}: {(_lines(r.stderr) or [''])[-1][:300]}")
        except (OSError, subprocess.SubprocessError) as e:
            _log(f"{args[0]}: {e}")


def _sync(root: Path) -> None:
    """One context-sync pass (ctx_sync.py: commit, pull --rebase and push the store when it is its own git repository
    with a remote — a no-op otherwise, #515) after the catalogs are fresh. The pass's one line goes to hooks.log
    unless it says `clean`/`off`; a conflict also lands in the store's status file, which the synchronous hooks read
    (`_sync_pending`) — this hook is asynchronous, so nothing it prints reaches the session."""
    try:
        import ctx_sync  # same dir
        code, line = ctx_sync.run(root, timeout=SYNC_NET_TIMEOUT, lock_wait=SYNC_LOCK_WAIT)
        if code != 0 or not line.startswith(("clean", "off")):
            _log(f"context sync: {line}")
    except Exception as e:  # noqa: BLE001 — a hook never fails on the sync
        _log(f"context sync: {e}")


def _sync_pending(root: Path) -> str:
    """The conflict line a context-sync pass left in the store (`.git/ctx-sync/status`), or ''."""
    try:
        import ctx_sync  # same dir
        return ctx_sync.pending_conflict(root)
    except Exception:  # noqa: BLE001
        return ""


def _message(*parts: str) -> str:
    """A `{"systemMessage": …}` of the non-empty parts (` · `-joined), or '' when there is nothing to say."""
    text = " · ".join(p for p in parts if p)
    return json.dumps({"systemMessage": text[:MESSAGE_MAX]}) if text else ""


def _session_id(payload: dict) -> str:
    sid = payload.get("session_id")
    return sid.strip() if isinstance(sid, str) else ""


def _cut_marker(rest: int, doc: str) -> str:
    """The trailing line `_fit_lines` (and `_fit_sections`, for one priority section's own further lines) uses
    for `rest` lines that did not fit: `doc`, given, names the doc a hook's own reader can go re-read for them
    instead — `raise --budget` is not something that reader can act on; left empty, the marker keeps that
    older wording for a caller whose reader can."""
    return f"… {rest} more lines — read {doc}" if doc else f"… {rest} more lines, raise --budget"


def _fit_lines(lines: list[str], budget: int, doc: str = "") -> list[str]:
    """`lines` kept within `budget` bytes, ctx's own `brief`/`get` tail convention (its `_fit`, reimplemented here:
    this adapter re-budgets text ctx already answered, it does not call back into ctx for it): a trailing
    cut marker (`_cut_marker`, `doc` named or not) for whatever does not fit, backing out already-kept lines
    if the marker itself would not fit otherwise."""
    kept: list[str] = []
    used = 0
    for index, line in enumerate(lines):
        size = len(line.encode("utf-8")) + 1
        rest = len(lines) - index
        note = _cut_marker(rest, doc)
        marker_len = len(note.encode("utf-8"))
        if used + size + (marker_len + 1 if index < len(lines) - 1 else 0) > budget:
            while kept and used + len(note.encode("utf-8")) + 1 > budget:
                used -= len(kept.pop().encode("utf-8")) + 1
                rest += 1
                note = _cut_marker(rest, doc)
            return kept + [note]
        kept.append(line)
        used += size
    return kept


def _split_brief_doc(raw: str) -> tuple[str, dict[str, str], str]:
    """One `ctx brief --session`/`brief <doc>` answer, split into its header line (the doc's key and type), its
    frontmatter as a dict in file order (the derived `sections: …` summary line included under that key), and
    the body that follows the blank separator line. ("", {}, "") on empty input."""
    lines = raw.splitlines()
    if not lines:
        return "", {}, ""
    i = 1
    fm: dict[str, str] = {}
    while i < len(lines) and lines[i]:
        key, sep, val = lines[i].partition(": ")
        if not sep or key not in SESSION_FM_LINE_KEYS:
            break
        fm[key] = val
        i += 1
    if i < len(lines) and not lines[i]:
        i += 1  # the blank separator before the body
    return lines[0], fm, "\n".join(lines[i:])


def _filtered_frontmatter(fm: dict[str, str]) -> list[str]:
    """`fm` (from `_split_brief_doc`) cut to `SESSION_BRIEF_KEEP`, in that order — the fields a 2026-10-01 gap
    report found a compaction's budget going to before the body ever got any (`stats`, `heartbeat`, plus
    `session_id`/`ref`/`updated` and the `sections` summary) are dropped outright, not merely shortened."""
    out = []
    for key in SESSION_BRIEF_KEEP:
        val = fm.get(key)
        if val:
            if key == "responsibilities" and len(val) > RESPONSIBILITIES_MAX:
                val = val[:RESPONSIBILITIES_MAX]
            out.append(f"{key}: {val}")
    return out


def _reorder_sections(body: str) -> str:
    """`body`'s `## ` sections moved so `SECTION_PRIORITY` leads, in that order, when present; every other
    section (there may be none, or none of the priority ones) keeps its original relative order after them."""
    parts = re.split(r"(?m)^(## .+)$", body)
    if len(parts) < 3:
        return body
    preamble = parts[0]
    pairs = list(zip(parts[1::2], parts[2::2]))

    def rank(index: int, heading: str) -> tuple[int, int]:
        name = heading[3:].strip()
        return (0, SECTION_PRIORITY.index(name)) if name in SECTION_PRIORITY else (1, index)
    ordered = sorted(enumerate(pairs), key=lambda kv: rank(kv[0], kv[1][0]))
    # a section moved off the end picks up the trailing newline `_doc_lines`'s own `body.strip("\n")` took off it
    return preamble + "".join(h + (t if t.endswith("\n") else t + "\n") for _, (h, t) in ordered)


def _strip_preamble(body: str) -> str:
    """`body`'s preamble — everything before its first `## ` heading — dropped when that preamble is only the
    `# Session: <name>` title line and/or the template's HTML comment block (`session.py`'s `DEFAULT_BODY`):
    the owner line already names the session, and the comment is boilerplate instructions for a person
    editing the doc, not something a budget-starved brief should spend bytes on. Any other text there (a real
    note someone wrote above the first heading) is real content, not noise, so the whole preamble — title and
    comment included — is kept rather than only carving the noise out of it. A `body` with no `## ` heading at
    all is returned unchanged: there is nothing to separate a preamble from."""
    parts = re.split(r"(?m)^(## .+)$", body, maxsplit=1)
    if len(parts) < 2:
        return body
    preamble, heading, tail = parts
    noise = re.sub(r"(?m)^# Session: [^\n]*$", "", preamble)
    noise = re.sub(r"(?s)<!--.*?-->", "", noise)
    if noise.strip():
        return body
    return heading + tail


def _fit_sections(body: str, budget: int, doc: str) -> list[str]:
    """`body` (already `_reorder_sections`-led, so any `SECTION_PRIORITY` sections lead, contiguous, in that
    order) fit within `budget` bytes in two passes: pass one gives every leading priority section its heading
    and its first `SECTION_HEAD_LINES` non-blank lines, guaranteed regardless of how much an earlier one's own
    further lines would otherwise take — the fix for a long first section spending a cut brief's whole budget
    before a later priority section ever showed anything. Pass two, in the same order, spends whatever budget
    pass one left filling in each priority section's further lines, right after its own head so a section's
    lines stay together in their original document order; one whose further lines do not fully fit ends with
    its own cut marker naming `doc`, and sections after it get nothing more (the shared pool pass two spends
    from is empty by then). The non-priority sections that follow keep today's behaviour: no guaranteed head,
    appended through the same `_fit_lines` with whatever is left of `budget` once every priority section's
    pass one and two are done — lines only when there is budget for them. Anything before the first `##`
    heading (real preamble text `_strip_preamble` chose to keep) is carried over unconditionally, same as the
    heads. A `body` with no `## ` heading at all is returned as its own lines, unbudgeted here (the caller's
    own top-level `_fit_lines` still caps the whole brief)."""
    parts = re.split(r"(?m)^(## .+)$", body)
    if len(parts) < 3:
        return body.split("\n") if body.strip() else []
    preamble = parts[0]
    pairs = list(zip(parts[1::2], parts[2::2]))
    split = 0
    while split < len(pairs) and pairs[split][0][3:].strip() in SECTION_PRIORITY:
        split += 1
    priority, trailing = pairs[:split], pairs[split:]

    def size(line: str) -> int:
        return len(line.encode("utf-8")) + 1

    def section_lines(heading: str, text: str) -> list[str]:
        # `heading + text` is exactly the substring `body` carried for this section (`text` opens with the
        # newline that followed the heading) — split that once, together, so the blank line between them is
        # not counted twice the way splitting `text` alone and prepending `heading` to it would
        return (heading + text).split("\n")

    out: list[str] = []
    if preamble.strip():
        out.extend(preamble.split("\n"))

    heads: list[list[str]] = []
    rests: list[list[str]] = []
    for heading, text in priority:
        lines = section_lines(heading, text)
        content = lines[1:]  # lines[0] is the heading itself
        count = 0
        cut = len(content)
        for i, line in enumerate(content):
            if line.strip():
                count += 1
                if count == SECTION_HEAD_LINES:
                    cut = i + 1
                    break
        heads.append([heading, *content[:cut]])
        rests.append(content[cut:])

    # every priority section's heading + head (and the kept preamble, if any) is reserved, as a whole, before
    # pass two spends anything — the guarantee pass one makes — and so is one cut marker for every section
    # that has further lines, and one for the trailing sections: a marker is a line too, and one that was not
    # paid for would push a later section's head over the budget. What is left over is a single pool pass two
    # spends section by section, in order.
    tail_lines = [line for heading, text in trailing for line in section_lines(heading, text)]
    markers = [size(_cut_marker(len(rest), doc)) if rest else 0 for rest in rests]
    tail_marker = size(_cut_marker(len(tail_lines), doc)) if tail_lines else 0
    reserved = sum(size(line) for line in out) + sum(size(line) for head in heads for line in head)
    rest_budget = budget - reserved - sum(markers) - tail_marker

    for head, rest, marker in zip(heads, rests, markers):
        out.extend(head)
        if rest:
            # the section's own marker is already paid for: it is handed back for this one call
            fitted = _fit_lines(rest, max(rest_budget, 0) + marker, doc)
            out.extend(fitted)
            rest_budget += marker - sum(size(line) for line in fitted)

    if tail_lines:
        out.extend(_fit_lines(tail_lines, max(rest_budget, 0) + tail_marker, doc))
    return out


def _resolve_epic_doc(ctx: Path, store: list[str], epic_key: str, remaining: Callable[[], float]) -> str | None:
    """The context doc `epic_key` (a session's `epic:` frontmatter field) names, through the store's own
    `resolve` rule (`ctx resolve`) — None when there is no key, the store sets no `resolve.key_regex`, the key
    matches no doc, or the call fails (a compact brief degrades, it does not go silent over one extra read).
    The store's rule is seeded by `adopt` (`_resolve_rule`): a field match on an epic doc's own `key:`
    frontmatter wins, and the doc's `resolve.section` (its *Tracker & links* section, picked by name) is the
    fallback for a doc without one. The field is `key`, not `epic`: a session row carries the
    key in its own `epic:` field, so naming `epic` there would resolve to the session instead of the context doc.
    Less than 1.5s of `remaining()` left raises `subprocess.TimeoutExpired` rather than making the
    call, the same signal a call that actually timed out would raise — let through, not swallowed, so the
    caller (`_compact_brief`) tells a timeout, which it must report as skipped, from an ordinary no-match,
    which it must not."""
    if not epic_key:
        return None
    if remaining() < 1.5:
        raise subprocess.TimeoutExpired("ctx resolve", EPIC_LOOKUP_TIMEOUT)
    try:
        r = _ctx(ctx, store, "resolve", epic_key, timeout=min(EPIC_LOOKUP_TIMEOUT, remaining()))
    except OSError:
        return None
    if r.returncode != 0:
        return None
    row = _lines(r.stdout)
    doc = row[0].split(" · ", 1)[0].strip() if row else ""
    # a session row here means the store still carries an old `resolve.fields` naming `epic` (adopted before the
    # kit dropped it, not re-adopted since): no context doc is a truer answer than the session naming itself
    return doc if doc and not doc.startswith("sessions/") else None


def _epic_remaining_head(ctx: Path, store: list[str], doc_key: str, remaining: Callable[[], float]) -> list[str]:
    """The first `REMAINING_WORK_HEAD` lines of `doc_key`'s `## Remaining work` section, via `ctx get` (never a
    raw file read) — [] when the doc has no such section or the call fails; less than 1.5s of `remaining()`
    left raises `subprocess.TimeoutExpired` rather than making the call, the same signal a call that actually
    timed out would raise (see `_resolve_epic_doc`) — neither is swallowed here."""
    if remaining() < 1.5:
        raise subprocess.TimeoutExpired("ctx get", EPIC_LOOKUP_TIMEOUT)
    try:
        r = _ctx(ctx, store, "get", doc_key, "--section", "Remaining work", timeout=min(EPIC_LOOKUP_TIMEOUT, remaining()))
    except OSError:
        return []
    if r.returncode != 0:
        return []
    return r.stdout.splitlines()[:REMAINING_WORK_HEAD]


def _compact_brief(ctx: Path, store: list[str], payload: dict) -> None:
    """The `brief-session` hook's work: one owner line (`compacted — re-grounded from sessions/<name> and epic
    <key>`, the session row's own `epic:` frontmatter value verbatim, or `and no context doc` when the
    row carries no `epic:` field at all), then this session's brief with `BRIEF_BUDGET` spent on the body
    rather than on frontmatter the owner cannot act on — `ctx brief`'s own `--budget` has no way to drop
    frontmatter keys, drop the preamble or reorder sections (ctx-store's own `brief` would need a field
    allow-list for that), so this re-budgets ctx's full answer itself: the preamble stripped (`_strip_preamble`),
    the body's `##` sections led by `SECTION_PRIORITY` when present (`_reorder_sections`), then fit
    (`_fit_sections`) so every leading priority section gets its own heading and head before any of them gets
    more. The owner line and the session brief are written and flushed to stdout before any context-doc
    lookup is even attempted, not merely before the slowest of them: neither needs anything beyond this
    session's own frontmatter, so a harness kill that lands during the slower lookups below still leaves both
    of these on stdout. Only once they are flushed does this try to resolve the context doc the `epic:` field
    names — up to two more ctx calls (`resolve`, `get`), each against a per-call deadline recomputed right
    before it, not one `min(EPIC_LOOKUP_TIMEOUT, remaining)` computed once and handed to two calls in a row
    (see `_resolve_epic_doc`/`_epic_remaining_head`). When a context doc resolved, its key and the head of its
    *Remaining work* follow in a separate `EPIC_BUDGET` — but only while more than 1.5s of the deadline remain
    before either group of lookups starts; skipped for lack of time, or cut off by a call that still timed
    out, one line `context doc: skipped (hook deadline)` stands in for that tail instead. Anything this
    function cuts to fit a budget ends with a marker naming the doc to read for the rest (`doc_key`, or the
    resolved `epic_doc` for that tail) rather than `raise --budget`, which this hook's own reader cannot act
    on. The whole call has `COMPACT_DEADLINE` seconds, measured from entry; the session brief call itself gets
    `min(HOOK_TIMEOUT, remaining)`. Prints nothing when there is no session id on the hook payload, the
    deadline is already spent, or the session brief call itself fails or times out — a ctx call that times
    out never raises past this function, so whatever was already printed stays printed."""
    start = time.monotonic()

    def remaining() -> float:
        return COMPACT_DEADLINE - (time.monotonic() - start)

    sid = _session_id(payload)
    if not sid or remaining() <= 0:
        return
    try:
        r = _ctx(ctx, store, "brief", "--session", sid, "--full", "--budget", str(SESSION_RAW_BUDGET),
                 timeout=min(HOOK_TIMEOUT, remaining()))
    except subprocess.TimeoutExpired:
        return
    if r.returncode != 0:
        return
    header, fm, body = _split_brief_doc(r.stdout)
    if not header:
        return
    doc_key = header.split(" (", 1)[0].strip()
    epic_key = fm.get("epic", "")
    owner = f"compacted — re-grounded from {doc_key} and " + (f"epic {epic_key}" if epic_key else "no context doc")
    header_fm = [header, *_filtered_frontmatter(fm)]
    reordered = _reorder_sections(_strip_preamble(body))
    body_lines: list[str] = []
    if reordered.strip():
        header_fm_bytes = sum(len(line.encode("utf-8")) + 1 for line in header_fm)
        body_budget = max(BRIEF_BUDGET - header_fm_bytes - 1, 0)  # -1: the blank line ahead of the body
        body_lines = _fit_sections(reordered, body_budget, doc_key)
    brief_lines = header_fm + (["", *body_lines] if body_lines else [])
    if sum(len(line.encode("utf-8")) + 1 for line in brief_lines) > BRIEF_BUDGET:
        # only a brief whose reserved heads alone are over the budget gets here; one that fits is printed as
        # fitted (the line-by-line cut keeps room for a marker until the last line, so it would cut again)
        brief_lines = _fit_lines(brief_lines, BRIEF_BUDGET, doc_key)
    sys.stdout.write("\n".join([owner, *brief_lines]) + "\n")
    sys.stdout.flush()

    epic_doc: str | None = None
    skipped = False
    if epic_key:
        if remaining() > 1.5:
            try:
                epic_doc = _resolve_epic_doc(ctx, store, epic_key, remaining)
            except subprocess.TimeoutExpired:
                skipped = True
        else:
            skipped = True
    tail: list[str] | None = None
    if epic_doc:
        if remaining() > 1.5:
            try:
                tail = [f"{epic_doc}:", *_epic_remaining_head(ctx, store, epic_doc, remaining)]
            except subprocess.TimeoutExpired:
                skipped = True
        else:
            skipped = True
    if tail:
        sys.stdout.write("\n" + "\n".join(_fit_lines(tail, EPIC_BUDGET, epic_doc)) + "\n")
        sys.stdout.flush()
    elif skipped:
        sys.stdout.write("\ncontext doc: skipped (hook deadline)\n")
        sys.stdout.flush()


def hook(name: str) -> str:
    """What the hook prints (maybe nothing). Raises nothing the caller must handle beyond Exception."""
    payload = _payload()
    if name == "pre-tool-use":
        stop = _stop_deny(payload)  # first: a STOP needs no ctx, and with no STOP file this reads nothing
        if stop:
            return stop
        if payload.get("tool_name") not in FILE_WRITE_TOOLS:
            return _outbound(payload)  # only a file write can be a doc write; a post is linted before it leaves
    ctx, _ = resolve()
    if name == "post-tool-use-async":
        root = _context_root()
        via_ctx = bool(CTX_WRITE_TOOL.match(str(payload.get("tool_name", ""))))
        if not root.is_dir() or not (via_ctx or _changed_under(payload, root)):
            return ""
        store = _store_args(root)
        sid = _session_id(payload)
        if ctx is not None and store is not None and sid:
            try:
                _ctx(ctx, store, "touch", "--session", sid)
            except (OSError, subprocess.SubprocessError) as e:
                _log(f"ctx touch: {e}")
        if via_ctx and str(payload.get("tool_name", "")).endswith("__ctx_maintain") and ctx is not None \
                and store is not None:
            _rotate_logs(ctx, store, root, {**os.environ, "CTX_ACTOR": os.environ.get("CTX_ACTOR", MCP_ACTOR)}, _log)
        refresh_catalogs(root)
        _sync(root)
        return ""
    if name == "post-tool-use":
        # the one hook that also runs for a ctx MCP write: a context-sync conflict left by an earlier pass is
        # shown here, after the write that follows it, whatever tool made the write (#515)
        root = _context_root()
        pending = _sync_pending(root) if root.is_dir() else ""
        via_ctx = bool(CTX_WRITE_TOOL.match(str(payload.get("tool_name", ""))))
        store = _store_args(root) if root.is_dir() else None
        if ctx is None or store is None or via_ctx or not _changed_under(payload, root):
            return _message(pending)  # a write through a ctx tool was validated by ctx itself
        try:
            r = _ctx(ctx, store, "validate", "--changed", "--adopt")
        except subprocess.TimeoutExpired:
            return _message(f"ctx validate did not run: no answer within {HOOK_TIMEOUT}s", pending)
        lines = _lines(r.stderr)
        if r.returncode == 3:  # validation findings
            return _message(f"ctx validate: {' · '.join(lines)[:MESSAGE_MAX]}", pending)
        if r.returncode == 0 or _code(r) == "NO_STORE":
            return _message(pending)  # clean, or the content root is not a store yet (not adopted): nothing to say
        # Any other exit (usage, lock timeout, read-only, a ctx that changed its verbs) means validation did
        # not happen; staying silent would read exactly like "no findings".
        first = lines[0] if lines else f"exit {r.returncode}"
        return _message(f"ctx validate did not run: {first[:MESSAGE_MAX]}", pending)
    if name == "brief-registry":
        # the pending-conflict line does not need ctx: a machine without it still syncs the store (#515)
        root = _context_root()
        pending = _sync_pending(root) if root.is_dir() else ""
        store = _store_args(root) if root.is_dir() else None
        if ctx is None or store is None:
            return pending
        r = _ctx(ctx, store, "brief", "--registry", "--budget", str(BRIEF_BUDGET))
        brief = r.stdout if r.returncode == 0 else ""
        return f"{pending}\n\n{brief}" if pending else brief
    if ctx is None:
        return ""
    root = _context_root()
    if name == "pre-tool-use":
        return _deny(payload, ctx, root) if root.is_dir() else ""
    store = _store_args(root)
    if store is None:
        return ""
    if name == "brief-session":
        _compact_brief(ctx, store, payload)  # writes and flushes its own output; see its docstring
        return ""
    return ""


HOOKS = ("pre-tool-use", "post-tool-use", "post-tool-use-async", "brief-registry", "brief-session")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["ctx"]:  # everything after `ctx` is ctx's own command line, options included
        return run_ctx(argv[1:])
    p = argparse.ArgumentParser(prog="ctx_adapter.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("version", help="print the pinned ctx-store version")
    sub.add_parser("where", help="print the ctx executable; exit 1 when not installed")
    sub.add_parser("install", help="fetch the pinned release from PyPI into the pinned location")
    sub.add_parser("pin", help="report the version and wheel sha256 `install` recorded at the pinned location")
    ap = sub.add_parser("adopt", help="make the content root a ctx store with the kit's settings (ctx init)")
    ap.add_argument("--check", action="store_true",
                     help="report only: exit 4 when not adopted, 3 on findings, 7 when its resolve rule "
                          "drifted from the derived one, 6 when the store's recorded settings/types digest "
                          "is stale or missing (behind)")
    ap.add_argument("--no-validate", action="store_true",
                     help="with --check: skip the whole-store `ctx validate` and only compare the recorded "
                          "digest — cheap, never touches ctx; invalid without --check")
    ap.add_argument("--replace", action="store_true", help="overwrite store files that differ from the kit's")
    sub.add_parser("mcp", help="run the ctx MCP server on the store (stdio)")
    mp = sub.add_parser("mcp-json", help="add the ctx MCP server to a project .mcp.json")
    mp.add_argument("file", type=Path)
    sub.add_parser("ctx", help="run one ctx verb on the store: ctx_adapter.py ctx <verb> [arguments]")
    hp = sub.add_parser("hook", help="run one Claude Code hook (hook JSON on stdin); always exit 0")
    hp.add_argument("name", choices=HOOKS)
    a = p.parse_args(argv)
    if a.cmd == "adopt" and a.no_validate and not a.check:
        ap.error("--no-validate requires --check")
    if a.cmd == "hook":
        try:
            out = hook(a.name)
        except BaseException:  # noqa: BLE001 — a hook never fails the session: no output, exit 0
            return 0
        if out:
            sys.stdout.write(out if out.endswith("\n") else out + "\n")
        return 0
    if a.cmd == "version":
        print(CTX_VERSION)
        print(f"api {CTX_API}")
        print(f"sha256 {CTX_WHEEL_SHA256}")
        return 0
    if a.cmd == "where":
        ctx, why = resolve()
        if ctx is None:
            print(why, file=sys.stderr)
            return 1
        try:
            _refresh_starter(ctx)  # the caller runs this path itself
        except OSError as e:
            print(f"ctx_adapter.py where: cannot replace the starter an older kit left at {ctx}: {e}", file=sys.stderr)
            return 2
        print(ctx)
        return 0
    if a.cmd == "pin":
        status = pin_status()
        if status is None:
            print(f"no install record at the pinned location ({pinned_dir()}) — not installed, or installed before "
                  "this check existed; `ctx_adapter.py install` writes one with a fresh fetch only, so remove "
                  "that directory first when a copy is already there", file=sys.stderr)
            return 1
        print(f"version {status.get('version') or ''}")
        print(f"wheel {status.get('wheel') or ''}")
        print(f"sha256 {status.get('sha256') or ''}")
        return 0
    if a.cmd == "mcp":
        return run_ctx(["mcp"], mcp=True)
    if a.cmd == "mcp-json":
        return mcp_json(a.file)
    try:
        if a.cmd == "adopt":
            return adopt(a.check, a.replace, a.no_validate)
        print(install())
    except (OSError, subprocess.SubprocessError) as e:
        print(f"ctx_adapter.py {a.cmd}: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
