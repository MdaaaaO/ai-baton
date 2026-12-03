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

Posts from a tool call (the PreToolUse hook, `ctx_adapter.py hook pre-tool-use`, and `session_retro.py`):
  `extract(tool_name, tool_input, cwd)` returns the post a call makes — `gh pr|issue create|comment|edit|review`,
  `gh pr merge` (its subject and body), `gh api` `body`/`title` fields, `git commit -m|-F`, a GitHub MCP write, a
  chat send or draft (a Slack MCP tool told by its name) — or None. A body file is read from a heredoc in the same
  command first, then from disk; a body it cannot read is None in the post's texts: "not checked", never clean.
  `check_post(post)` is the hook's verdict: `secret` and `attribution` deny (a commit message is checked for those
  two only); a chat send that is not a draft is denied unless the env store's `outbound.chat_send` is `allow`;
  every other hit, a missing session footer on a new PR and a text it could not read are warnings.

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


# ── posts from a tool call ──────────────────────────────────────────────────────────────────────────────────
# The command helpers the retro used first (`_tokens`, `_segments`, `_opts`, `_gh`, `_unheredoc`): one parser for
# the hook that lints a post before it leaves and the retro that finds it afterwards.
SEP = {"&&", "||", ";", "|", "&", "(", ")", ";;", "\n"}
_PUNCT = "();<>|&\n"
# a heredoc at the top level of a command: `<<[-]['"]TAG['"]` … a line holding only TAG. Group 1 is the quote,
# 2 the tag, 3 the rest of the opening line, 4 the body (with its last newline).
HEREDOC_RE = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?)^[ \t]*\2[ \t]*$", re.S | re.M)
_WRITE_BEFORE_RE = re.compile(r"(?:^|[\s;&|(])(?:cat\s*>>?\s*(\S+)|tee\s+(?:-a\s+)?([^\s<>|;&-]\S*))\s*$")
_WRITE_AFTER_RE = re.compile(r"^\s*>>?\s*(\S+)")
FOOTER_RE = re.compile(r"session `[^`\n]+`")  # the self-identifier `kit_profile.py footer` prints
BODY_MAX = 1 << 20  # a body file past 1 MiB is not read: not checked
DENY_RULES = ("secret", "attribution")
CHAT_SEND_VALUES = ("deny", "allow")


def _tokens(cmd: str) -> list[str]:
    """Shell words; a newline outside quotes is a separator token (`\\n`), as the shell reads it."""
    try:
        lx = shlex.shlex(cmd, posix=True, punctuation_chars=_PUNCT)
        lx.whitespace = " \t\r"
        lx.whitespace_split = True
        return list(lx)
    except ValueError:  # unbalanced quotes: no argument-level check for this command
        return []


def _is_sep(t: str) -> bool:
    return t in SEP or (bool(t) and set(t) <= set("();|&\n") and ("\n" in t or t in SEP))


def _segments(tokens: list[str]) -> list[list[str]]:
    out, cur = [], []
    for t in tokens:
        if _is_sep(t):
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        out.append(cur)
    return out


def _opts(args: list[str]) -> dict[str, list[str]]:
    """`--flag value`, `--flag=value` and `-f value` → {flag: [values]}; a flag followed by another flag is boolean."""
    o: dict[str, list[str]] = {}
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-") and len(a) > 1:
            if "=" in a and a.startswith("--"):
                k, v = a.split("=", 1)
                o.setdefault(k, []).append(v)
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


def _gh(seg: list[str]) -> tuple[str, str, list[str]] | None:
    """(`pr`|`issue`|`api`, verb, rest) when the segment runs `gh`."""
    for i, t in enumerate(seg):
        if os.path.basename(t) == "gh" and i + 1 < len(seg):
            if seg[i + 1] == "api":
                return "api", "", seg[i + 2:]
            if seg[i + 1] in ("pr", "issue") and i + 2 < len(seg):
                return seg[i + 1], seg[i + 2], seg[i + 3:]
            return None
    return None


def _git_commit(seg: list[str]) -> tuple[list[str], list[str]] | None:
    """(git's own options, commit's arguments) when the segment runs `git [-C dir] [-c k=v] commit …`."""
    toks = [t for t in seg if not re.match(r"^[A-Za-z_]\w*=", t)]  # drop `VAR=value` prefixes
    if not toks or os.path.basename(toks[0]) != "git":
        return None
    i = 1
    while i < len(toks) and toks[i].startswith("-"):
        i += 2 if toks[i] in ("-C", "-c", "--git-dir", "--work-tree") else 1
    if i < len(toks) and toks[i] == "commit":
        return toks[1:i], toks[i + 1:]
    return None


def split_heredocs(cmd: str) -> tuple[str, dict[str, str]]:
    """(the command with every top-level heredoc body cut out, {path: body} for each heredoc that writes a file —
    `cat > f <<EOF`, `cat <<EOF > f`, `tee f <<EOF`). A heredoc inside `$(…)` on its own line (the
    `-m "$(cat <<'EOF' …)"` idiom) stays: it is one quoted word, read by `_unheredoc`."""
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
        out.append(cmd[pos:m.start()] + f"<<{m.group(1)}{m.group(2)}{m.group(1)}{m.group(3)}")
        pos = m.end()
    out.append(cmd[pos:])
    return "".join(out), writes


def _resolve(path: str, cwd: str) -> str:
    return os.path.normpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(path)))


