#!/usr/bin/env python3
"""outbound_lint.py — one lint for every text that leaves the workspace (a review, a thread reply, a PR body, a
comment, a chat message, a doc comment, a report).

Rules, one list each, so every posting path and every after-the-fact finder reads the same shapes:
  local-path     a workspace path (`.context/`, `.worktrees/`, `.claude/`, a scratchpad, `/tmp/`, `.cache/tmp`,
                 the kit's temp dirs, `/run/user/`, a home dir, `~/`) — `PATH_SHAPES`, `PATH_RE` — in the line as
                 typed and in the line as GitHub renders it (`rendered`: an entity, a backslash escape, an HTML
                 tag or comment, a percent-encoded `.` or `/`, an invisible character, an emphasis marker)
  secret         a token or key shape — `leak_shapes.SECRET_SHAPES`, imported as it is; the hit line names the
                 kind only, never the matched text
  attribution    an AI attribution line or trailer — `ATTRIBUTION_RE` (commit_style.py's pattern)
  tracker-key    a bare tracker key that is not a link (`tracker.kind`, `tracker.key_regex`,
                 `tracker.url_template` from the env store); a GitHub tracker is exempt (`#n` links itself)
  chat-heading, chat-table, chat-mention, chat-url
                 on `--surface chat` only: a `#` heading, a table row, a typed `@name` (it pings nobody) and a
                 bare URL; `<url|label>` and `<@U…>` pass

Classes: `secret` and `attribution` are `block` on every surface; `local-path` and `tracker-key` are `block` on
`review` and `reply` and `warn` elsewhere; the chat rules are `warn`.

The one exemption on `review` and `reply` (owner decision 2026-12-03: these two surfaces only, never the
hook; this paragraph is the rule's one home): with `--pr-files <files.json>` (the PR's file list at the reviewed
head, GitHub's `pulls/<n>/files` shape), a `.claude/`, `.context/` or `.worktrees/` hit passes as `exempt` only
when it names a FILE the PR changes, read as GitHub renders the text:
  1. the token: from the hit out to whitespace, a quote, a backtick, a bracket, `<>{}`, `,;|*`;
  2. it, or it less a trailing `.,!?:` run and then a `:<line>[-<line>]` or `#L<n>[-L<n>]`, equals a `filename` of
     the list, exactly and case-sensitively (a directory such as `.claude/` alone is never a filename: refused);
  3. the rendered edges are clean. Backtick and `*` vanish when Markdown renders, so they are looked through: left
     of the token only a run of `` ` `` `*` `([{"'` may stand, after the line start or a space or tab; right of the
     name only the line suffix, then a run of `` ` `` `*` `.,!?:;` `)]}"'` and `](<target>)` (a link's target, linted
     as its own hits), then a space, a tab or the line end. Anything else at an edge (a word or path character, `_`,
     `~`, `/`, `-`, `:` before it, `<` of an HTML tag, `&` of an entity, `\\`, a zero-width or other character) is
     doubtful and refused: `_` and `~` are file-name characters inside a token and never looked through at an edge;
  4. a text holding a line break other than `\\n` or `\\r` (`\\v`, `\\f`, `\\x1c`-`\\x1e`, `\\x85`, U+2028, U+2029) exempts
     nothing: those split the lint's lines but not the rendered paragraph.
So `./x`, `../x`, an absolute or URL form, a longer or shorter name, another case, a `previous_filename`, a name
split by a marker (``.claude/`x` ``, `.claude/x*.y*`) and every other shape (a home dir, `/tmp/`, `~/`) stay
refused. A hit only the rendered line holds (`&#46;claude/x`, `.claude\\/x`, `_.claude/x_`) is never exempt: the
list names the plain spelling only. The posting scripts check every exempt path against GitHub's live file list
before anything posts (`submit-review.sh`, `reply-threads.sh`).

Posts from a tool call (the PreToolUse hook, `ctx_adapter.py hook pre-tool-use`, and `session_retro.py`):
  `extract(tool_name, tool_input, cwd)` returns the post a call makes — `gh pr|issue create|comment|edit|review`,
  `gh pr|issue close|reopen --comment`, `gh pr merge` (its subject and body), `gh release create|edit --notes`,
  `gh api` fields whose key ends in body/title/message, a `graphql` query and `--input`, `git commit -m|-F|--trailer`,
  a GitHub MCP write, a chat send or draft (a Slack MCP tool told by its name) — or None. `scan()` reads the command
  whole (continuations, heredocs, stdin, `$(cat <<'EOF' …)`, wrappers, `bash -c`). A text it cannot read is None in
  the post's texts: "not checked", never clean — a value holding `$X`/`$(…)`/a backtick, stdin from a program, a
  missing body file or one the command writes first, a command the candidate test (`POST_CANDIDATE_RE`, the one
  list of posting forms) matches whose quotes do not parse or whose post form sits on no command word
  (`ssh h gh pr comment …`; `_unexplained`). Only a call that is positively no post is None: a read, a post form that
  types no text, a mention.
  `check_post(post)` is the hook's verdict: `secret` and `attribution` deny (a commit message is checked for those
  two only); a chat send that is not a draft is denied unless the env store's `outbound.chat_send` is `allow`;
  every other hit, a missing session footer on a new PR and a text it could not read are warnings.

Usage:
  outbound_lint.py <file | -> --surface review|reply|pr|comment|chat|doc-comment|report [--items] [--json]
                   [--pr-files <files.json>]
      One line per hit on stdout: `<class> <rule> [<item>] line <n>: <matched text>` (a secret prints its kind).
      `--items`: the input is a JSON array of `{"label": "…", "text": "…"}` objects (or plain strings, labelled
      by their index); each hit names its item. `--json`: one JSON array of hit objects instead.
      `--pr-files <files.json>` (review and reply only; any other surface is a bad flag): the exemption above;
      each exempt path prints as `exempt local-path [<item>] line <n>: <path>` and leaves the exit as it was.
      Exit 0 clean, 1 only `warn` hits, 2 a `block` hit, 3 not checked (unreadable input, a bad flag, an
      unreadable env store, a `tracker.key_regex` that does not compile cleanly, a POSIX class included, a
      `--pr-files` that is unreadable or not a JSON array of `{filename}` objects or strings).
      Nothing goes to stderr unless the exit is 3, so a caller treats any stderr as "not checked".
      A home shape inside a URL (`https://host/home/x`) is exempt: a web path, not a local one.
Stdlib only.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import shlex
import sys
import warnings
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from commit_style import ATTRIBUTION_RE  # noqa: E402  same dir — the one attribution pattern
from leak_shapes import SECRET_SHAPES  # noqa: E402  same dir — the one secret list, imported as it is

SURFACES = ("review", "reply", "pr", "comment", "chat", "doc-comment", "report")
STRICT_SURFACES = frozenset({"review", "reply"})  # a local path or a bare key blocks here, as it did before this lint

# Every local-path shape, one entry each: the union of what the four earlier copies refused (the review and reply
# scripts' jq regexes, the retro's finder, the self-assessment check). The lookbehinds are ASCII-only, so a name
# glued to a word (`foo.claude/`) stays out while `..claude/` or `\u00e9.context/` is still caught; the store and
# the .claude shapes ignore case (`.Claude/` is the same directory on a case-insensitive disk). The home shape is an
# absolute path whose segment is a home root: it starts at a `/` not glued to a word, `.` or `~` (so
# `app/users/x.py`, `docs/home/x` and `./home/<user>` pass), `/home/` in any case, `/Users/` as macOS and Windows
# write it, lowercase `/users/` only under a WSL mount (`/mnt/c/users/`); a `/` after `:` or `/` still counts, so
# `file:///home/<user>`, `ssh://h/home/<user>` and `C:/Users/<user>` are refused. The one deliberate exemption: a
# home shape wholly inside an http(s) URL (`https://host/home/x`) is a web path, and `path_hits` drops it. A home
# root deeper than `HOME_DEPTH` segments after the start is not found (the price of a linear shape).
# The shapes also run over each line as GitHub renders it (`rendered`, #899), so a path spelled another way is
# the same hit: see `rendered`.
PATH_SHAPES: list[tuple[str, str]] = [
    (r"(?<![A-Za-z0-9_])(?i:\.context/)", "the workspace store"),
    (r"(?i:\.worktrees/)", "a worktree dir"),
    (r"(?<![A-Za-z0-9_])(?i:\.claude/)", "a .claude dir"),
    (r"scratchpad", "a scratchpad"),
    (r"/tmp/", "a temp dir"),
    (r"\.cache/tmp", "a cache temp dir"),
    (r"(?:claude|ai-baton)-kit(?:-\d+)?/", "a kit temp dir"),
    (r"/run/user/", "a runtime dir"),
    (r"(?P<home>(?<![A-Za-z0-9_.~])/(?:[^\s/]+/){0,%d}?(?:(?i:home)|Users|(?<=/mnt/[A-Za-z]/)(?i:users))/)",
     "a home dir"),
    (r"(?<![\w/])~/", "a home dir"),
]
HOME_DEPTH = 16  # the most segments before the home root (`/System/Volumes/Data/Users/` is 3): a bound keeps the
# home shape linear, since an unbounded lazy segment run scans to the end of the token from every `/` (#899)
PATH_SHAPES = [(rx % HOME_DEPTH if what == "a home dir" and "%d" in rx else rx, what) for rx, what in PATH_SHAPES]
PATH_RE = re.compile("|".join(f"(?:{rx})" for rx, _ in PATH_SHAPES))
# The directory shapes a repo can track itself, the only ones `--pr-files` can exempt (see the module doc).
# `changed_path_at` exempts a hit only when `REPO_DIR_RE.fullmatch` holds for the hit's own text, so a hit of any
# other shape (`scratchpad`, `/tmp/`, a home dir) is never exempt, even when its token equals a listed filename.
REPO_DIR_KINDS = ("the workspace store", "a worktree dir", "a .claude dir")
REPO_DIR_RE = re.compile("|".join(f"(?:{rx})" for rx, what in PATH_SHAPES if what in REPO_DIR_KINDS))
_PATH_STOP = frozenset(" \t\r\n`'\"()[]<>{},;|*")  # what ends the path a hit sits in
_LINE_SUFFIX_RE = re.compile(r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)$")  # `:12`, `:12-14`, `#L12`, `#L12-L14`
# The rendered edges (module doc, rule 3): what may stand left of the token, and right of the name.
_LEFT_EDGE_RE = re.compile(r"(?:^|[ \t])[`*(\[{\"']*$")
_RIGHT_EDGE_RE = re.compile(r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)?(?:\]\([^()\s]*\)|[`*.,!?:;)\]}\"'])*(?:[ \t]|$)")
# The line breaks `str.splitlines` cuts at that Markdown does not (module doc, rule 4).
_ODD_BREAK_RE = re.compile("[\v\f\x1c\x1d\x1e\x85  ]")
URL_RE = re.compile(r"https?://[^\s<>()\[\]\"'`,]+", re.I)  # a web URL, cut at a link or list delimiter
# The line as GitHub renders it (#899). One normalising view closes the class (every spelling that renders as the
# path), so the shapes above stay as they are and run a second time over the rendered line (`rendered`). Every step
# is linear in the line: each pattern starts only at the first character of what it removes and never backtracks
# over a run (the test `test_every_render_step_is_linear` times 200 KB runs of each marker character).
# Invisible: Unicode's Default_Ignorable_Code_Point list (DerivedCoreProperties.txt), the characters a renderer
# shows as nothing (zero-width and bidi marks, variation selectors, U+034F, U+180E, tag characters, a soft hyphen).
# Only the view drops them: the posted text and every printed hit stay as typed.
_INVISIBLE = ("\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f"
              "\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
              "\U000e0000-\U000e0fff")
_INVISIBLE_RE = re.compile(f"[{_INVISIBLE}]")
_BACKTICKS_RE = re.compile(r"`+")  # a code span opens and closes with runs of equal length (`_code_split`)
# The inline pass, left to right as CommonMark reads it: a backslash escape (an escaped `&` or `<` stays literal),
# an entity with its `;` and CommonMark's length caps, an HTML tag (removed). The invisible drop runs again after
# it, so an entity for an invisible character (`&#8203;`, `&shy;`) is dropped like the character typed raw.
_INLINE_RE = re.compile(r"\\([!-/:-@\[-`{-~])"
                        r"|(&(?:#[0-9]{1,7}|#[xX][0-9A-Fa-f]{1,6}|[A-Za-z][A-Za-z0-9]{0,31});)"
                        r"|(</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>)")
# A link target (`](…)`): only there is a percent-encoded `.` or `/` decoded, as the browser reads the URL.
_LINK_TARGET_RE = re.compile(r"\]\(([^()\s]*)\)")
_PCT_RE = re.compile(r"%2[EeFf]")
# Emphasis markers: GitHub shows the text between them, so they leave the view. `*` and `~` (strikethrough) work
# inside a word (`.cla*ude*/x`) and go wherever they stand unescaped, except `~` before `/` (the `~/` home shape);
# `_` works only at a word's edge (`.cla_ude_/x` shows its underscores), so a run not glued to a word on its left
# (an opener) goes. A closer glued to a word on its left and not on its right (`_.claude_/x`, `~.claude~/x`) goes
# only after an opener of the same marker in the line: `.claude_/x` alone shows its underscore. Each alternative
# starts at a run's first character and its lookarounds look one character past the run, so the step is linear.
_EMPHASIS_RE = re.compile(r"(?<![\\*])\*+"
                          r"|(?P<tclose>(?<=[A-Za-z0-9])~+(?=/))|(?<![\\~])~+(?!/)"
                          r"|(?P<uclose>(?<=[A-Za-z0-9])_+(?![A-Za-z0-9_]))|(?<![A-Za-z0-9_\\])_+")
_RENDER_HINT_RE = re.compile(f"[&<%\\\\*_~{_INVISIBLE}]")  # a line holding none of these renders as typed


def _inline(m: re.Match) -> str:
    if m.group(1) is not None:
        return m.group(1)
    if m.group(2) is not None:
        return html.unescape(m.group(2))
    return ""  # an HTML tag


def _emphasis(text: str) -> str:
    """`text` less its emphasis markers (`_EMPHASIS_RE`); a closer goes only after an opener of its marker."""
    opened: set[str] = set()

    def drop(m: re.Match) -> str:
        if m.group("tclose") or m.group("uclose"):
            return "" if m.group(0)[0] in opened else m.group(0)
        opened.add(m.group(0)[0])
        return ""
    return _EMPHASIS_RE.sub(drop, text)


def _link_targets(text: str) -> str:
    return _LINK_TARGET_RE.sub(
        lambda m: "](" + _PCT_RE.sub(lambda p: chr(int(p.group(0)[1:], 16)), m.group(1)) + ")", text)


def _code_split(line: str) -> list[tuple[bool, str]]:
    """[(is a code span, text)]: a backtick run opens a span only when a later run of the same length closes it
    (CommonMark); one pass over the runs, right to left, finds each run's closer, so the split is linear."""
    runs = [(m.start(), m.end()) for m in _BACKTICKS_RE.finditer(line)]
    if len(runs) < 2:
        return [(False, line)]
    closer: list[int | None] = [None] * len(runs)
    last: dict[int, int] = {}
    for i in range(len(runs) - 1, -1, -1):
        n = runs[i][1] - runs[i][0]
        closer[i] = last.get(n)
        last[n] = i
    out, pos, i = [], 0, 0
    while i < len(runs):
        j = closer[i]
        if j is None:
            i += 1
            continue
        out.append((False, line[pos:runs[i][0]]))
        out.append((True, line[runs[i][0]:runs[j][1]]))
        pos, i = runs[j][1], j + 1
    out.append((False, line[pos:]))
    return out


