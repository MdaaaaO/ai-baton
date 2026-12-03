#!/usr/bin/env python3
"""outbound_lint.py — one lint for every text that leaves the workspace (a review, a thread reply, a PR body, a
comment, a chat message, a doc comment, a report).

Rules, one list each, so every posting path and every after-the-fact finder reads the same shapes:
  local-path     a workspace path (`.context/`, `.worktrees/`, `.claude/`, a scratchpad, `/tmp/`, `.cache/tmp`,
                 the kit's temp dirs, `/run/user/`, a home dir, `~/`) — `PATH_SHAPES`, `PATH_RE`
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

Usage:
  outbound_lint.py <file | -> --surface review|reply|pr|comment|chat|doc-comment|report [--items] [--json]
      One line per hit on stdout: `<class> <rule> [<item>] line <n>: <matched text>` (a secret prints its kind).
      `--items`: the input is a JSON array of `{"label": "…", "text": "…"}` objects (or plain strings, labelled
      by their index); each hit names its item. `--json`: one JSON array of hit objects instead.
      Exit 0 clean, 1 only `warn` hits, 2 a `block` hit, 3 not checked (unreadable input, a bad flag, an
      unreadable env store, a `tracker.key_regex` that does not compile cleanly, a POSIX class included).
      Nothing goes to stderr unless the exit is 3, so a caller treats any stderr as "not checked".
      A home shape inside a URL (`https://host/home/x`) is exempt: a web path, not a local one.
Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import re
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
# glued to a word (`foo.claude/`) stays out while `..claude/` or `\u00e9.context/` is still caught; the store shape
# ignores case. The home shape is an absolute path whose segment is a home root: it starts at a `/` not glued to a
# word, `.` or `~` (so `app/users/x.py`, `docs/home/x` and `./home/<user>` pass), `/home/` in any case, `/Users/`
# as macOS and Windows write it, lowercase `/users/` only under a WSL mount (`/mnt/c/users/`); a `/` after `:` or
# `/` still counts, so `file:///home/<user>`, `ssh://h/home/<user>` and `C:/Users/<user>` are refused. The one
# deliberate exemption: a home shape wholly inside an http(s) URL (`https://host/home/x`) is a web path, and
# `path_hits` drops it.
PATH_SHAPES: list[tuple[str, str]] = [
    (r"(?<![A-Za-z0-9_])(?i:\.context/)", "the workspace store"),
    (r"(?i:\.worktrees/)", "a worktree dir"),
    (r"(?<![A-Za-z0-9_])\.claude/", "a .claude dir"),
    (r"scratchpad", "a scratchpad"),
    (r"/tmp/", "a temp dir"),
    (r"\.cache/tmp", "a cache temp dir"),
    (r"(?:claude|ai-baton)-kit(?:-\d+)?/", "a kit temp dir"),
    (r"/run/user/", "a runtime dir"),
    (r"(?P<home>(?<![A-Za-z0-9_.~])/(?:[^\s/]+/)*?(?:(?i:home)|Users|(?<=/mnt/[A-Za-z]/)(?i:users))/)",
     "a home dir"),
    (r"(?<![\w/])~/", "a home dir"),
]
PATH_RE = re.compile("|".join(f"(?:{rx})" for rx, _ in PATH_SHAPES))
URL_RE = re.compile(r"https?://[^\s<>()\[\]\"'`,]+", re.I)  # a web URL, cut at a link or list delimiter
SECRET_RES = [(re.compile(rx), what) for rx, what in SECRET_SHAPES]

CHAT_SHAPES: list[tuple[str, re.Pattern]] = [
    ("chat-heading", re.compile(r"^ {0,3}#{1,6}\s+\S.*$")),
    ("chat-table", re.compile(r"^\s*\|.*\|\s*$")),
    ("chat-mention", re.compile(r"(?<![\w<@])@[A-Za-z][\w.-]*")),
    ("chat-url", re.compile(r"(?<![<|\w])https?://[^\s<>|]+")),
]
FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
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


def path_hits(line: str) -> list[str]:
    """Every local-path match in one line, minus a home shape wholly inside a web URL (the one exemption, see
    PATH_SHAPES): a match that runs past the URL (`(https://e.com)/home/<user>`) is still a hit."""
    urls = [m.span() for m in URL_RE.finditer(line)]
    out = []
    for m in PATH_RE.finditer(line):
        if m.group("home") and any(a <= m.start() and m.end() <= b for a, b in urls):
            continue
        out.append(m.group(0))
    return out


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


def lint_text(text: str, surface: str, tracker: tuple[re.Pattern, str] | None = None) -> list[dict]:
    """Every hit in one text: {rule, cls, line, match}. A secret's `match` is its kind, and every other match has
    its secret shapes replaced by their kind, so no hit carries a token."""
    strict = surface in STRICT_SURFACES
    hits: list[dict] = []
    fenced = False

    def add(rule: str, cls: str, n: int, match: str) -> None:
        hits.append({"rule": rule, "cls": cls, "line": n, "match": redact(match)})

    for n, line in enumerate(text.splitlines() or [""], 1):
        for rx, what in SECRET_RES:
            if rx.search(line):
                add("secret", "block", n, what)
        for m in ATTRIBUTION_RE.finditer(line):
            add("attribution", "block", n, m.group(0))
        for m in path_hits(line):
            add("local-path", "block" if strict else "warn", n, m)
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
    args = ap.parse_args(argv)
    try:
        try:
            raw = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise NotChecked(f"cannot read {args.file}: {e}") from None
        items = _items(raw, args.items)
        tracker = tracker_rule()
        hits: list[dict] = []
        for label, text in items:
            for h in lint_text(text, args.surface, tracker):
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
    return 1 if hits else 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as e:  # noqa: BLE001  an unexpected crash is "not checked", never a pass or a warn
        print(f"outbound_lint.py: not checked — {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(3)