def read_body(path: str, writes: dict[str, str], cwd: str = "") -> str | None:
    """A body file's text: the heredoc in the same command that writes it first, then the file on disk; None when
    it cannot be read (stdin `-`, missing, unreadable, too large) — "not checked", never clean."""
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


def _mcp_post(name: str, inp: dict) -> dict | None:
    chat = _chat_kind(name)
    if chat:
        text = next((inp[k] for k in ("message", "text", "markdown_text", "content") if isinstance(inp.get(k), str)), "")
        return _post("chat", f"{name.rsplit('__', 1)[-1]}", [("message", text)], chat=chat)
    low = name.lower()
    if not (low.startswith("mcp__") and "github" in low):
        return None
    tool = name.rsplit("__", 1)[-1]
    if "file" in tool.lower() and isinstance(inp.get("message"), str):  # create_or_update_file, push_files
        return _post("commit", tool, [("commit message", inp["message"])])
    texts = [(k, inp[k]) for k in ("title", "body", "comment") if isinstance(inp.get(k), str)]
    if not texts:
        return None
    is_pr = bool(re.search(r"create_pull_request$", tool))
    return _post("pr" if is_pr else "comment", tool, texts, footer=is_pr and isinstance(inp.get("body"), str))


def extract(tool_name: str, tool_input: dict, cwd: str = "") -> dict | None:
    """The post one tool call makes, or None: {surface, what, texts: [(label, text | None)], chat, footer}.
    `surface` is `pr`, `comment`, `commit` or `chat`; a text of None could not be read (not checked); `chat` is
    `send` or `draft` on a chat tool; `footer` asks for the session self-identifier (a new PR's body). A command
    with several posts returns them merged: one verdict for the call."""
    if not isinstance(tool_input, dict):
        return None
    if tool_name != "Bash":
        return _mcp_post(str(tool_name or ""), tool_input)
    cmd = tool_input.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        return None
    flat, writes = split_heredocs(cmd)
    posts: list[dict] = []
    for seg in _segments(_tokens(flat)):
        if seg[0] == "cd" and len(seg) > 1:  # later segments of this command run there
            cwd = _resolve(seg[1], cwd)
            continue
        p = _bash_post(seg, writes, cwd)
        if p:
            posts.append(p)
    if not posts:
        return None
    if len(posts) == 1:
        return posts[0]
    rank = ("commit", "comment", "pr")
    return _post(max((p["surface"] for p in posts), key=rank.index), " + ".join(p["what"] for p in posts),
                 [(f"{p['what']} {lab}", t) for p in posts for lab, t in p["texts"]],
                 footer=any(p["footer"] for p in posts))


def _bash_post(seg: list[str], writes: dict[str, str], cwd: str) -> dict | None:
    gc = _git_commit(seg)
    if gc:
        pre, args = gc
        wd = _resolve(pre[pre.index("-C") + 1], cwd) if "-C" in pre[:-1] else cwd
        o = _opts(args)
        msgs = o.get("--message", []) + [v for k, vs in o.items() if re.fullmatch(r"-[a-zA-Z]*m", k) for v in vs]
        if msgs:
            return _post("commit", "git commit", [("commit message", "\n\n".join(_unheredoc(m) for m in msgs))])
        files = o.get("-F") or o.get("--file")
        if files:
            return _post("commit", "git commit", [("commit message", read_body(files[-1], writes, wd))])
        return None  # the editor, `--no-edit`, `-C <commit>`: the commit-msg hook sees that message
    g = _gh(seg)
    if g is None:
        return None
    kind, verb, rest = g
    o = _opts(rest)
    if kind == "api":
        texts: list[tuple[str, str | None]] = []
        for v in [v for k in ("-f", "-F", "--field", "--raw-field") for v in o.get(k, [])]:
            k, _, val = v.partition("=")
            if k in ("body", "title"):
                texts.append((f"api {k}", read_body(val[1:], writes, cwd) if val.startswith("@") else val))
        return _post("comment", "gh api", texts) if texts else None
    if verb == "merge" and kind == "pr":
        texts = [(f"merge {k}", _unheredoc(o[f][-1])) for k, f in (("subject", "--subject"), ("subject", "-t"),
                                                                     ("body", "--body"), ("body", "-b")) if o.get(f)]
        if o.get("--body-file") or o.get("-F"):
            texts.append(("merge body", read_body((o.get("--body-file") or o.get("-F"))[-1], writes, cwd)))
        return _post("commit", "gh pr merge", texts) if texts else None
    if verb not in ("create", "comment", "edit", "review"):
        return None
    texts = []
    title = o.get("--title") or o.get("-t")
    if title:
        texts.append(("title", title[-1]))
    body: str | None = ""
    inline = o.get("--body") or o.get("-b")
    files = o.get("--body-file") or o.get("-F")
    if inline:
        body = _unheredoc(inline[-1])
        texts.append(("body", body))
    elif files:
        body = read_body(files[-1], writes, cwd)
        texts.append(("body", body))
    if not texts:
        return None
    new_pr = kind == "pr" and verb == "create"
    return _post("pr" if kind == "pr" and verb in ("create", "edit") else "comment", f"gh {kind} {verb}", texts,
                 footer=new_pr and bool(inline or files))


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
            warn.append(f"not checked: the {label} of `{what}` could not be read (stdin, a missing or unreadable "
                        "file) — lint it yourself: outbound_lint.py <file> --surface "
                        f"{lint_surface}")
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