def _drop_comments(text: str) -> str:
    """`text` less every closed `<!-- … -->`: one `find` per comment, so an unclosed one costs one scan."""
    out, pos = [], 0
    while True:
        a = text.find("<!--", pos)
        b = text.find("-->", a + 4) if a >= 0 else -1
        if b < 0:
            out.append(text[pos:])
            return "".join(out)
        out.append(text[pos:a])
        pos = b + 3


SECRET_RES = [(re.compile(rx), what) for rx, what in SECRET_SHAPES]

CHAT_SHAPES: list[tuple[str, re.Pattern]] = [
    ("chat-heading", re.compile(r"^ {0,3}#{1,6}\s+\S.*$")),
    ("chat-table", re.compile(r"^\s*\|.*\|\s*$")),
    ("chat-mention", re.compile(r"(?<![\w<@])@[A-Za-z][\w.-]*")),
    ("chat-url", re.compile(r"(?<![<|\w])https?://[^\s<>|]+")),
]
FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
# CommonMark's fence: at most three spaces of indent, three or more backticks or tildes; a backtick fence's info
# string holds no backtick. A closer is the same character, at least as long, then only spaces or tabs.
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def _fence_step(line: str, block: tuple[str, int] | None) -> tuple[tuple[str, int] | None, bool]:
    """(the fenced block open after `line`, whether `line` is a fence or a line inside one), as CommonMark reads it."""
    m = _FENCE_OPEN_RE.match(line)
    if block is None:
        if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            return (m.group(1)[0], len(m.group(1))), True
        return None, False
    if m and m.group(1)[0] == block[0] and len(m.group(1)) >= block[1] and not m.group(2).strip(" \t"):
        return None, True
    return block, True
CODE_SPAN_RE = re.compile(r"`+[^`]*`+")
# a link already: a Markdown link, a Slack `<url|label>` / `<url>`, a bare URL — stripped before the key check
LINK_RE = re.compile(r"\[[^\]]*\]\([^)]*\)|<https?://[^>]*>|https?://[^\s)>]+")


class NotChecked(Exception):
    """The text could not be checked (exit 3)."""


def tracker_rule() -> tuple[re.Pattern, str] | None:
    """(key regex, url template) when this environment's tracker needs every key linked, else None. A store that
    exists but cannot be read, or a key_regex that does not compile, is NotChecked — never a silent pass."""
    import kit_profile as profile
    try:
        if profile.source() != "env":
            return None  # no store at all: kit defaults apply, there is no key format to check
        kind = profile.get("tracker.kind")
        if kind == "github":
            return None
        rx = profile.get("tracker.key_regex")
        url = profile.get("tracker.url_template") or ""
    except SystemExit as e:  # kit_profile's one-line error for a broken store
        raise NotChecked(f"tracker config unreadable: {e}") from None
    if not rx:
        return None
    if not isinstance(rx, str):
        raise NotChecked(f"tracker.key_regex unreadable: not a string ({type(rx).__name__})")
    if not isinstance(url, str):
        raise NotChecked(f"tracker.url_template unreadable: not a string ({type(url).__name__})")
    try:
        with warnings.catch_warnings():  # a FutureWarning (a POSIX class like `[[:upper:]]`) means the pattern
            warnings.simplefilter("error")  # does not mean what it says in Python's `re`: not checked, never a pass
            return re.compile(rx), url
    except (re.error, Warning) as e:
        raise NotChecked(f"tracker.key_regex unreadable: does not compile cleanly in Python re ({e})") from None


def _path_matches(line: str) -> list[re.Match]:
    """Every local-path match in one line, minus a home shape wholly inside a web URL (the one exemption, see
    PATH_SHAPES): a match that runs past the URL (`(https://e.com)/home/<user>`) is still a hit."""
    urls = [m.span() for m in URL_RE.finditer(line)]
    return [m for m in PATH_RE.finditer(line)
            if not (m.group("home") and any(a <= m.start() and m.end() <= b for a, b in urls))]


def rendered(line: str, code_block: bool = False) -> str:
    """`line` as GitHub renders it, a view for the path shapes only. Invisible characters go everywhere, in code
    too, since a code span or block shows them as nothing as well; a line of a fenced block (`code_block`) and a
    code span are otherwise shown as typed. Elsewhere, in order: closed HTML comments, emphasis markers, the inline
    pass (`_INLINE_RE`), a percent-encoded `.` or `/` in a link target, then the invisible drop once more."""
    if not _RENDER_HINT_RE.search(line):
        return line
    line = _INVISIBLE_RE.sub("", line)
    if code_block:
        return line
    return "".join(text if code else
                   _INVISIBLE_RE.sub("", _link_targets(_INLINE_RE.sub(_inline, _emphasis(_drop_comments(text)))))
                   for code, text in _code_split(line))


def spelled_hits(line: str, raw: list[re.Match], code_block: bool = False) -> list[str]:
    """The hits the rendered line holds beyond the `raw` matches of the line as typed: a path spelled another way
    (`&#46;claude/`, `.claude\\/`, `_.claude/x_`, a zero-width character inside it). Counted per hit text, so a
    path the typed line already shows is not reported twice. Such a hit is never exempt (`lint_text`)."""
    view = rendered(line, code_block)
    if view == line:
        return []
    left: dict[str, int] = {}
    for m in raw:
        left[m.group(0)] = left.get(m.group(0), 0) + 1
    out = []
    for m in _path_matches(view):
        if left.get(m.group(0), 0):
            left[m.group(0)] -= 1
        else:
            out.append(m.group(0))
    return out


def path_hits(line: str) -> list[str]:
    """The text of every `_path_matches` hit in one line, then every `spelled_hits` hit."""
    raw = _path_matches(line)
    return [m.group(0) for m in raw] + spelled_hits(line, raw)


def pr_path_set(data) -> frozenset[str]:
    """The changed paths of a `--pr-files` list: each entry's `filename` (an object, GitHub's shape) or the entry
    itself (a string); `previous_filename` is never read. Anything else raises NotChecked: never a silent default."""
    if not isinstance(data, list):
        raise NotChecked("--pr-files is not a JSON array")
    out = set()
    for i, it in enumerate(data):
        name = it.get("filename") if isinstance(it, dict) else it
        if not isinstance(name, str) or not name:
            raise NotChecked(f"--pr-files entry {i} has no filename string")
        out.add(name)
    return frozenset(out)


def changed_path_at(line: str, m: re.Match, pr_paths: frozenset[str]) -> str | None:
    """The file a `REPO_DIR_RE` hit sits in when it is one the PR changes, standing alone in the rendered text
    (the module doc's rules 1-3), else None."""
    if not pr_paths or not REPO_DIR_RE.fullmatch(m.group(0)):
        return None
    a, b = m.start(), m.end()
    while a > 0 and line[a - 1] not in _PATH_STOP:
        a -= 1
    while b < len(line) and line[b] not in _PATH_STOP:
        b += 1
    if not _LEFT_EDGE_RE.search(line[:a]):
        return None
    tok = line[a:b]
    for cand in dict.fromkeys((tok, tok.rstrip(".,!?:"), _LINE_SUFFIX_RE.sub("", tok.rstrip(".,!?:")))):
        if cand in pr_paths and _RIGHT_EDGE_RE.match(line, a + len(cand)):
            return cand
    return None


def path_hit(text: str) -> str | None:
    """The first local-path shape in `text`, or None — what the retro and the self-assessment check import."""
    for line in (text or "").splitlines():
        hits = path_hits(line)
        if hits:
            return hits[0]
    return None


def redact(text: str) -> str:
    """`text` with every secret shape replaced by its kind — no printed match ever carries a token."""
    for rx, what in SECRET_RES:
        text = rx.sub(f"<{what}>", text)
    return text


def lint_text(text: str, surface: str, tracker: tuple[re.Pattern, str] | None = None,
              pr_paths: frozenset[str] | None = None) -> list[dict]:
    """Every hit in one text: {rule, cls, line, match}. A secret's `match` is its kind, and every other match has
    its secret shapes replaced by their kind, so no hit carries a token. `pr_paths` (the PR's changed paths) turns
    a hit on a path the PR changes into cls `exempt`, on `review` and `reply` only (ValueError elsewhere); None,
    the default and what the hook passes, exempts nothing."""
    strict = surface in STRICT_SURFACES
    if pr_paths is not None and not strict:
        raise ValueError(f"pr_paths exempts on review and reply only, not on {surface}")
    if pr_paths and _ODD_BREAK_RE.search(text):
        pr_paths = frozenset()  # rule 4: a break the renderer does not see could join two lint lines into one path
    hits: list[dict] = []
    fenced = False
    block = None  # the open fenced code block (`_fence_step`): its lines get the invisible drop only

    def add(rule: str, cls: str, n: int, match: str) -> None:
        hits.append({"rule": rule, "cls": cls, "line": n, "match": redact(match)})

    for n, line in enumerate(text.splitlines() or [""], 1):
        for rx, what in SECRET_RES:
            if rx.search(line):
                add("secret", "block", n, what)
        for m in ATTRIBUTION_RE.finditer(line):
            add("attribution", "block", n, m.group(0))
        block, code_line = _fence_step(line, block)
        raw = _path_matches(line)
        for m in raw:
            own = changed_path_at(line, m, pr_paths) if pr_paths else None
            if own is not None:
                add("local-path", "exempt", n, own)
            else:
                add("local-path", "block" if strict else "warn", n, m.group(0))
        # a rendered-only hit is never exempt: the PR's file list names the plain spelling only
        for match in spelled_hits(line, raw, code_line):
            add("local-path", "block" if strict else "warn", n, match)
        if tracker:
            for m in tracker[0].finditer(LINK_RE.sub("", line)):
                add("tracker-key", "block" if strict else "warn", n,
                    f"{m.group(0)} (a bare tracker key — link it: {tracker[1] or '<tracker.url_template>'})")
        if surface == "chat":  # a fenced block and a code span are literal text: the chat rules skip them
            if FENCE_RE.match(line):
                fenced = not fenced
                continue
            if fenced:
                continue
            bare = CODE_SPAN_RE.sub("", line)
            for rule, rx in CHAT_SHAPES:
                for m in rx.finditer(bare):
                    add(rule, "warn", n, m.group(0))
    return hits


# ── posts from a tool call ──────────────────────────────────────────────────────────────────────────────────
# The command helpers the retro used first (`_tokens`, `_segments`, `_opts`, `_gh`, `_unheredoc`): one parser for
# the hook that lints a post before it leaves and the retro that finds it afterwards. `scan()` is the whole read
# of one command: `$(cat <<TAG … TAG)` bodies and heredocs cut out first (so a quote inside them cannot end a
# word), line continuations joined, then shell words with the separator before each segment kept.
SEP = {"&&", "||", ";", "|", "&", "(", ")", ";;", "\n"}
_PUNCT = "();<>|&\n"
# a heredoc at the top level of a command: `<<[-]['"]TAG['"]` … a line holding only TAG. Group 1 is the quote,
# 2 the tag, 3 the rest of the opening line, 4 the body (with its last newline).
HEREDOC_RE = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?)^[ \t]*\2[ \t]*$", re.S | re.M)
# `$(cat <<'TAG'\n…\nTAG\n)`: the commit and body idiom, cut out before shlex (a `"` in the body is no word end)
SUBST_RE = re.compile(r"\$\(\s*cat\s*<<-?[ \t]*(['\"]?)(\w+)\1[ \t]*\n(.*?)\n[ \t]*\2[ \t]*\n?\s*\)", re.S)
_MARK = "{}{}"  # a placeholder for a cut body: private-use code points no command holds
MARK_RE = re.compile("([HS])(\\d+)")
# a shell expansion the text still holds: `$NAME`, `${…}`, `$(…)`, `$1`, a backtick — its real text is unknown
EXPAND_RE = re.compile(r"(?<!\\)(?:\$(?:[A-Za-z_{(]|[0-9@*#?$!])|`)")  # `\$`, `` \` `` are literal
_WRITE_BEFORE_RE = re.compile(r"(?:^|[\s;&|(])(?:cat\s*>>?\s*(\S+)|tee\s+(?:-a\s+)?([^\s<>|;&-]\S*))\s*$")
_WRITE_AFTER_RE = re.compile(r"^\s*>>?\s*(\S+)")
FOOTER_RE = re.compile(r"session `[^`\n]+`")  # the self-identifier `kit_profile.py footer` prints
BODY_MAX = 1 << 20  # a body file past 1 MiB is not read: not checked
DENY_RULES = ("secret", "attribution")
CHAT_SEND_VALUES = ("deny", "allow")
# The fast path's candidate test (ctx_adapter.py `_post_candidate` holds the same pattern, kept import-free; a test
# holds the two equal). Run on the command with its line continuations joined. A call it matches either is a
# post `extract` reads, or is positively no post, or is "not checked" — never a silent pass.
POST_CANDIDATE_RE = re.compile(
    r"(?<![\w.-])gh\s+(?:api\b[^\n]*?(?:\s-[fFX]|\s--(?:field|raw-field|input|method)\b|\bgraphql\b)"
    r"|(?:pr|issue)\s+(?:[^\n;&|]*\s)?(?:create|comment|edit|review|merge|close|reopen)\b"
    r"|release\s+(?:create|edit)\b)"
    r"|(?<![\w.-])git\b[^\n]*?\bcommit\b")
# an MCP tool that writes: its last name part holds one of these words (`get_issue`, `search_*`, `list_*` do not)
MCP_WRITE_RE = re.compile(r"(?:^|_)(?:create|add|update|submit|send|post|reply|push|merge|schedule|comment|edit|"
                          r"write|draft|review)(?:_|$)")
# the words that run the next word as the command: `timeout 60 git commit`, `env X=1 gh …`, `if gh …; then`
WRAPPERS = {"env", "command", "builtin", "nice", "ionice", "sudo", "exec", "time", "nohup", "timeout", "xargs",
            "stdbuf", "caffeinate", "chronic", "do", "then", "else", "elif", "if", "while", "until", "!", "{"}
_WRAP_OPTS = {"nice": {"-n"}, "sudo": {"-u", "-g", "-h", "-p", "-C"}, "timeout": {"-s", "-k", "--signal", "--kill-after"},
              "env": {"-u", "-C", "--unset", "--chdir"}, "ionice": {"-c", "-n", "-p"}, "time": {"-f", "-o"},
              "xargs": {"-I", "-n", "-P", "-L", "-d", "-a", "-E", "-s", "--max-args", "--max-procs", "--replace",
                        "--delimiter", "--arg-file"}}
SHELLS = {"bash", "sh", "zsh", "dash"}
# flags that always take the next word as their value, whatever it starts with (`--body "- a list"`)
GIT_COMMIT_VALUES = frozenset({"-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message",
                               "-t", "--template", "--trailer", "--author", "--date", "--cleanup", "--fixup",
                               "--squash", "--pathspec-from-file"})
_GH_TEXT_VALUES = frozenset({"-t", "--title", "-b", "--body", "-F", "--body-file", "-R", "--repo"})


def value_flags(kind: str, verb: str) -> frozenset:
    """The flags of `gh <kind> <verb>` that take a value; a short one may hold it attached (`-bTEXT`)."""
    if kind == "api":
        return frozenset({"-f", "-F", "--field", "--raw-field", "--input", "-H", "--header", "-X", "--method", "-q",
                          "--jq", "-t", "--template", "-p", "--preview", "--hostname", "--cache"})
    if kind == "release":
        return frozenset({"-n", "--notes", "-F", "--notes-file", "-t", "--title", "--target", "-R", "--repo",
                          "--discussion-category", "--notes-start-tag"})
    if verb == "merge":
        return frozenset({"-t", "--subject", "-b", "--body", "-F", "--body-file", "-A", "--author-email",
                          "--match-head-commit", "-R", "--repo"})
    if verb in ("close", "reopen"):
        return frozenset({"-c", "--comment", "-r", "--reason", "-R", "--repo"})
    if verb in ("create", "edit"):
        return _GH_TEXT_VALUES | {"-B", "--base", "-H", "--head", "-l", "--label", "-a", "--assignee", "-m",
                                  "--milestone", "-p", "--project", "-T", "--template", "--add-label",
                                  "--remove-label", "--add-assignee", "--add-reviewer"} | (
            {"-r", "--reviewer"} if kind == "pr" else set())
    return _GH_TEXT_VALUES


def join_continuations(cmd: str) -> str:
    """`cmd` with every backslash-newline outside single quotes removed, as the shell reads it."""
    out, i, n, sq, dq = [], 0, len(cmd), False, False
    while i < n:
        c = cmd[i]
        if sq:
            out.append(c)
            sq = c != "'"
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            if cmd[i + 1] == "\n":
                i += 2
                continue
            out.append(cmd[i:i + 2])
            i += 2
            continue
        if c == "'" and not dq:
            sq = True
        elif c == '"':
            dq = not dq
        out.append(c)
        i += 1
    return "".join(out)


_OPS_RE = re.compile(r";;&?|;&|&&|\|\||\|&|[();|&\n]")  # the control operators a merged punctuation token holds


def _split_ops(t: str) -> list[str]:
    """A token made only of `( ) ; | &` and newlines → its operators, longest first: shlex glues adjacent
    punctuation into one token (`);`, `));`, `&&(`, `)|`), and each part separates on its own. `|&` is a pipe,
    `;&` and `;;&` end a `case` arm like `;;`. Any other token is returned whole."""
    if not t or not set(t) <= set("();|&\n") or t in SEP:
        return [t]
    return [{"|&": "|", ";&": ";;", ";;&": ";;"}.get(op, op) for op in _OPS_RE.findall(t)]


def _raw_tokens(cmd: str) -> list[str]:
    """Shell words; a newline outside quotes is a separator token (`\\n`), and a glued punctuation token is split
    into its operators (`_split_ops`). Raises ValueError on unbalanced quotes."""
    lx = shlex.shlex(join_continuations(cmd), posix=True, punctuation_chars=_PUNCT)
    lx.whitespace = " \t\r"
    lx.whitespace_split = True
    return [op for t in lx for op in _split_ops(t)]


def _tokens(cmd: str) -> list[str]:
    """Shell words (see `_raw_tokens`); [] on unbalanced quotes: no argument-level check for this command."""
    try:
        return _raw_tokens(cmd)
    except ValueError:
        return []


def _is_sep(t: str) -> bool:
    """A control operator; `_raw_tokens` has already split a glued one (`);`) into its parts."""
    return t in SEP


def _segments_sep(tokens: list[str]) -> list[tuple[list[str], str]]:
    """[(segment, the separator before it)]; the first segment's is ``."""
    out, cur, sep = [], [], ""
    for t in tokens:
        if _is_sep(t):
            if cur:
                out.append((cur, sep))
                cur = []
                sep = t
            else:
                sep = t if t != "\n" or not sep else sep  # `a &&\n b`: the `&&` counts
        else:
            cur.append(t)
    if cur:
        out.append((cur, sep))
    return out


def _segments(tokens: list[str]) -> list[list[str]]:
    return [s for s, _ in _segments_sep(tokens)]


def _opts(args: list[str], values: frozenset | set = frozenset()) -> dict[str, list[str]]:
    """`--flag value`, `--flag=value` and `-f value` → {flag: [values]}. A flag in `values` always takes the next
    word (`-m "- a list"`), and a short one takes an attached value (`-mTEXT`, `-am TEXT`); any other flag takes the
    next word unless it starts with `-`, so a flag followed by another flag is boolean."""
    o: dict[str, list[str]] = {}
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-") and len(a) > 1:
            if "=" in a and a.startswith("--"):
                k, v = a.split("=", 1)
                o.setdefault(k, []).append(v)
            elif a in values:
                o.setdefault(a, []).append(args[i + 1] if i + 1 < len(args) else "")
                i += 1
            elif values and not a.startswith("--") and len(a) > 2:  # `-bTEXT`, `-am TEXT`: getopt's short cluster
                for j in range(1, len(a)):
                    f = "-" + a[j]
                    if f in values:
                        if a[j + 1:]:
                            o.setdefault(f, []).append(a[j + 1:])
                        else:
                            o.setdefault(f, []).append(args[i + 1] if i + 1 < len(args) else "")
                            i += 1
                        break
                    o.setdefault(f, []).append("")
            elif i + 1 < len(args) and not args[i + 1].startswith("-"):
                o.setdefault(a, []).append(args[i + 1])
                i += 1
            else:
                o.setdefault(a, []).append("")
        i += 1
    return o


def _unheredoc(v: str) -> str:
    """`$(cat <<'EOF'\\n…\\nEOF\\n)` (the usual commit / body idiom) → the text between the markers."""
    m = re.match(r"\s*\$\(\s*cat\s*<<-?\s*['\"]?(\w+)['\"]?\n(.*?)\n\s*\1\s*\n?\s*\)\s*$", v, re.S)
    return m.group(2) if m else v


def _command_at(seg: list[str]) -> int | None:
    """The index of the word a segment runs, past `VAR=value` prefixes and wrapper words with their options."""
    i = 0
    while i < len(seg):
        t = seg[i]
        if re.match(r"^[A-Za-z_]\w*=", t):
            i += 1
            continue
        b = os.path.basename(t)
        if b in WRAPPERS:
            i += 1
            opts = _WRAP_OPTS.get(b, set())
            while i < len(seg) and seg[i].startswith("-") and len(seg[i]) > 1:
                i += 2 if seg[i] in opts else 1
            if b == "timeout" and i < len(seg):
                i += 1  # the duration
            continue
        return i
    return None


def _gh(seg: list[str], strict: bool = False) -> tuple[str, str, list[str]] | None:
    """(`pr`|`issue`|`api`|`release`, verb, rest) when the segment runs `gh`. `strict` (the hook): only `gh` as the
    command word, so `echo gh pr comment …` is no post; the retro looks anywhere, a finder that may over-find."""
    if strict:
        at = _command_at(seg)
        starts = [at] if at is not None else []
    else:
        starts = [i for i, t in enumerate(seg) if os.path.basename(t) == "gh"][:1]
    for i in starts:
        if os.path.basename(seg[i]) != "gh" or i + 1 >= len(seg):
            return None
        if seg[i + 1] == "api":
            return "api", "", seg[i + 2:]
        if seg[i + 1] in ("pr", "issue", "release") and i + 2 < len(seg):
            if seg[i + 1] == "release" and not strict:
                return None  # the retro reads pr, issue and api only, as it did
            return seg[i + 1], seg[i + 2], seg[i + 3:]
        return None
    return None


def _git_commit(seg: list[str]) -> tuple[list[str], list[str]] | None:
    """(git's own options, commit's arguments) when the segment runs `git [-C dir] [-c k=v] commit …`, wrappers
    (`timeout 60`, `env X=1`) skipped."""
    at = _command_at(seg)
    if at is None or os.path.basename(seg[at]) != "git":
        return None
    toks = seg[at:]
    i = 1
    while i < len(toks) and toks[i].startswith("-"):
        i += 2 if toks[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
    if i < len(toks) and toks[i] == "commit":
        return toks[1:i], toks[i + 1:]
    return None


def split_heredocs(cmd: str, docs: list | None = None) -> tuple[str, dict[str, str]]:
    """(the command with every top-level heredoc body cut out, {path: body} for each heredoc that writes a file —
    `cat > f <<EOF`, `cat <<EOF > f`, `tee f <<EOF`). Each cut heredoc leaves `<< <mark>` in the command; with
    `docs` given, its (body, quoted tag) is appended there, the mark's number its index — the stdin a `-F -`
    reads. A heredoc inside `$(…)` on its own line stays in the command (see `scan` for the `$(cat <<…)` idiom)."""
    writes: dict[str, str] = {}
    out, pos = [], 0
    for m in HEREDOC_RE.finditer(cmd):
        if m.start() < pos:
            continue
        line_start = cmd.rfind("\n", 0, m.start()) + 1
        before = cmd[line_start:m.start()]
        if "$(" in before:
            continue
        body = m.group(4)[:-1] if m.group(4).endswith("\n") else m.group(4)
        w = _WRITE_BEFORE_RE.search(before)
        path = (w.group(1) or w.group(2)) if w else None
        if not path:
            a = _WRITE_AFTER_RE.match(m.group(3))
            path = a.group(1) if a else None
        if path:
            writes[path.strip("'\"")] = body
        if docs is not None:
            docs.append((body, bool(m.group(1))))
            out.append(cmd[pos:m.start()] + "<< " + _MARK.format("H", len(docs) - 1) + m.group(3))
        else:
            out.append(cmd[pos:m.start()] + f"<<{m.group(1)}{m.group(2)}{m.group(1)}{m.group(3)}")
        pos = m.end()
    out.append(cmd[pos:])
    return "".join(out), writes


def _resolve(path: str, cwd: str) -> str:
    return os.path.normpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(path)))


def read_body(path: str, writes: dict[str, str], cwd: str = "") -> str | None:
    """A body file's text: the heredoc in the same command that writes it first, then the file on disk; None when
    it cannot be read (stdin `-`, missing, unreadable, too large) — "not checked", never clean. `extract` reads
    stdin itself (`Scan.stdin`) before it calls this."""
    if not path or path == "-":
        return None
    if path in writes:
        return writes[path]
    want = _resolve(path, cwd)
    for p, body in writes.items():
        if _resolve(p, cwd) == want:
            return body
    try:
        if os.path.getsize(want) > BODY_MAX:
            return None
        with open(want, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def _is_redir(t: str) -> bool:
    return bool(t) and set(t) <= set("<>&|") and ("<" in t or ">" in t)


class Scan:
    """One command read whole: `segments` [(args, separator before, redirections [(op, target)])], `writes` (a
    heredoc that writes a file), `ok` False when the words do not parse (unbalanced quotes)."""

    def __init__(self, cmd: str):
        self.subs: list[tuple[str, bool]] = []
        self.docs: list[tuple[str, bool]] = []

        def cut(m: re.Match) -> str:
            self.subs.append((m.group(3), bool(m.group(1))))
            return _MARK.format("S", len(self.subs) - 1)

        flat, self.writes = split_heredocs(SUBST_RE.sub(cut, cmd), self.docs)
        self.writes = {p: self.expand(b) for p, b in self.writes.items()}
        self.flat = join_continuations(flat)
        try:
            toks, self.ok = _raw_tokens(self.flat), True
        except ValueError:
            toks, self.ok = [], False
        self.segments: list[tuple[list[str], str, list[tuple[str, str]]]] = []
        self.full = _segments(toks)  # each segment's words, redirections kept: what the retro reads
        for seg, sep in _segments_sep(toks):
            args, redirs, i = [], [], 0
            while i < len(seg):
                if _is_redir(seg[i]):
                    redirs.append((seg[i], seg[i + 1] if i + 1 < len(seg) else ""))
                    i += 2
                    continue
                args.append(seg[i])
                i += 1
            if args:
                self.segments.append((args, sep, redirs))

    def expand(self, v: str) -> str:
        """`v` with every cut body put back: the text it stands for."""
        return MARK_RE.sub(lambda m: (self.subs if m.group(1) == "S" else self.docs)[int(m.group(2))][0], v)

    def dynamic(self, v: str) -> bool:
        """True when the text `v` stands for holds a shell expansion the hook cannot know (`$X`, `$(…)`, a backtick):
        outside single quotes, or in a heredoc body with an unquoted tag."""
        for m in MARK_RE.finditer(v):
            body, quoted = (self.subs if m.group(1) == "S" else self.docs)[int(m.group(2))]
            if not quoted and EXPAND_RE.search(body):
                return True
        bare = MARK_RE.sub("", v)
        return bool(EXPAND_RE.search(bare)) and f"'{bare}'" not in self.flat

    def words(self) -> list[list[str]]:
        """Each segment's words, redirections kept, with every cut body put back (what the retro reads)."""
        return [[self.expand(t) for t in seg] for seg in self.full]

    def stdin(self, i: int, cwd: str) -> str | None:
        """The text segment `i` reads on stdin: its heredoc, `<<< word`, `< file`, or a `cat`/`echo`/`printf` piped
        into it; None when stdin comes from elsewhere (a program's output, the terminal)."""
        args, sep, redirs = self.segments[i]
        for op, target in redirs:
            if op == "<<":
                m = MARK_RE.fullmatch(target)
                return self.docs[int(m.group(2))][0] + "\n" if m and m.group(1) == "H" else None
            if op == "<<<":
                return self.expand(target) + "\n"
            if op == "<":
                return read_body(target, self.writes, cwd)
        if sep != "|" or i == 0:
            return None
        prev = self.segments[i - 1][0]
        at = _command_at(prev)
        if at is None:
            return None
        word, rest = os.path.basename(prev[at]), [self.expand(t) for t in prev[at + 1:]]
        if word == "cat":
            files = [t for t in rest if not t.startswith("-") or t == "-"]
            if not files or files == ["-"]:
                return self.stdin(i - 1, cwd)
            parts = [read_body(f, self.writes, cwd) for f in files]
            return None if any(p is None for p in parts) else "".join(parts)
        if word == "echo":
            while rest and re.fullmatch(r"-[neE]+", rest[0]):
                rest = rest[1:]
            return " ".join(rest) + "\n"
        if word == "printf" and len(rest) == 1 and "%" not in rest[0]:
            return rest[0]
        return None

    def generated(self, upto: int, cwd: str) -> set[str]:
        """The paths segments before `upto` write (`>`, `>>`, `tee`, a `cp`/`mv` target), resolved."""
        out: set[str] = set()
        for args, _, redirs in self.segments[:upto]:
            for op, target in redirs:
                if ">" in op and target and not target.isdigit():
                    out.add(_resolve(self.expand(target), cwd))
            at = _command_at(args)
            if at is None:
                continue
            word, rest = os.path.basename(args[at]), [t for t in args[at + 1:] if not t.startswith("-")]
            if word == "tee":
                out.update(_resolve(self.expand(t), cwd) for t in rest)
            elif word in ("cp", "mv", "install") and rest:
                out.add(_resolve(self.expand(rest[-1]), cwd))
        return out


def scan(cmd: str) -> Scan:
    return Scan(cmd)


def _post(surface: str, what: str, texts: list[tuple[str, str | None]], **extra) -> dict:
    return {"surface": surface, "what": what, "texts": texts, "chat": extra.get("chat"),
            "footer": bool(extra.get("footer"))}


def _chat_kind(name: str) -> str | None:
    """`send`, `draft` or None for an MCP tool, told by its name the way session_stats.py counts Slack calls."""
    low = name.lower()
    if not low.startswith("mcp__") or "slack" not in low:
        return None
    tail = low.rsplit("__", 1)[-1]
    if "draft" in tail:
        return "draft"
    if re.search(r"(?:send|post|schedule)_?message|chat_?post|reply", tail):
        return "send"
    return None


MCP_TEXT_KEYS = ("title", "body", "comment", "commit_title", "commit_message")
MCP_UNREAD_KEYS = ("content", "files", "description", "text", "markdown", "markdown_text", "document_content")


def _mcp_post(name: str, inp: dict) -> dict | None:
    """A GitHub or Slack MCP tool that writes (`MCP_WRITE_RE` on its last name part); a read tool is no post. A
    text field it does not lint (a file's content, a canvas) is "not checked"."""
    low = name.lower()
    tool = name.rsplit("__", 1)[-1]
    if not (low.startswith("mcp__") and ("github" in low or "slack" in low) and MCP_WRITE_RE.search(tool.lower())):
        return None
    chat = _chat_kind(name)
    if chat:
        text = next((inp[k] for k in ("message", "text", "markdown_text", "content") if isinstance(inp.get(k), str)), "")
        return _post("chat", tool, [("message", text)], chat=chat)
    unread = [(f"{k} (file contents and canvases are not read)", None) for k in MCP_UNREAD_KEYS if inp.get(k)]
    if "github" in low and "file" in tool.lower() and isinstance(inp.get("message"), str):  # create_or_update_file
        return _post("commit", tool, [("commit message", inp["message"])] + unread)
    texts = [(k, inp[k]) for k in MCP_TEXT_KEYS if isinstance(inp.get(k), str)]
    if not texts and not unread:
        return None
    is_pr = bool(re.search(r"create_pull_request$", tool))
    surface = "commit" if "merge" in tool.lower() else "pr" if is_pr else "comment"
    return _post(surface, tool, texts + unread, footer=is_pr and isinstance(inp.get("body"), str))


def extract(tool_name: str, tool_input: dict, cwd: str = "") -> dict | None:
    """The post one tool call makes, or None: {surface, what, texts: [(label, text | None)], chat, footer}.
    `surface` is `pr`, `comment`, `commit` or `chat`; a text of None could not be read (not checked); `chat` is
    `send` or `draft` on a chat tool; `footer` asks for the session self-identifier (a new PR's body). A command
    with several posts returns them merged: one verdict for the call. A command the candidate test matches that
    does not parse is a post with nothing read: "not checked", never a silent pass."""
    if not isinstance(tool_input, dict):
        return None
    if tool_name != "Bash":
        return _mcp_post(str(tool_name or ""), tool_input)
    cmd = tool_input.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        return None
    return _merge(_bash_posts(cmd, cwd, 0))


def _merge(posts: list[dict]) -> dict | None:
    if not posts:
        return None
    if len(posts) == 1:
        return posts[0]
    rank = ("commit", "comment", "pr")
    return _post(max((p["surface"] for p in posts), key=rank.index), " + ".join(p["what"] for p in posts),
                 [(f"{p['what']} {lab}", t) for p in posts for lab, t in p["texts"]],
                 footer=any(p["footer"] for p in posts))


def _unparsed(why: str) -> dict:
    return _post("comment", "a post command", [(f"command ({why})", None)])


def _bash_posts(cmd: str, cwd: str, depth: int) -> list[dict]:
    candidate = bool(POST_CANDIDATE_RE.search(join_continuations(cmd)))
    if depth > 3:
        return [_unparsed("nested too deep")] if candidate else []
    sc = Scan(cmd)
    if not sc.ok:
        return [_unparsed("its quotes do not parse")] if candidate else []
    posts: list[dict] = []
    for i, (args, _, _) in enumerate(sc.segments):
        if args[0] == "cd" and len(args) > 1:  # later segments of this command run there
            cwd = _resolve(sc.expand(args[1]), cwd)
            continue
        at = _command_at(args)
        if at is not None and os.path.basename(args[at]) in SHELLS and at + 1 < len(args):
            c = next((k for k in range(at + 1, len(args)) if re.fullmatch(r"-[a-z]*c[a-z]*", args[k])), None)
            if c is not None and c + 1 < len(args):  # `bash -c '…'`: the string is a command of its own
                posts += _bash_posts(sc.expand(args[c + 1]), cwd, depth + 1)
                continue
        if at is not None and args[at] == "eval":
            posts += _bash_posts(" ".join(sc.expand(t) for t in args[at + 1:]), cwd, depth + 1)
            continue
        p = _bash_post(sc, i, cwd)
        if p:
            posts.append(p)
        if at is not None and os.path.basename(args[at]) in SHELLS and all(t.startswith("-") for t in args[at + 1:]):
            text = sc.stdin(i, cwd)  # `bash <<'EOF' … EOF`, `echo '…' | sh`: the script is the stdin
            if text and POST_CANDIDATE_RE.search(text):
                posts += _bash_posts(text, cwd, depth + 1)
                continue
        for t in args:  # `"$(gh pr create …)"`, `` `git commit …` ``: a post inside a quoted command substitution
            live = re.sub(r"\\[`$]", "", t)  # `\`` and `\$` are literal, and so is a single-quoted word
            if ("$(" in live or "`" in live) and f"'{t}'" not in sc.flat and POST_CANDIDATE_RE.search(live):
                inner = re.findall(r"\$\((.*)\)|`([^`]*)`", live, re.S)
                posts += [q for a, b in inner for q in _bash_posts(a or b, cwd, depth + 1)]  # each level: the rule below
    if candidate and not posts and _unexplained(sc):
        return [_unparsed("a post form the parser did not place")]
    return posts


# The words after these command words are data, never a command: `echo gh pr comment …`, `grep "git commit" …`
TEXT_COMMANDS = frozenset({"echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "ack", "sed", "awk", "jq", "cat",
                           "head", "tail", "wc", "sort", "uniq", "less", "test", "[", "[[", ":", "true", "false"})


def _unexplained(sc: Scan) -> bool:
    """True when the candidate test (`POST_CANDIDATE_RE`, the one list of posting forms) still matches after every
    place it may match without a post is blanked out: a `gh`/`git` command word (the segment was read: a post, a
    read verb like `gh pr view`, `git log --grep commit`, or a post form that types no text like `git commit
    --no-edit`), the arguments of a `TEXT_COMMANDS` word, and any one word that holds the whole match (a quoted
    mention: `grep "gh pr comment"`). What is left is a post form the parser did not place on a command word (a
    separator it lost, `ssh h gh pr comment …`, `find -exec git commit …`, an unquoted backtick): "not checked"."""
    rest = []
    for args, _, _ in sc.segments:
        at = _command_at(args)
        words = list(args)
        if at is not None:
            word = os.path.basename(words[at])
            if word in ("gh", "git"):
                words[at] = "_"
            elif word in TEXT_COMMANDS:
                words[at + 1:] = []
        rest.append(" ".join("_" if POST_CANDIDATE_RE.search(w) else w for w in words))
    return bool(POST_CANDIDATE_RE.search("\n".join(rest)))


def _value(sc: Scan, label: str, v: str) -> list[tuple[str, str | None]]:
    """The text a flag's value stands for, and a "not checked" entry beside it when it holds a shell expansion: the
    literal text is still linted (a token typed beside `$X` still leaves)."""
    text = _unheredoc(sc.expand(v))
    bare = MARK_RE.sub("", v)
    # in double quotes the shell drops the `\` of `\$` and `` \` ``; shlex keeps it
    if f"'{bare}'" not in sc.flat and not MARK_RE.search(v):
        text = re.sub(r"\\([$`])", r"\1", text)
    if sc.dynamic(v):
        return [(label, text), (f"{label} (holds an unexpanded `$…` or backtick)", None)]
    return [(label, text)]


def _body_file(sc: Scan, i: int, label: str, path: str, cwd: str) -> list[tuple[str, str | None]]:
    """A body file's text: `-` (or `/dev/stdin`) is the segment's stdin, a heredoc that writes it wins, a file an
    earlier segment of this command writes is not checked (the disk copy is stale), else the file on disk."""
    path = sc.expand(path)
    if path in ("-", "/dev/stdin"):
        text = sc.stdin(i, cwd)
        return [(label, text)] if text is not None else [(f"{label} (stdin from another program)", None)]
    in_writes = path in sc.writes or any(_resolve(p, cwd) == _resolve(path, cwd) for p in sc.writes)
    if not in_writes and _resolve(path, cwd) in sc.generated(i, cwd):
        return [(f"{label} (a file this command writes first)", None)]
    text = read_body(path, sc.writes, cwd)
    if text is None:
        return [(f"{label} (a missing or unreadable file)", None)]
    if in_writes and any(sc.docs[k][0] == text and not sc.docs[k][1] and EXPAND_RE.search(text)
                         for k in range(len(sc.docs))):
        return [(label, text), (f"{label} (holds an unexpanded `$…` or backtick)", None)]
    return [(label, text)]


def _bash_post(sc: Scan, i: int, cwd: str) -> dict | None:
    seg = sc.segments[i][0]
    gc = _git_commit(seg)
    if gc:
        pre, args = gc
        wd = _resolve(sc.expand(pre[pre.index("-C") + 1]), cwd) if "-C" in pre[:-1] else cwd
        o = _opts(args, GIT_COMMIT_VALUES)
        texts: list[tuple[str, str | None]] = []
        msgs = o.get("--message", []) + o.get("-m", [])
        if msgs:
            parts = [_value(sc, "commit message", m) for m in msgs]
            texts.append(("commit message", "\n\n".join(p[0][1] for p in parts)))
            texts += [e for p in parts for e in p[1:]]
        files = o.get("-F") or o.get("--file")
        if files and not msgs:
            texts += _body_file(sc, i, "commit message", files[-1], wd)
        for tr in o.get("--trailer", []):  # `--trailer "K: v"` or `K=v` lands in the message as `K: v`
            t = sc.expand(tr)
            if re.match(r"^[\w-]+\s*=", t):
                t = re.sub(r"^([\w-]+)\s*=\s*", r"\1: ", t)
            texts.append(("commit trailer", t))
            if sc.dynamic(tr):
                texts.append(("commit trailer (holds an unexpanded `$…` or backtick)", None))
        # no -m, -F or --trailer: the editor, `--no-edit`, `-C <commit>` — this call types no new text
        return _post("commit", "git commit", texts) if texts else None
    g = _gh(seg, strict=True)
    if g is None:
        return None
    kind, verb, rest = g
    o = _opts(rest, value_flags(kind, verb))
    if kind == "api":
        return _api_post(sc, i, rest, o, cwd)
    if kind == "release":
        if verb not in ("create", "edit"):
            return None
        texts = []
        title = o.get("--title") or o.get("-t")
        if title:
            texts += _value(sc, "title", title[-1])
        notes = o.get("--notes") or o.get("-n")
        nfile = o.get("--notes-file") or o.get("-F")
        if notes:
            texts += _value(sc, "notes", notes[-1])
        elif nfile:
            texts += _body_file(sc, i, "notes", nfile[-1], cwd)
        return _post("comment", f"gh release {verb}", texts) if texts else None
    if verb == "merge" and kind == "pr":
        texts = []
        for k, flags in (("subject", ("--subject", "-t")), ("body", ("--body", "-b"))):
            v = next((o[f][-1] for f in flags if o.get(f)), None)
            if v is not None:
                texts += _value(sc, f"merge {k}", v)
        bf = o.get("--body-file") or o.get("-F")
        if bf:
            texts += _body_file(sc, i, "merge body", bf[-1], cwd)
        return _post("commit", "gh pr merge", texts) if texts else None
    if verb in ("close", "reopen"):
        c = o.get("--comment") or o.get("-c")
        return _post("comment", f"gh {kind} {verb}", _value(sc, "comment", c[-1])) if c and c[-1] else None
    if verb not in ("create", "comment", "edit", "review"):
        return None
    texts = []
    title = o.get("--title") or o.get("-t")
    if title:
        texts += _value(sc, "title", title[-1])
    inline = o.get("--body") or o.get("-b")
    files = o.get("--body-file") or o.get("-F")
    if inline:
        texts += _value(sc, "body", inline[-1])
    elif files:
        texts += _body_file(sc, i, "body", files[-1], cwd)
    elif kind == "pr" and verb == "create" and any(k.startswith("--fill") or k == "-f" for k in o):
        texts.append(("body (`--fill`: the commits' messages)", None))
    if not texts:
        return None
    new_pr = kind == "pr" and verb == "create"
    return _post("pr" if kind == "pr" and verb in ("create", "edit") else "comment", f"gh {kind} {verb}", texts,
                 footer=new_pr and bool(inline or files))


def _api_post(sc: Scan, i: int, rest: list[str], o: dict, cwd: str) -> dict | None:
    """`gh api`: every `-f/-F` field whose key ends in body/title/message (`comments[][body]` too), the `query` of
    `graphql`, and `--input <file|->` read like a body file."""
    graphql = "graphql" in rest
    texts: list[tuple[str, str | None]] = []
    for flag in ("-f", "-F", "--field", "--raw-field"):
        for v in o.get(flag, []):
            k, _, val = v.partition("=")
            leaf = (re.findall(r"[^\[\]]+", k) or [""])[-1].lower()
            if leaf.endswith(("body", "title", "message")) or (graphql and leaf == "query"):
                label = f"api {leaf}"
                if val.startswith("@") and flag in ("-F", "--field"):
                    texts += _body_file(sc, i, label, val[1:], cwd)
                else:
                    texts += _value(sc, label, val)
    for path in o.get("--input", [])[-1:]:
        texts += _body_file(sc, i, "api input", path, cwd)
    return _post("comment", "gh api", texts) if texts else None


def chat_send_setting() -> str:
    """`outbound.chat_send` from the env store: `deny` (the default, also with no store) or `allow`. Any other value
    raises ValueError naming it, as does a store that does not load, so the hook denies with that reason instead
    of reading either as a setting."""
    import kit_profile as profile
    try:
        val = profile.get("outbound.chat_send", "deny")
    except SystemExit:  # kit_profile's one-line error for a broken store: the default holds, said aloud
        raise ValueError("outbound.chat_send unreadable (the env store does not load)") from None
    if val is None or val == "":
        return "deny"
    if val not in CHAT_SEND_VALUES:
        raise ValueError(f"outbound.chat_send is {val!r}, not one of {', '.join(CHAT_SEND_VALUES)}")
    return val


def check_post(post: dict, tracker=None, chat_send: str | None = None) -> dict:
    """The hook's verdict on one post: {deny: [lines], warn: [lines], unchecked: [labels]}. No line carries a token.
    `tracker` and `chat_send` default to the env store's (`tracker_rule()`, `chat_send_setting()`); a store the
    tracker rule cannot read turns into one warning, so the deny rules still run."""
    deny: list[str] = []
    warn: list[str] = []
    unchecked: list[str] = []
    what = post["what"]
    if tracker is None and post["surface"] != "commit":
        try:
            tracker = tracker_rule()
        except NotChecked as e:
            warn.append(f"tracker-key not checked: {e}")
    if post.get("chat") == "send":
        try:
            setting = chat_send if chat_send is not None else chat_send_setting()
        except ValueError as e:
            setting = "deny"
            deny.append(f"chat-send: {e} — a direct send stays denied until it is `allow` or `deny`")
        else:
            if setting != "allow":
                deny.append(f"chat-send: `{what}` sends a chat message; a session drafts it (the draft tool) and the "
                            "user sends it — set `outbound.chat_send` to `allow` in the env store to let sends through")
    lint_surface = {"commit": "comment"}.get(post["surface"], post["surface"])
    for label, text in post["texts"]:
        if text is None:
            unchecked.append(label)
            warn.append(f"not checked: the {label} of `{what}` could not be read, so it was not linted — lint "
                        f"the text yourself: outbound_lint.py <file> --surface {lint_surface}")
            continue
        for h in lint_text(text, lint_surface, tracker if post["surface"] != "commit" else None):
            if post["surface"] == "commit" and h["rule"] not in DENY_RULES:
                continue
            line = f"{h['rule']} in the {label} line {h['line']}: {h['match']}"
            (deny if h["rule"] in DENY_RULES else warn).append(line)
    if post.get("footer"):
        bodies = [t for lab, t in post["texts"] if lab.endswith("body") and "merge" not in lab and t is not None]
        if bodies and not any(FOOTER_RE.search(b) for b in bodies):
            warn.append(f"missing-footer: the body of `{what}` has no `session `<name>`` line "
                        "(`kit_profile.py footer` prints it)")
    return {"deny": deny, "warn": warn, "unchecked": unchecked}


def _items(raw: str, as_items: bool) -> list[tuple[str, str]]:
    if not as_items:
        return [("", raw)]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise NotChecked(f"--items input is not JSON ({e})") from None
    if not isinstance(data, list):
        raise NotChecked("--items input is not a JSON array")
    out: list[tuple[str, str]] = []
    for i, it in enumerate(data):
        if isinstance(it, str):
            out.append((f"[{i}]", it))
        elif isinstance(it, dict) and isinstance(it.get("text"), str) and isinstance(it.get("label", ""), str):
            out.append((it.get("label") or f"[{i}]", it["text"]))
        else:
            raise NotChecked(f"--items entry {i} is neither a string nor a {{label, text}} object")
    return out


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # a bad flag is "not checked" (3), never mistaken for a block hit (2)
        self.print_usage(sys.stderr)
        print(f"outbound_lint.py: {message}", file=sys.stderr)
        sys.exit(3)


def main(argv: list[str]) -> int:
    ap = _Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", help="the text to check, or - for stdin")
    ap.add_argument("--surface", required=True, choices=SURFACES)
    ap.add_argument("--items", action="store_true", help="the input is a JSON array of {label, text} (or strings)")
    ap.add_argument("--json", action="store_true", help="print the hits as one JSON array")
    ap.add_argument("--pr-files", metavar="FILES_JSON",
                    help="the PR's file list: a file it changes under .claude/, .context/ or .worktrees/ is exempt "
                         "(review and reply only)")
    args = ap.parse_args(argv)
    if args.pr_files is not None and args.surface not in STRICT_SURFACES:
        ap.error(f"--pr-files is for --surface review or reply only, not {args.surface}")
    if args.pr_files == "":
        ap.error("--pr-files needs a file")
    try:
        pr_paths = None
        if args.pr_files is not None:
            try:
                pr_paths = pr_path_set(json.loads(Path(args.pr_files).read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
                raise NotChecked(f"cannot read --pr-files {args.pr_files}: {e}") from None
        try:
            raw = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise NotChecked(f"cannot read {args.file}: {e}") from None
        items = _items(raw, args.items)
        tracker = tracker_rule()
        hits: list[dict] = []
        for label, text in items:
            for h in lint_text(text, args.surface, tracker, pr_paths):
                hits.append({**h, "item": label} if label else h)
    except NotChecked as e:
        print(f"outbound_lint.py: not checked — {e}", file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(hits, ensure_ascii=False))
    else:
        for h in hits:
            where = f"{h['item']} " if h.get("item") else ""
            print(f"{h['cls']} {h['rule']} {where}line {h['line']}: {h['match']}")
    if any(h["cls"] == "block" for h in hits):
        return 2
    return 1 if any(h["cls"] != "exempt" for h in hits) else 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as e:  # noqa: BLE001  an unexpected crash is "not checked", never a pass or a warn
        print(f"outbound_lint.py: not checked — {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(3)
