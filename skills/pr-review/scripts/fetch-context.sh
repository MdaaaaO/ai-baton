#!/usr/bin/env bash
# fetch-context.sh <owner/repo> <pr> [--out DIR] [--no-bundle]  |  fetch-context.sh --delta-check <bundle dir>
# Snapshots everything a review needs into one directory and decides the review mode. Read-only.
# Fail-closed: a fetch that fails after a retry aborts (exit 1) — a swallowed error must never read as "no reviews".
# A review-thread list that stops at a failed page is not fatal: threads_complete=false in the manifest, one line in errors.txt.
# Exit 2: usage, no workspace, a config.json that is missing or unparsable, or no GitHub login
# (`kit_profile.py review-facts` — the login and bot list are facts, never config.json keys).
# Besides the snapshot it writes the BUNDLE the runner works from, so no model turn is spent on `gh api contents`
# or `git show`: head/<path> and base/<path> for every touched file, diffs/<path>.patch, checks+statuses,
# kb-traps.md (repo KB traps sections + sections matching touched paths), bundle.json (per-file stats, unresolved
# threads with their last comment). A fetch rebuilds head/, base/ and diffs/ from nothing: a file of an earlier head is never kept.
# Deletes only head/, base/, diffs/ of a dir this script owns: the default path, or one with this repo+PR's .bundle-owner ({repo,pr}, written on
# entry before any network call; never the completeness mark, that is bundle.json), manifest.json or pr.json (a failed pre-marker fetch).
# A non-empty --out dir with none of them, one naming another repo or PR, or a symlinked head/base/diffs, is refused.
# Base blobs come from the merge base of base and head (manifest.json merge_base), or from base.sha when the compare call fails.
# Coverage (manifest.json and bundle.json `coverage`, written before bundle.json so a complete bundle always has it): files_listed vs
# pr_meta.changed_files; files_complete is true only when the list holds at least changed_files AND is under the files API cap (FILES_CAP, 3000: the
# script pages to the end, a failed page is exit 1, and a list at the cap may be cut by GitHub, so it is never called complete; an unknown
# changed_files is not complete either). Until the bundle step has looked at the copies, `unreadable` and `no_content` are null (--no-bundle keeps null: unknown, never empty). `unreadable` = a listed file with no `patch` whose content the bundle cannot show: it changed content
# (additions+deletions > 0), or both copies are not in the bundle to prove it did not (binary, diff too large, size/cap/glob skip). NOT unreadable
# (listed in `no_content`, no skipped.tsv row): no patch, no changed lines and the head/ and base/ copies are identical (pure rename, mode-only
# change) or the file is empty (added or removed). A file with a patch is never unreadable, whatever skip row it has; one with no patch whose head/
# and base/ copies exist stays unreadable (the interactive runner may read the two copies; an unattended approval falls back).
# One row per file in skipped.tsv: a glob, cap, size or fetch-failed row wins; an unreadable file no other row names gets one `no-patch` row.
# Every no-patch file has a null `diff` in bundle.json. Recording only: nothing here
# changes what is deleted or when bundle.json is written.
# repo-rules/CLAUDE.md and repo-rules/AGENTS.md: the repo's root rule files at the BASELINE ref (the merge base, base.sha when the compare failed), never at
# the PR's head: the rules a PR is judged by must not be ones the PR wrote. Fetched for each of the two the PR does not touch (a file is touched when it is a
# changed file's .filename OR .previous_filename); a touched one is judged by base/<path>, which the file loop below already fetched: never fetched twice. A
# touched file whose base/ copy is not there (an added file has none by nature; a cap, size, glob skip or a failed fetch is the other way) is rules NOT read for
# anything but an add. A 404 is one `absent` skipped.tsv row (the repo has no such file at the baseline ref); a size or failed fetch is its own skip row and the
# file is NOT in repo-rules/. These rows are NOT in `coverage`, and NOT in the `skipped` count, the summary line or bundle.json bundle.skipped (they are no touched
# file); the runner reads them from skipped.tsv (agents/review-runner.md step 2: a rule file unread for any reason but `absent` caps `recommend` at COMMENT).
# manifest.json `modelling`: true when a listed file (or its previous name) is under dbt/models/, dbt/macros/, dbt/snapshots/ or dbt/seeds/, or is dbt/dbt_project.yml
# (a path test only: a repo with `models/` at its root is not covered; the runner still judges BI tables and reshaping SQL).
# Readers of the two additions: agents/review-runner.md (repo-rules/, skipped.tsv rows, modelling) and the tests (test_pr_review_repo_rules.py, test_pr_review_bundle_contract.py);
# trivial-check.py, auto-runner, row-state.py and pr-scan.sh read neither.
# voice.md: with config.json voice_file set (a path from the workspace root), the first 30 lines (at most 8192 bytes) of that file, for agents/review-runner.md step 6 (the
# only reader; auto-runner does not draft inline text) and removed by post.sh with the rest of the bundle. Unset: no file. A bad or unreadable path: one line in errors.txt, exit 0, no file.
# Threads: a thread's root is its first comment and its last comment is read on its own (`last:comments(last:1)`, the read
# reply-threads.sh makes, one rule: last_author is that comment's author, null for a deleted account, never the 50th comment's), so
# last_author and n_comments hold past the 50 comments the list reads; a thread over 50 gets `last_comment`.
# Delta (#785), follow_up mode only: delta.patch (compare <marker head>...<head>, one `--- a/ +++ b/` section per file) and prior.json
# (our earlier findings: thread id, resolved_by, outdated flag, anchored_lines_changed, the author's last reply, and `eligible` with
# every `reasons` line that keeps the cheap delta-runner path closed). Every fetch removes delta.patch, prior.json, delta.json,
# delta-gate.json and this PR's seal first; any other mode writes none. A compare or events read that fails is a reason, never an exit:
# the full runner is the default. The SEAL: with delta.patch the fetch writes $PR_REVIEW_HOME/delta-seal/<owner>_<repo>_<pr>.json
# (repo, pr, head, the bundle's real path and the sha256 of prior.json, delta.patch and manifest.json), outside the bundle the
# delta-runner writes in; the next fetch of that PR replaces or removes it (one small file per PR), and a missing, unreadable or
# differing seal is exit 3 at the gate. `fetch-context.sh --delta-check <dir>` is the script-side gate on the delta-runner's
# delta.json (its own block below: exit 0 close-out, 3 full runner, 2 usage). config.json: delta_max_lines (a whole number, 1 or
# more, default 200) caps the delta; delta_fix_margin (a whole number, 0 to 50, default 10) is how far from a finding's lines a fix
# may change code (the location rule below).
# Prints the manifest summary; the SKILL tells the model what to do with it.
set -uo pipefail
FILES_CAP=3000   # the files API lists at most this many files: a list this long may be cut, so never complete
# DELTA_PY: the one program behind the delta files (#785). `count IN RAW` prints how many earlier findings of ours the threads
# hold; `prior OUT IN RAW CMP_OK EV_OK DIR SEAL` writes delta.patch, prior.json and the seal and prints the summary line;
# `check CTX DMAX MARGIN ROOT` is the gate of --delta-check. An earlier finding = a thread whose first comment is ours, opened in our
# last kit review or still unresolved. THE LOCATION RULE (`place`/`judge`, one helper for the fetch and the gate) reads a hunk's
# CHANGED lines only (context lines never count) against the finding's original lines s..e. `edits` places them, no '-' paired
# with a '+': a '-' line at its old line; a '+' line at the old lines its run of changed lines removes, or, in a run that removes
# none, at the old line it follows; it is ON s..e when all of those lie in s..e. anchored_lines_changed = a changed line on
# s..e. fix_signal = that, and the hunks with a change within s..e widened by delta_fix_margin have no changed line beyond it,
# their `+` lines are at most the widened span, and s..e ITSELF gets a CODE change (`own`), judged by TOKENS in two views: C,
# the code part of a line (its text up to its first comment marker) and F, its full text (no comment cut); a token is each
# run of letters, digits and '_' and each other character, whitespace and format (Cf) characters dropped; per FILE and view,
# R and A are the multisets of tokens its patch removes and adds; a token counts when, in BOTH views, the removed lines on
# s..e hold it more often than A does, or, in both, the added lines on s..e hold it more often than R does. So a patch that
# only rearranges text (a re-wrap, re-indent, move, swap, join or split) has R equal to A in view F and nothing counts,
# wherever a comment marker or a string falls; a comment-only edit counts in no view C (a line moved in
# from ANOTHER file counts here; that file's hunk then needs its own finding, or it is uncited: exit 3). A file type whose
# prefix the kit does not know cannot tell: a reason. Also: the file was not deleted or renamed, and the comment sits on our
# reviewed head's RIGHT side. A delta hunk whose changed lines do not all sit within ONE finding's widened lines is a reason
# too (new code: the full runner). Limits: at delta_fix_margin 0 a replacement fails (its '+' line sits one line after the
# finding); a CRLF delta.patch never matches its sha; a code line inserted just BEFORE line s is not on the finding's lines;
# a real fix whose tokens also occur elsewhere in the file's patch does not count (all exit 3). The gate judges text, not
# meaning: a body line of a block comment with no marker reads as code, so its edit is a text change at the finding.
DELTA_PY=$(cat <<'PY'
import hashlib, json, os, re, sys, unicodedata
HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
MARKER = re.compile(r"<!--\s*pr-review:v1\b[^>]*-->")

def one_hunk(lines, i):
    """((a, b, c, d, adds, dels, body), next index) for the hunk whose header is lines[i]; (None, i) when the text does not add up"""
    m = HUNK.match(lines[i])
    if not m:
        return None, i
    a, b = int(m[1]), int(m[2]) if m[2] is not None else 1
    c, d = int(m[3]), int(m[4]) if m[4] is not None else 1
    ob, nb, adds, dels, i, j = b, d, 0, 0, i + 1, i + 1
    while (ob > 0 or nb > 0) and i < len(lines):
        t = lines[i][:1]
        if t in (" ", ""):
            ob -= 1; nb -= 1
        elif t == "-":
            ob -= 1; dels += 1
        elif t == "+":
            nb -= 1; adds += 1
        elif t != "\\":
            return None, i
        i += 1
    if ob != 0 or nb != 0:
        return None, i
    while i < len(lines) and lines[i].startswith("\\"):
        i += 1
    return (a, b, c, d, adds, dels, tuple(lines[j:i])), i

def split(text):
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines

def hunks_of(patch):
    lines, i, out = split(patch), 0, []
    while i < len(lines):
        h, i = one_hunk(lines, i)
        if h is None:
            return None
        out.append(h)
    return out or None

def parse_delta(text):
    """[{old, path, hunks}] of delta.patch as this script writes it; None when any part cannot be read"""
    lines, i, files = split(text), 0, []
    while i < len(lines):
        if not (lines[i].startswith("--- a/") and i + 1 < len(lines) and lines[i + 1].startswith("+++ b/")):
            return None
        old, new, hs = lines[i][6:], lines[i + 1][6:], []
        i += 2
        while i < len(lines) and lines[i].startswith("@@"):
            h, i = one_hunk(lines, i)
            if h is None:
                return None
            hs.append(h)
        if not hs or any(f["path"] == new for f in files):
            return None
        files.append({"old": old, "path": new, "hunks": hs})
    return files

def head_of(h):
    return "@@ -%d,%d +%d,%d @@" % h[:4]

def changes(h):
    """[(old line, sign, text)] of a hunk's CHANGED lines: a '-' line at its own old line, a '+' line at the old line it goes in
    before. Context lines never count."""
    o, out = (h[0] if h[1] else h[0] + 1), []
    for x in h[6]:
        t = x[:1]
        if t in (" ", ""):
            o += 1
        elif t == "-":
            out.append((o, "-", x[1:])); o += 1
        elif t == "+":
            out.append((o, "+", x[1:]))
    return out

NOTE = {}
for _exts, _pre in ((".py .sh .bash .zsh .rb .pl .r .yml .yaml .toml .tf .cfg .conf .mk .nix .ps1 .jl .cmake", ("#",)),
                    (".js .jsx .ts .tsx .mjs .cjs .go .java .c .h .cc .cpp .hpp .cs .rs .kt .kts .swift .scala .dart .groovy .proto .css .scss .less", ("//", "/*", "*")),
                    (".php", ("#", "//", "/*", "*")), (".sql", ("--", "/*", "*")), (".lua .hs", ("--",)), (".ini", ("#", ";")),
                    (".md .html .xml .svg", ("<!--",)), (".json .txt", ())):
    for _x in _exts.split():
        NOTE[_x] = _pre
NOTE.update({"Makefile": ("#",), "Dockerfile": ("#",)})

def prefixes(path):
    """the comment prefixes of a file by its name; None when the kit cannot tell (then no change there counts as code)"""
    base = os.path.basename(path or "")
    return NOTE.get(base, NOTE.get(os.path.splitext(base)[1].lower()))

TOKEN = re.compile(r"\w+|[^\w\s]")

def code_of(t, pre):
    """the CODE TOKENS of a line: [] for a blank line or one that starts with a comment prefix; else the text up to the first
    trailing comment marker of the table (every prefix but '*'), cut into tokens: a maximal run of letters, digits and '_' is
    one token, every other non-whitespace character is one; all whitespace and every format character (Unicode Cf, e.g. a
    zero-width space) are dropped first. A marker inside a string literal also cuts there, which moves with the line breaks:
    so `own` counts a token only when view F (full_of) agrees."""
    x = "".join(ch for ch in t if unicodedata.category(ch) != "Cf").strip()
    if not x or (pre and x.startswith(pre)):
        return []
    cut = min([i for i in (x.find(k) for k in (pre or ()) if k != "*") if i >= 0] + [len(x)])
    return TOKEN.findall(x[:cut])

def full_of(t):
    """the FULL-TEXT TOKENS of a line (view F): the same tokens as code_of over the whole line, NO comment cut. They do not
    depend on where the lines break or on the comment table, so a patch that only rearranges characters has equal view-F
    multisets per file in any language."""
    return TOKEN.findall("".join(ch for ch in t if unicodedata.category(ch) != "Cf"))

def edits(h, pre):
    """THE placement (#785), the one behind anchored_lines_changed and the code-change rule: [(at, sign, tokens)] for each
    changed line of a hunk, context never counted, no '-' paired with any '+'. A '-' line sits at (its old line,). A '+' line
    sits at the old lines its run of changed lines (no context line between) removes, the ones it may replace; in a run that
    removes none, at (the old line it follows,), 0 before line 1. A changed line is ON lines s..e when ALL of its `at` lie in
    s..e (a '+' line that may replace a line outside them is not). tokens = (code_of(text), full_of(text)): views C and F."""
    o, out, i, body = (h[0] if h[1] else h[0] + 1), [], 0, h[6]
    while i < len(body):
        if body[i][:1] not in ("-", "+"):
            o += body[i][:1] in (" ", "")
            i += 1
            continue
        start, add = o, []
        while i < len(body) and body[i][:1] in ("-", "+", "\\"):
            if body[i][:1] == "-":
                out.append(((o,), "-", (code_of(body[i][1:], pre), full_of(body[i][1:])))); o += 1
            elif body[i][:1] == "+":
                add.append((code_of(body[i][1:], pre), full_of(body[i][1:])))
            i += 1
        at = tuple(range(start, o)) or (start - 1,)
        out += [(at, "+", c) for c in add]
    return out

def own(fh, hs, s, e, pre):
    """(touched, code) for a finding's lines s..e: `touched` a changed line placed ON s..e (`edits`) in the hunks hs read for it;
    `code` a real code change there, judged by TOKENS in TWO views: C, the code part of each line (code_of), and F, its full
    text (full_of). Per view, R and A are the multisets of tokens on the lines the whole FILE's patch (fh, every hunk of the
    file) removes and adds. A token t counts when, in view C AND in view F, the removed lines on s..e hold it more often than A
    does (it is really gone from the finding), or, in both views, the added lines placed on s..e hold it more often than R does
    (it is really new there). View F alone: when the patch only rearranges characters (a re-wrap, re-indent, move, swap, join
    or split, wherever a comment marker falls) R equals A and nothing counts. View C alone: a comment-only edit never counts.
    One token in both: a rearrangement plus a comment edit does not count either, and when copies elsewhere in the file make
    it unclear, it does not count. A file whose comment prefixes are unknown (pre None) has no code change."""
    lo, hi = min(s, e), max(s, e)
    R, A, kr, ka = ({}, {}), ({}, {}), ({}, {}), ({}, {})
    for h in fh:
        for _, sg, views in edits(h, pre):
            for v, ts in enumerate(views):
                for t in ts:
                    (R if sg == "-" else A)[v][t] = (R if sg == "-" else A)[v].get(t, 0) + 1
    mine = [(sg, views) for h in hs for at, sg, views in edits(h, pre) if all(lo <= p <= hi for p in at)]
    for sg, views in mine:
        for v, ts in enumerate(views):
            for t in ts:
                (kr if sg == "-" else ka)[v][t] = (kr if sg == "-" else ka)[v].get(t, 0) + 1
    gone = any(n > A[0].get(t, 0) and kr[1].get(t, 0) > A[1].get(t, 0) for t, n in kr[0].items())
    new = any(n > R[0].get(t, 0) and ka[1].get(t, 0) > R[1].get(t, 0) for t, n in ka[0].items())
    return bool(mine), pre is not None and (gone or new)

def place(h, s, e, m):
    """the margin half of the location rule: (outside, adds) of a hunk's changed lines against the finding's lines s..e widened
    by m (delta_fix_margin): `outside` changed lines beyond them, `adds` the '+' lines within them"""
    lo, hi = min(s, e), max(s, e)
    out = adds = 0
    for pos, sg, t in changes(h):
        if not lo - m <= pos <= hi + m:
            out += 1
            continue
        adds += sg == "+"
    return out, adds

def judge(path, fh, hs, s, e, m):
    """the rule for one finding over the hunks cited for it (the gate) or near its lines (the fetch's fix_signal): [] when it
    holds, else every reason. Each hunk: no changed line beyond the finding's lines widened by m, the file not deleted; the '+'
    lines of all of them at most the widened span; a real CODE change on the finding's own lines (`own` over fh, every hunk of
    its file: not a comment, a blank line, a whitespace-only rewrite, a moved line or a change elsewhere in the hunk). A file
    whose comment prefix is unknown: a reason."""
    why, adds, pre = [], 0, prefixes(path)
    lo, hi = min(s, e), max(s, e)
    if pre is None:
        why.append("the kit cannot tell comments from code in %s" % path)
    for h in hs:
        out, a = place(h, s, e, m)
        if h[2] == 0 and h[3] == 0:
            why.append("hunk %s deletes the file (superseded: the full runner)" % head_of(h))
        elif out:
            why.append("hunk %s changes %d line(s) beyond lines %d-%d widened by %d" % (head_of(h), out, lo, hi, m))
        adds += a
    fix = own(fh, hs, s, e, pre)[1]
    if adds > (hi - lo + 1) + 2 * m:
        why.append("%d added lines at lines %d-%d: more than a fix there (new code)" % (adds, lo, hi))
    if hs and not why and not fix:
        why.append("no code change on its own lines (only comments, blank lines, whitespace or nearby lines)")
    return why

def threads(raw):
    with open(raw, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]

def nodes(t, k):
    v = t.get(k) or {}
    return [n for n in (v.get("nodes") or []) if isinstance(n, dict)]

def login(n):
    return ((n or {}).get("author") or {}).get("login")

def earlier(inp, ts):
    """the threads that hold our earlier findings, with their root comment"""
    out = []
    for t in ts:
        first = nodes(t, "comments")
        root = (nodes(t, "root") or first[:1] or [None])[0]
        if root is None or login(root) != inp["me"]:
            continue
        rid = ((root.get("pullRequestReview") or {}).get("databaseId"))
        if rid == inp["mine"].get("id") or not t.get("isResolved"):
            out.append((t, root))
    return out

def body_text(inp):
    b = MARKER.sub("", inp["mine"].get("body") or "")
    foot = (inp.get("footer") or "").strip()
    if foot:
        b = b.replace(foot, "")
    rest = [x.strip() for x in b.splitlines() if x.strip()]
    return rest if not (len(rest) == 1 and rest[0].startswith("Checked:")) else []

def write(path, text):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)

def prior(out, inp, raw, cmp_ok, ev_ok, d, seal):
    reasons, dmax, me, author, mg = [], inp["dmax"], inp["me"], inp["pr_author"], inp["margin"]
    delta = {"from": inp["marker_head"], "to": inp["head"], "status": None, "files": 0, "lines": 0, "hunks": 0, "max_lines": dmax, "sha256": None}
    dfiles = []
    cmp = None
    if cmp_ok == "1":
        try:
            with open(os.path.join(d, "compare.json"), encoding="utf-8") as f:
                cmp = json.load(f)
        except Exception:
            cmp = None
    if not isinstance(cmp, dict):
        reasons.append("the compare of our reviewed head with the head could not be read")
    else:
        delta["status"] = cmp.get("status")
        if cmp.get("status") != "ahead" or cmp.get("behind_by") != 0:
            reasons.append("the head is not a fast-forward of our reviewed head (compare status %s)" % cmp.get("status"))
        commits = cmp.get("commits") if isinstance(cmp.get("commits"), list) else []
        if cmp.get("total_commits") != len(commits):
            reasons.append("the compare lists only part of the delta's commits")
        if any(len((c or {}).get("parents") or []) > 1 for c in commits):
            reasons.append("a merge commit in the delta: it can carry code no finding asked for")
        files = cmp.get("files")
        if not isinstance(files, list) or not files:
            reasons.append("the compare lists no changed file")
            files = []
        if len(files) >= 300:
            reasons.append("the compare lists 300 files or more: the list may be cut")
        for f in files:
            p = f.get("filename") if isinstance(f, dict) else None
            if not isinstance(p, str) or not p or "\n" in p or "\n" in (f.get("previous_filename") or ""):
                reasons.append("a delta file name cannot be read"); continue
            delta["lines"] += int(f.get("additions") or 0) + int(f.get("deletions") or 0)
            hs = hunks_of(f["patch"]) if isinstance(f.get("patch"), str) and f.get("patch") else None
            if hs is None:
                reasons.append("no readable patch for %s in the delta" % p); continue
            dfiles.append({"old": f.get("previous_filename") or p, "path": p, "patch": f["patch"], "hunks": hs, "removed": f.get("status") == "removed"})
        delta["files"], delta["hunks"] = len(files), sum(len(x["hunks"]) for x in dfiles)
        if delta["lines"] > dmax:
            reasons.append("the delta has %d changed lines, over delta_max_lines=%d" % (delta["lines"], dmax))
    if dfiles:
        text = "".join("--- a/%s\n+++ b/%s\n%s\n" % (x["old"], x["path"], x["patch"].rstrip("\n")) for x in dfiles)
        write(os.path.join(out, "delta.patch"), text)
        delta["sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if ev_ok != "1":
        reasons.append("the PR's events could not be read: a base retarget cannot be ruled out")
    else:
        try:
            with open(os.path.join(d, "events.json"), encoding="utf-8") as f:
                ev = json.load(f)
            since = inp["mine"].get("submitted_at") or ""
            if any(isinstance(e, dict) and e.get("event") == "base_ref_changed" and (e.get("created_at") or "") >= since for e in ev):
                reasons.append("the PR's base was changed after our review")
        except Exception:
            reasons.append("the PR's events could not be read: a base retarget cannot be ruled out")
    if inp.get("threads_complete") is not True:
        reasons.append("the review thread list is incomplete")
    cov = inp.get("coverage") or {}
    if cov.get("files_complete") is not True or cov.get("unreadable") != []:
        reasons.append("the coverage record is not complete (files_complete, unreadable)")
    if body_text(inp):
        reasons.append("our last review's body holds text no thread carries")
    found, spots = [], {}
    for n, (t, root) in enumerate(earlier(inp, threads(raw)), 1):
        first = nodes(t, "comments")
        last = (nodes(t, "last") or first[-1:] or [None])[0]
        total = (t.get("last") or {}).get("totalCount")
        total = total if isinstance(total, int) else len(first)
        read = first + ([last] if last is not None and total > len(first) else [])
        reply = next((c for c in reversed(read) if login(c) == author), None)
        path, side = t.get("path"), t.get("diffSide")
        oline, ostart = t.get("originalLine"), t.get("originalStartLine") or t.get("originalLine")
        commit = (root.get("originalCommit") or {}).get("oid")
        why, changed, cited = [], None, []
        ostart = ostart if isinstance(ostart, int) else oline
        if not isinstance(path, str) or not path:
            why.append("its file cannot be read")
        elif commit != inp["marker_head"]:
            why.append("it was opened on an older head than our last review's")
        elif side != "RIGHT" or not isinstance(oline, int):
            why.append("its lines are not on the new side of our reviewed head")
        elif cmp is not None:
            df = next((x for x in dfiles if x["path"] == path or x["old"] == path), None)
            if df is not None and (df["path"] != path or df["old"] != path):
                why.append("its file was renamed in the delta")
            elif df is not None and df["removed"]:
                why.append("its file was deleted in the delta (superseded: the full runner)")
            else:
                pre, hs = prefixes(path), (df["hunks"] if df else [])
                near = [h for h in hs if place(h, ostart, oline, mg)[0] < len(changes(h))]
                changed = own(hs, near, ostart, oline, pre)[0]
                cited = [head_of(h) for h in near]
                if not changed:
                    why.append("no change at its lines in the delta")
                else:
                    why += judge(path, hs, near, ostart, oline, mg)
                    spots[path] = spots.get(path, []) + [(ostart, oline, pre)]
        if total > len(read):
            why.append("its thread has %d comments, only the first 50 and the last were read" % total)
        if login(last) not in (me, author):
            why.append("a third party spoke last in its thread")
        fx = changed is True and not why
        found.append({"n": n, "thread_id": t.get("id"), "path": path, "line": t.get("line"), "original_line": oline,
                      "original_start_line": ostart, "side": side, "original_commit": commit,
                      "review_id": (root.get("pullRequestReview") or {}).get("databaseId"), "is_resolved": bool(t.get("isResolved")),
                      "resolved_by": (t.get("resolvedBy") or {}).get("login"), "is_outdated": bool(t.get("isOutdated")),
                      "root_author": login(root), "root_id": root.get("databaseId"), "body": (root.get("body") or "")[:600],
                      "last_author": login(last), "n_comments": total,
                      "last_reply": None if reply is None else {"author": login(reply), "body": (reply.get("body") or "")[:600],
                                                                  "created_at": reply.get("createdAt"), "url": reply.get("url")},
                      "anchored_lines_changed": changed, "hunks": cited, "fix_signal": fx, "why": why})
        for w in why:
            reasons.append("finding %d (%s:%s): %s" % (n, path, oline, w))
    if not found:
        reasons.append("no earlier finding of ours to close")
    # the gate's whole-delta rule, early: a hunk whose changed lines do not all sit at ONE finding's lines is code no finding
    # asked for (the gate would refuse it; the delta-runner is not spawned for it)
    for x in dfiles:
        for h in x["hunks"]:
            if not any(place(h, s, e, mg)[0] == 0 for s, e, pre in spots.get(x["path"], [])):
                reasons.append("delta hunk %s %s changes lines at no single earlier finding: new code needs the full runner" % (x["path"], head_of(h)))
    doc = {"repo": inp["repo"], "pr": inp["pr"], "head": inp["head"], "marker_head": inp["marker_head"],
           "review_id": inp["mine"].get("id"), "pr_author": author, "delta": delta, "fix_margin": mg,
           "threads_complete": inp.get("threads_complete"), "findings": found, "eligible": not reasons, "reasons": reasons}
    write(os.path.join(out, "prior.json"), json.dumps(doc, indent=1) + "\n")
    if delta["sha256"]:
        write(seal, json.dumps(sealed(out, inp["repo"], inp["pr"], inp["head"]), indent=1) + "\n")
    if reasons:
        more = " (+%d more, prior.json reasons)" % (len(reasons) - 1) if len(reasons) > 1 else ""
        print("delta: full runner - %s%s" % (reasons[0], more))
    else:
        print("delta: eligible for the delta-runner - %d earlier findings, %d changed lines in %d hunks" % (len(found), delta["lines"], delta["hunks"]))

SEALED = ("prior.json", "delta.patch", "manifest.json")

def sealed(ctx, repo, pr, head):
    """the seal: what the fetch wrote, kept OUTSIDE the bundle (the delta-runner can write in the bundle, not there)"""
    sums = {}
    for n in SEALED:
        with open(os.path.join(ctx, n), "rb") as f:
            sums[n] = hashlib.sha256(f.read()).hexdigest()
    return {"repo": repo, "pr": pr, "head": head, "ctx": os.path.realpath(ctx), "sha256": sums}

def seal_path(root, repo, pr):
    return os.path.join(root, "delta-seal", "%s_%s.json" % (str(repo).replace("/", "_"), pr))

def load(ctx, name):
    p = os.path.join(ctx, name)
    if os.path.islink(p) or not os.path.isfile(p):
        raise ValueError("no %s in the bundle (or a symlink)" % name)
    with open(p, encoding="utf-8") as f:
        return f.read() if name.endswith(".patch") else json.load(f)

def check(ctx, dmax, mg, root):
    r, done = [], []
    try:
        man, pri, ver, text = (load(ctx, n) for n in ("manifest.json", "prior.json", "delta.json", "delta.patch"))
        load(ctx, "bundle.json")
    except Exception as e:
        return gate(ctx, ["a gate input cannot be read: %s" % e], None)
    head = man.get("head") if isinstance(man, dict) else None
    if not isinstance(pri, dict) or not isinstance(ver, dict):
        return gate(ctx, ["prior.json or delta.json is not a JSON object"], None)
    # the seal the fetch wrote outside the bundle: prior.json, delta.patch and manifest.json are the fetch's, byte for byte
    try:
        with open(seal_path(root, man.get("repo"), man.get("pr")), encoding="utf-8") as fh:
            seal = json.load(fh)
        now = sealed(ctx, man.get("repo"), man.get("pr"), head)
    except Exception as e:
        return gate(ctx, ["the fetch's seal of the delta inputs cannot be read: %s" % e], None)
    if not isinstance(seal, dict) or seal != now:
        r.append("prior.json, delta.patch or manifest.json is not what the fetch sealed")
    if man.get("mode") != "follow_up":
        r.append("the bundle's mode is %s, not follow_up" % man.get("mode"))
    if not head or pri.get("head") != head or ver.get("head") != head:
        r.append("prior.json or delta.json names another head than manifest.json")
    if pri.get("eligible") is not True or pri.get("reasons"):
        r.append("prior.json closed the delta path")
    cov = man.get("coverage") or {}
    if cov.get("files_complete") is not True or cov.get("unreadable") != []:
        r.append("the coverage record is not complete")
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != (pri.get("delta") or {}).get("sha256"):
        r.append("delta.patch is not the one the fetch wrote")
    files = parse_delta(text)
    if files is None:
        return gate(ctx, r + ["delta.patch cannot be read hunk by hunk"], None)
    lines = sum(h[4] + h[5] for f in files for h in f["hunks"])
    if lines > dmax:
        r.append("the delta has %d changed lines, over delta_max_lines=%d" % (lines, dmax))
    pf = pri.get("findings") if isinstance(pri.get("findings"), list) else []
    if not pf or not all(isinstance(f, dict) for f in pf):
        return gate(ctx, r + ["prior.json holds no earlier finding (or one that is not an object)"], None)
    if ver.get("new_findings") != []:
        r.append("the delta-runner reports new findings (or no new_findings list)")
    vf = ver.get("findings") if isinstance(ver.get("findings"), list) else None
    if vf is None or not all(isinstance(x, dict) for x in vf):
        return gate(ctx, r + ["delta.json has no findings list"], None)
    ids = [x.get("thread_id") for x in vf]
    if len(set(map(str, ids))) != len(ids) or set(map(str, ids)) != {str(f.get("thread_id")) for f in pf}:
        r.append("delta.json does not name each earlier finding exactly once")
    used = set()
    byid = {str(x.get("thread_id")): x for x in vf}
    for f in pf:
        v, tag = byid.get(str(f.get("thread_id"))), "finding %s (%s)" % (f.get("n"), f.get("path"))
        e = f.get("original_line")
        s = f.get("original_start_line") if f.get("original_start_line") is not None else e
        if f.get("fix_signal") is not True:
            r.append("%s: the fetch found no fix signal" % tag); continue
        if not (isinstance(e, int) and isinstance(s, int)) or isinstance(e, bool) or isinstance(s, bool):
            r.append("%s: its lines cannot be read" % tag); continue
        if v is None:
            continue
        if v.get("verdict") != "addressed":
            r.append("%s: verdict %s" % (tag, v.get("verdict"))); continue
        hs = v.get("hunks")
        if not isinstance(hs, list) or not hs:
            r.append("%s: no hunk cited" % tag); continue
        got = []
        for c in hs:
            p, hd = (c.get("path"), c.get("hunk")) if isinstance(c, dict) else (None, None)
            m = HUNK.match(hd) if isinstance(hd, str) else None
            df = next((x for x in files if x["path"] == p), None)
            h = None
            if m and df is not None:
                want = (int(m[1]), int(m[2]) if m[2] is not None else 1, int(m[3]), int(m[4]) if m[4] is not None else 1)
                h = next((x for x in df["hunks"] if x[:4] == want), None)
            if h is None or p != f.get("path") or df["old"] != p:
                r.append("%s: cited hunk %s %s is not a hunk of its file in delta.patch" % (tag, p, hd)); got = None; break
            if h not in got:
                got.append(h)
        if got is None:
            continue
        why = judge(f.get("path"), df["hunks"], got, s, e, mg)
        if why:
            r += ["%s: %s" % (tag, w) for w in why]; continue
        used.update((f.get("path"), h[:4]) for h in got)
        done.append({"thread_id": f.get("thread_id"), "path": f.get("path"), "hunks": [head_of(h) for h in got]})
    left = ["%s %s" % (x["path"], head_of(h)) for x in files for h in x["hunks"] if (x["path"], h[:4]) not in used]
    if left:
        r.append("%d delta hunk(s) no addressed finding cites (%s): code no finding asked for needs the full runner" % (len(left), left[0]))
    return gate(ctx, r, (man, pri, done))

def gate(ctx, reasons, ok):
    g = os.path.join(ctx, "delta-gate.json")
    if not reasons:
        man, pri, done = ok
        me, author = man.get("me"), pri.get("pr_author")
        humans = {h.get("login") for h in (man.get("humans") or []) if isinstance(h, dict)}
        rows = []
        for f in pri["findings"]:
            if f.get("is_resolved") or f.get("last_author") == me:
                continue
            la = f.get("last_author")
            rows.append({"thread_id": f["thread_id"], "location": "%s:%s" % (f.get("path"), f.get("line") or f.get("original_line")),
                         "role": "author" if la == author else ("reviewer" if la in humans else "bot"),
                         "last_said": "\n".join(((f.get("last_reply") or {}).get("body") or "").splitlines()[:3]),
                         "proposed_reply": "Addressed in the latest push, thanks.", "can_resolve": True})
        sheet = {"repo": man.get("repo"), "pr": man.get("pr"), "head": man.get("head"), "recommend": "COMMENT", "needs": [],
                 "unverified_traps": [], "demoted": [], "settled_unreadable": [],
                 "note": ["delta re-review: %d earlier findings; fetch-context.sh --delta-check checked where each cited hunk sits (every changed line of the delta at the lines of a finding that cites it); whether it fixes the finding is the delta-runner's verdict; traps and lenses not run" % len(done)],
                 "wbd": "not assessed (delta re-review)", "lenses": [], "delta": True}
        try:
            for n in ("request.draft.json", "delta-gate.json"):
                if os.path.lexists(os.path.join(ctx, n)):
                    os.remove(os.path.join(ctx, n))
            write(os.path.join(ctx, "triage.json"), "[]\n")
            write(os.path.join(ctx, "replies.draft.json"), json.dumps({"threads": rows}, indent=1) + "\n")
            write(os.path.join(ctx, "sheet.json"), json.dumps(sheet, indent=1) + "\n")
            write(g, json.dumps({"head": man.get("head"), "ok": True, "addressed": done, "reasons": []}, indent=1) + "\n")
        except Exception as e:
            for n in ("sheet.json", "triage.json", "replies.draft.json"):
                try:
                    os.remove(os.path.join(ctx, n))
                except OSError:
                    pass
            reasons = ["the close-out sheet could not be written: %s" % e]
        else:
            print("delta: close-out - all %d earlier findings addressed per the delta-runner, every changed line at a citing finding's lines; triage.json, sheet.json and replies.draft.json written for the walk" % len(done))
            return 0
    try:
        write(g, json.dumps({"ok": False, "reasons": reasons}, indent=1) + "\n")
    except Exception:
        pass
    more = " (+%d more, delta-gate.json)" % (len(reasons) - 1) if len(reasons) > 1 else ""
    print("delta: full runner - %s%s" % (reasons[0], more))
    return 3

if __name__ == "__main__":
    a = sys.argv[1:]
    if a[0] == "count":
        with open(a[1], encoding="utf-8") as f:
            print(len(earlier(json.load(f), threads(a[2]))))
    elif a[0] == "prior":
        with open(a[2], encoding="utf-8") as f:
            prior(a[1], json.load(f), a[3], a[4], a[5], a[6], a[7])
    elif a[0] == "check":
        sys.exit(check(a[1], int(a[2]), int(a[3]), a[4]))
PY
)
KIT="$(cd "$(dirname "$0")/../../.." && pwd)"
# the workspace's .context/ (#74) the way every kit script finds it (kit_profile.py context), never from this
# script's location: on a plugin install that is Claude Code's plugin cache, wiped on update. PR_REVIEW_HOME overrides.
CTX=$(python3 "$KIT/context-db/bin/kit_profile.py" context)
[ -n "${PR_REVIEW_HOME:-}" ] || [ -d "$CTX" ] || { echo "fetch-context.sh: no workspace .context/ found ($CTX) — run from the workspace, or set PR_REVIEW_HOME" >&2; exit 2; }
export PR_REVIEW_HOME=${PR_REVIEW_HOME:-$CTX/state/pr-review}; ROOT=$PR_REVIEW_HOME
eval "$(python3 "$KIT/context-db/bin/kit_profile.py" gh-env)"  # github.sandbox_token_prefix, if any
[ -r "$ROOT/config.json" ] || { echo "fetch-context.sh: no readable config.json at $ROOT" >&2; exit 2; }
jq -e 'type == "object"' "$ROOT/config.json" >/dev/null 2>&1 || { echo "fetch-context.sh: config.json at $ROOT cannot be parsed" >&2; exit 2; }
# bundle_max_files, bundle_max_kb and delta_max_lines are checked like bundle_blob_max_kb: a bad value is exit 2 before anything is deleted, never a skipped block
numkey(){ jq -r --arg k "$1" --argjson d "$2" 'if has($k) then .[$k] else $d end | if . == null then $d else . end | if type=="number" and . >= 1 and . == floor then (floor | tostring) else "bad" end' "$ROOT/config.json"; }
DMAX=$(numkey delta_max_lines 200)
case $DMAX in bad|''|*[!0-9]*) echo "fetch-context.sh: delta_max_lines in $ROOT/config.json must be a whole number, 1 or more (a JSON number, not a string)" >&2; exit 2;; esac
# delta_fix_margin: how many lines around a finding's own lines a fix may change (the location rule in DELTA_PY `place`); 0 to 50 (at 0 a replacement fix exits 3)
DMARGIN=$(jq -r 'if has("delta_fix_margin") then .delta_fix_margin else 10 end | if . == null then 10 else . end | if type=="number" and . >= 0 and . <= 50 and . == floor then (floor | tostring) else "bad" end' "$ROOT/config.json")
case $DMARGIN in bad|''|*[!0-9]*) echo "fetch-context.sh: delta_fix_margin in $ROOT/config.json must be a whole number from 0 to 50 (a JSON number, not a string)" >&2; exit 2;; esac
# --delta-check <dir>: the script-side gate on the delta-runner's verdict (agents/delta-runner.md); no network call, it reads only the
# bundle dir and this PR's seal. It re-reads manifest.json, bundle.json, prior.json, delta.patch and delta.json, and passes only when ALL
# hold: the seal matches (prior.json, delta.patch and manifest.json are the fetch's, byte for byte), mode follow_up, one head in all three
# JSON files, prior.json eligible with no reason, a complete coverage record, delta.patch readable hunk by hunk and its changed lines at
# most delta_max_lines, no new finding, every earlier finding named once with verdict `addressed`, a fix signal from the fetch, and cited
# hunks that are real hunks of the finding's own file which pass the location rule above for THAT finding (every changed line within
# its lines widened by delta_fix_margin, the `+` lines at most that span, a code change ON its own lines, the file not deleted), and every
# delta hunk cited by an addressed finding. So on exit 0 every changed line of the delta sits at the lines of a finding that cites it;
# whether it fixes the finding is the delta-runner's verdict. Pass: exit 0, it removes request.draft.json and writes triage.json ([]),
# sheet.json (recommend COMMENT), replies.draft.json and delta-gate.json for the attended walk (reference/runner.md § Delta re-review).
# Anything else, a crash included: exit 3, delta-gate.json with every reason, one line: spawn the full review-runner. Exit 2: usage
# (no dir, a symlink) or a bad config value; nothing written.
if [ "${1:-}" = --delta-check ]; then
  dc=${2:-}; [ $# -eq 2 ] && [ -n "$dc" ] && [ -d "$dc" ] && [ ! -L "$dc" ] || { echo "usage: fetch-context.sh --delta-check <bundle dir> (a directory, not a symlink)" >&2; exit 2; }
  python3 -I -c "$DELTA_PY" check "$dc" "$DMAX" "$DMARGIN" "$ROOT"; rc=$?
  [ "$rc" = 0 ] && exit 0
  [ "$rc" = 3 ] || echo "delta: full runner - the gate stopped with exit $rc"
  exit 3
fi
# the login and the bot list are facts (#48), read through the one reader — config.json holds tuning only
FACTS=$(python3 "$KIT/context-db/bin/kit_profile.py" review-facts --need login) \
  || { echo "fetch-context.sh: no GitHub login (the kit_profile line above names where to set it)" >&2; exit 2; }
ME=$(jq -r .login <<<"$FACTS"); BOTS=$(jq -c .bots <<<"$FACTS")
BMAXF=$(numkey bundle_max_files 60); BMAXKB=$(numkey bundle_max_kb 200)
for k in bundle_max_files:$BMAXF bundle_max_kb:$BMAXKB; do case ${k#*:} in bad|''|*[!0-9]*) echo "fetch-context.sh: ${k%%:*} in $ROOT/config.json must be a whole number, 1 or more (a JSON number, not a string)" >&2; exit 2;; esac; done
# bundle_blob_max_kb: a cap on the BYTES of one stored blob (the `.changes x 80` proxy below, bundle_max_kb, sees only changed lines, so a
# one-line change to a multi-MB lockfile passed it). bundle_skip_globs: paths never stored (lockfiles, minified, snapshots,
# generated); the diff stays in diffs/ and diff.patch. A config.json that sets the key replaces the default list.
# A malformed value is exit 2 like an unparsable config.json — never a silent fallback that turns the guard off.
# A glob is matched against the whole path and against the basename (so `go.sum` also skips `svc/go.sum`).
BLOBKB=$(jq -r 'if has("bundle_blob_max_kb") then .bundle_blob_max_kb else 256 end | if . == null then 256 else . end | if type=="number" and . >= 1 and . == floor then (floor | tostring) else "bad" end' "$ROOT/config.json")
case $BLOBKB in bad|''|*[!0-9]*) echo "fetch-context.sh: bundle_blob_max_kb in $ROOT/config.json must be a whole number of KB, 1 or more (a JSON number, not a string)" >&2; exit 2;; esac
SKIPGLOBS=$(jq -r '(.bundle_skip_globs // ["package-lock.json","pnpm-lock.yaml","yarn.lock","*.lock","go.sum","*.min.*","*.snap","*/__snapshots__/*","*.generated.*","*_pb2.py","*.pb.go"]) | if type=="array" and all(.[]; type=="string") then .[] else error("bundle_skip_globs must be a list of strings") end' "$ROOT/config.json" 2>&1) \
  || { echo "fetch-context.sh: bundle_skip_globs in $ROOT/config.json must be a list of strings ($(printf '%s' "$SKIPGLOBS" | head -1))" >&2; exit 2; }
repo=${1:?usage: fetch-context.sh <owner/repo> <pr> [--out DIR] [--no-bundle]}; pr=${2:?pr number}; shift 2; out=""; bundle=1; own_default=0
while [ $# -gt 0 ]; do case $1 in --out) out=$2; shift 2;; --no-bundle) bundle=0; shift;; *) echo "unknown arg $1" >&2; exit 2;; esac; done
if [ -z "$out" ]; then base=$(python3 "$(dirname "$0")/../../../context-db/bin/kit_profile.py" scratch pr-review) && [ -n "$base" ] || { echo "error: cannot resolve the snapshot dir (kit_profile.py scratch failed)" >&2; exit 2; }; out="$base/${repo//\//_}/$pr"; own_default=1
  # the default path is its own only if it REALLY sits at <scratch root>/pr-review/<slug>/<pr>: no symlink between the root and it, nothing escapes
  # (the root itself may be reached through a symlink: resolved paths are compared, never raw strings)
  if [ "${base##*/}" != pr-review ]; then own_default=0
  else
    for c in "$base" "$base/${repo//\//_}" "$out"; do [ ! -L "$c" ] || own_default=0; done
    if [ "$own_default" = 1 ] && [ -e "$out" ]; then
      rroot=$(cd "${base%/*}" 2>/dev/null && pwd -P) && rout=$(cd "$out" 2>/dev/null && pwd -P) && [ "$rout" = "$rroot/pr-review/${repo//\//_}/$pr" ] || own_default=0
    fi
  fi
fi
# the bundle dirs are deleted below: never with an empty, root or relative-climbing out dir
case $out in ""|/|.|..|*/..|*/../*|*/.) echo "fetch-context.sh: --out '$out' is not a usable snapshot directory" >&2; exit 2;; esac
# a non-empty dir that is not this repo+PR's own bundle is refused before any write or network call; so is a symlinked head/base/diffs.
# Owned = the computed default path (no --out), or a .bundle-owner / manifest.json naming this repo+PR, or what a failed fetch of the
# pre-marker script left (a pr.json naming this repo+PR, or only errors.txt and an empty pr.json); one naming another repo or PR is refused.
if [ -e "$out" ] || [ -L "$out" ]; then
  [ ! -L "$out" ] || { echo "fetch-context.sh: $out is a symlink: refusing to use it" >&2; exit 2; }
  for d in head base diffs repo-rules; do [ ! -L "$out/$d" ] || { echo "fetch-context.sh: $out/$d is a symlink: refusing to delete through it" >&2; exit 2; }; done
  owns(){ jq -e --arg r "$repo" --arg n "$pr" '.repo == $r and ((.pr|tostring) == $n)' "$1" >/dev/null 2>&1; }
  oldleft(){ jq -e --arg r "$repo" --arg n "$pr" '(.number|tostring) == $n and ((.base.repo.full_name // $r) == $r)' "$out/pr.json" >/dev/null 2>&1 && return 0
    [ ! -s "$out/pr.json" ] || return 1
    local f; for f in "$out"/* "$out"/.[!.]* "$out"/..?*; do [ -e "$f" ] || [ -L "$f" ] || continue; case ${f##*/} in errors.txt|pr.json) ;; *) return 1;; esac; done; }
  if [ -n "$(ls -A "$out" 2>/dev/null)" ] && [ "$own_default" != 1 ] && ! owns "$out/manifest.json" && ! owns "$out/.bundle-owner" && ! oldleft; then
    echo "fetch-context.sh: --out '$out' is not a bundle of $repo#$pr (no matching .bundle-owner, manifest.json or pr.json): refusing to delete from it" >&2; exit 2
  fi
  # a marker or manifest naming ANOTHER repo or PR is never overridden, not even on the default path
  for f in manifest.json .bundle-owner; do
    if [ -s "$out/$f" ] && jq -e . "$out/$f" >/dev/null 2>&1 && ! owns "$out/$f"; then echo "fetch-context.sh: $out/$f names another repo or PR: refusing" >&2; exit 2; fi
  done
fi
mkdir -p "$out"; jq -cn --arg r "$repo" --argjson n "$pr" '{repo:$r,pr:$n}' > "$out/.bundle-owner" || { echo "fetch-context.sh: cannot write $out/.bundle-owner" >&2; exit 2; }
ERR=$out/errors.txt; : > "$ERR"
# the delta files belong to one fetch (header): gone before any network call, so a failed fetch leaves none
rm -f "$out/delta.patch" "$out/delta.patch.tmp" "$out/prior.json" "$out/prior.json.tmp" "$out/delta.json" "$out/delta-gate.json" "$out/delta-gate.json.tmp"
# and the seal of this PR's delta inputs (outside the bundle; the path is DELTA_PY seal_path's)
SEAL="$ROOT/delta-seal/${repo//\//_}_${pr//\//_}.json"; rm -f "$SEAL" "$SEAL.tmp"
TRAW=""
fail(){ echo "error: $*" >&2; echo "FATAL: $*" >> "$ERR"; [ -z "$TRAW" ] || rm -f "$TRAW"; exit 1; }
# get <args…>: 2 attempts, valid non-empty output required; stdout = the response
get(){ local i rc o; for i in 1 2; do o=$(gh api "$@" 2>>"$ERR"); rc=$?; if [ $rc -eq 0 ] && [ -n "$o" ]; then printf '%s' "$o"; return 0; fi; [ $i -eq 1 ] && sleep 2; done; echo "FAIL gh api $* (rc=$rc)" >> "$ERR"; return 1; }
pages(){ local o; o=$(get --paginate "$1") || return 1; jq -sc 'add // []' <<<"$o" || return 1; }

prev_head=$(jq -r '.head // ""' "$out/manifest.json" 2>/dev/null) || prev_head=""
get "repos/$repo/pulls/$pr" > "$out/pr.json" || fail "cannot fetch repos/$repo/pulls/$pr (see $ERR)"
jq -e .head.sha "$out/pr.json" >/dev/null || fail "pr.json has no head.sha"
head=$(jq -r .head.sha "$out/pr.json"); base=$(jq -r .base.sha "$out/pr.json"); o=${repo%/*}; r=${repo#*/}
# a runner sheet written for another head (or for an unknown one: no manifest) is stale — remove it, so the
# approve_on_clean gate (submit-review.sh) can never read an old clean sheet as this head's
if [ "$prev_head" != "$head" ]; then
  # post.log is NOT in the list: it is the record post.sh's exit 15 sends a person to read (post.sh header); a head move appends one separator line to it
  # replies.json is the walk's reply decisions, drafted on one head: a reply loop resumed on a new head must re-draft, never post them
  # trivial.json and auto.json are the auto-runner's (agents/auto-runner.md), written again after every fetch: no reader needs them across a head move
  HEADFILES="request.draft.json replies.draft.json replies.json walk.json kb.json request.json request.json.tmp trivial.json auto.json"
  stale=$(cd "$out" && ls triage.json sheet.json traps.json ff.json impact.json $HEADFILES 2>/dev/null | tr '\n' ' ')
  # the bundle belongs to a head too: a bundle.json is the mark of a COMPLETE bundle, so it goes first
  rm -f "$out/bundle.json" "$out/bundle.json.tmp"; rm -rf "$out/head" "$out/base" "$out/diffs" "$out/repo-rules"
  [ -z "$stale" ] || { (cd "$out" && rm -f triage.json sheet.json traps.json ff.json impact.json $HEADFILES); echo "note: head ${prev_head:0:9} -> ${head:0:9}: removed the stale runner sheet (${stale% })" >&2; }
  [ ! -f "$out/post.log" ] || [ -L "$out/post.log" ] || printf -- '-- head %s -> %s, fetch %s\n' "${prev_head:0:7}" "${head:0:7}" "$(date +%F)" >> "$out/post.log"
fi
# voice.md: the workspace's own wording rule, the first 30 lines (and at most 8192 bytes, cut at a whole line, never inside a UTF-8 character)
# of config.json voice_file (a path from the workspace root), for the runner to read before it writes a `comment`. Removed on every fetch (so
# unsetting the key leaves no file), written only when the key is set (null or absent: unset; "" and false are bad values). A bad value (not a string,
# empty, absolute, a `..` part, outside the workspace, inside a repo checkout or under .worktrees/, not a readable file) is one line in errors.txt
# (and on stderr), no voice.md, and the exit stays 0: a review that needs no wording is never refused, and nothing unattended rests on this file.
rm -f "$out/voice.md" "$out/voice.md.tmp"
VF=$(jq -r 'if has("voice_file") and .voice_file != null then (if (.voice_file | type) == "string" then "s:" + .voice_file else "b:" end) else "u:" end' "$ROOT/config.json" 2>/dev/null) || VF="b:"
vlog(){ echo "voice_file: $*" >> "$ERR"; echo "note: voice_file: $*" >&2; }
case $VF in
  u:) ;;
  s:*)
    vp=${VF#s:}; ws=$(dirname "$CTX"); vj=$(jq -cn --arg v "$vp" '$v')
    vf_why=""
    if [ -z "$vp" ]; then vf_why="must not be empty"
    else case "/$vp/" in /\/*|*/../*) vf_why="must be a path from the workspace root, not absolute and with no .. part";; esac; fi
    if [ -z "$vf_why" ]; then
      rp(){ python3 -I -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$1" 2>/dev/null; }
      vreal=$(rp "$ws/$vp"); wreal=$(rp "$ws")
      case "$vreal/" in "$wreal"/?*) ;; *) vf_why="resolves outside the workspace";; esac
    fi
    if [ -z "$vf_why" ]; then
      case "$vreal" in "$wreal"/.worktrees/*) vf_why="is under .worktrees/ (keep it outside any repo checkout)";; esac
    fi
    if [ -z "$vf_why" ]; then
      # a checkout can sit on a PR's branch and the wording file is text the runner follows: only the workspace root's own repo (if any) or the context store's own repo (its top level is the real path of $CTX) may hold it
      gtop=$(git -C "$(dirname "$vreal")" rev-parse --show-toplevel 2>/dev/null) && [ -n "$gtop" ] && gtop=$(rp "$gtop")
      if [ -n "${gtop:-}" ] && [ "$gtop" != "$wreal" ] && [ "$gtop" != "$(rp "$CTX")" ]; then vf_why="is inside a repo checkout (keep it outside any repo checkout, or inside the context store)"; fi
    fi
    if [ -z "$vf_why" ] && ! { [ -f "$vreal" ] && [ -r "$vreal" ]; }; then vf_why="is not a readable file"; fi
    if [ -n "$vf_why" ]; then vlog "config.json voice_file ($vj) $vf_why: no voice.md"
    else
      vcut=$(python3 -I -c '
import sys
N, CAP = 30, 8192
src, dst = sys.argv[1], sys.argv[2]
out, n, cut = b"", 0, False
with open(src, "rb") as f:
    while n < N:
        ln = f.readline(CAP + 1)
        if not ln:
            break
        if len(out) + len(ln) > CAP:
            cut = True
            if not out:  # one first line over the cap: cut it, but not inside a UTF-8 character
                b = ln[:CAP]
                i = len(b)
                while i > 0 and len(b) - i < 4 and b[i - 1] & 0xC0 == 0x80:
                    i -= 1
                if i > 0 and b[i - 1] >= 0xC0:
                    need = 2 if b[i - 1] < 0xE0 else 3 if b[i - 1] < 0xF0 else 4
                    if len(b) - (i - 1) < need:
                        b = b[: i - 1]
                out = b
            break
        out += ln
        n += 1
    else:
        cut = bool(f.read(1))
open(dst, "wb").write(out)
print("cut" if cut else "")
' "$vreal" "$out/voice.md.tmp" 2>/dev/null) && mv "$out/voice.md.tmp" "$out/voice.md" \
        || { rm -f "$out/voice.md.tmp" "$out/voice.md"; vlog "config.json voice_file ($vj) could not be read: no voice.md"; vcut=""; }
      [ "$vcut" != cut ] || vlog "config.json voice_file ($vj) truncated to 30 lines / 8192 bytes"
    fi;;
  *) vlog "config.json voice_file ($(jq -c .voice_file "$ROOT/config.json" 2>/dev/null)) must be a string, a path from the workspace root: no voice.md";;
esac
pages "repos/$repo/pulls/$pr/files?per_page=100" > "$out/files.json" || fail "cannot fetch the file list"
get "repos/$repo/pulls/$pr" -H 'Accept: application/vnd.github.diff' > "$out/diff.patch" || { echo "diff fetch failed (huge PR?) — per-file patches in files.json/diffs/ still apply" >> "$ERR"; : > "$out/diff.patch"; }
pages "repos/$repo/pulls/$pr/reviews?per_page=100" > "$out/reviews.json" || fail "cannot fetch reviews — mode would be wrong"
pages "repos/$repo/pulls/$pr/comments?per_page=100" > "$out/review_comments.json" || fail "cannot fetch review comments"
pages "repos/$repo/issues/$pr/comments?per_page=100" > "$out/issue_comments.json" || fail "cannot fetch issue comments"
# checks: check-runs (paginated) + the commit status API (external CI posts there, not as check-runs)
cr=$(get --paginate "repos/$repo/commits/$head/check-runs?per_page=100") || fail "cannot fetch check-runs"
jq -sc '[.[].check_runs[]? | {name, status, conclusion, app: .app.slug, url: .html_url}]' <<<"$cr" > "$out/checks.json" || fail "check-runs unparseable"
st=$(get "repos/$repo/commits/$head/status") || fail "cannot fetch the combined status"
jq -c '{state, total_count, statuses: [.statuses[]? | {context, state, target_url}]}' <<<"$st" > "$out/status.json"

# review threads (GraphQL, cursor-paginated; comments capped at 50 per thread, the root and the last comment read on their own:
# first:1 and last:1, as reply-threads.sh reads them, so last_author and n_comments hold for a thread of any length)
q='query($o:String!,$r:String!,$n:Int!,$c:String){repository(owner:$o,name:$r){pullRequest(number:$n){reviewThreads(first:50,after:$c){pageInfo{hasNextPage endCursor}nodes{id isResolved isOutdated path line originalLine originalStartLine diffSide resolvedBy{login} comments(first:50){nodes{databaseId author{login} body createdAt url}} root:comments(first:1){nodes{databaseId author{login} body url pullRequestReview{databaseId} originalCommit{oid}}} last:comments(last:1){totalCount nodes{databaseId author{login} body createdAt url}}}}}}}'
cursor=""; : > "$out/threads.raw"; complete=true
while :; do
  if [ -n "$cursor" ]; then resp=$(get graphql -f query="$q" -F o="$o" -F r="$r" -F n="$pr" -F c="$cursor"); else resp=$(get graphql -f query="$q" -F o="$o" -F r="$r" -F n="$pr"); fi
  [ -z "$resp" ] && { complete=false; echo "review threads incomplete: a page of the thread list could not be fetched" >> "$ERR"; break; }
  jq -c '.data.repository.pullRequest.reviewThreads.nodes[]?' <<<"$resp" >> "$out/threads.raw"
  if [ "$(jq -r '.data.repository.pullRequest.reviewThreads.pageInfo.hasNextPage' <<<"$resp")" = "true" ]; then cursor=$(jq -r '.data.repository.pullRequest.reviewThreads.pageInfo.endCursor' <<<"$resp"); else break; fi
done
jq -s --arg me "$ME" '[.[] | {id, is_resolved: .isResolved, is_outdated: .isOutdated, path, line: (.line // .originalLine), side: .diffSide,
   root_author: .comments.nodes[0].author.login, root_id: .comments.nodes[0].databaseId, mine: (.comments.nodes[0].author.login==$me),
   last_author: (if has("last") then .last.nodes[0].author.login else .comments.nodes[-1].author.login end), n_comments: (.last.totalCount // (.comments.nodes|length)),
   comments: [.comments.nodes[] | {id: .databaseId, author: .author.login, body, created_at: .createdAt, url}]}
   + (if (.last.totalCount // 0) > (.comments.nodes|length) then {last_comment: (.last.nodes[0] | {id: .databaseId, author: .author.login, body, created_at: .createdAt, url})} else {} end)]' "$out/threads.raw" > "$out/threads.json"
# the raw nodes (root review id, original commit, resolvedBy) stay for the delta step only, outside the bundle dir
TRAW=$(mktemp "${TMPDIR:-/tmp}/fetch-threads.XXXXXX") && mv "$out/threads.raw" "$TRAW" || { TRAW=""; rm -f "$out/threads.raw"; }
trap '[ -z "$TRAW" ] || rm -f "$TRAW"' EXIT; trap 'exit 143' INT TERM HUP

# mode decision: our last kit review (my-review.jq: the marker naming the commit the review sits on; never PENDING or DISMISSED,
# never an empty-body thread reply) against the live head. No kit review: full (also when the only reviews of ours are hand,
# bodiless or dismissed ones). Its marker head is the live head: replies_only; else follow_up
mine=$(jq -c --arg me "$ME" --arg scope mode --arg head "$head" -f "$KIT/skills/pr-review/scripts/my-review.jq" "$out/reviews.json") || fail "cannot read our last kit review from reviews.json"
marker_head=$(jq -r 'if .==null then "" else .marker_head end' <<<"$mine")
if [ -z "$marker_head" ]; then mode=full
elif [ "$marker_head" = "$head" ]; then mode=replies_only
else mode=follow_up; fi
# bot verdict: one helper, shared with pr-scan/pr-watch/pr-merge/trivial-check — pass the reviews
# we already fetched so this costs no extra gh call; exit 2 (no bot configured) reads as "n/a", never a failure.
bot_err=$(mktemp)
bot=$(bash "$KIT/skills/pr-watch/bot-verdict.sh" "$repo" "$pr" "$head" "$out/reviews.json" 2>"$bot_err"); bot_rc=$?
case $bot_rc in
  0) : ;;
  2) bot="n/a" ;;
  *) fail "bot-verdict.sh failed: $(head -1 "$bot_err")" ;;
esac
rm -f "$bot_err"
# the merge base of base and head: a base that moved on since the branch was cut would show its own newer changes as
# this PR's deletions. One compare call; a failure is a line in errors.txt and the base blobs come from base.sha.
# null means one thing: the compare call failed or gave no usable sha, base blobs are (or would be) read at base.sha; merge_base_source says so
merge_base=""
cmp=$(get "repos/$repo/compare/$base...$head?per_page=1") && merge_base=$(jq -r '.merge_base_commit.sha // ""' <<<"$cmp" 2>/dev/null)
if [ -z "$merge_base" ]; then echo "merge base unknown: no merge_base_commit for $base...$head; base blobs come from base.sha" >> "$ERR"
elif ! [[ $merge_base =~ ^[0-9a-f]{40}$ ]]; then echo "merge base unusable ($merge_base): base blobs come from base.sha" >> "$ERR"; merge_base=""; fi
base_ref=${merge_base:-$base}
jq -n --arg repo "$repo" --argjson pr "$pr" --arg head "$head" --arg base "$base" --arg merge_base "$merge_base" --arg mbsrc "$([ -n "$merge_base" ] && echo compare || echo fallback)" --arg mode "$mode" --arg me "$ME" \
  --argjson prj "$(jq -c '{title, state, author: .user.login, base_ref: .base.ref, default_branch: .base.repo.default_branch, head_ref: .head.ref, draft, mergeable_state, additions, deletions, changed_files, html_url, body, labels: [.labels[].name], requested_reviewers: [.requested_reviewers[].login], requested_teams: [.requested_teams[].slug], updated_at}' "$out/pr.json")" \
  --argjson mine "$mine" --arg marker_head "$marker_head" --arg bot "$bot" --argjson complete "$complete" \
  --argjson humans "$(jq -c --argjson b "$BOTS" --arg me "$ME" '[.[] | select((.user.login as $u | ($b|index($u))|not) and .user.login!=$me and .state!="PENDING")] | group_by(.user.login) | map({login: .[0].user.login, state: (last.state), commit: (last.commit_id[:9])})' "$out/reviews.json")" \
  --argjson threads "$(jq -c --arg me "$ME" '{total: length, unresolved: ([.[] | select(.is_resolved|not)] | length), mine_unresolved: ([.[] | select(.mine and (.is_resolved|not))] | length), mine_awaiting_me: ([.[] | select(.mine and (.is_resolved|not) and .last_author!=$me)] | length)}' "$out/threads.json")" \
  --argjson checks "$(jq -c --slurpfile s "$out/status.json" '{total: length, not_green: [.[] | select(.status=="completed" and (.conclusion!="success" and .conclusion!="skipped" and .conclusion!="neutral")) | "\(.name): \(.conclusion)"], pending: ([.[] | select(.status!="completed")] | length), status: {state: $s[0].state, total: $s[0].total_count, not_success: [$s[0].statuses[] | select(.state!="success") | "\(.context): \(.state)"]}}' "$out/checks.json")" \
  --argjson modelling "$(jq -c 'any(.[]; (.filename, (.previous_filename // "")) | test("^dbt/(models|macros|snapshots|seeds)/|^dbt/dbt_project\\.yml$"))' "$out/files.json")" \
  --argjson cov "$(jq -c --argjson fcap "$FILES_CAP" --argjson cm "$(jq -c '.changed_files // null' "$out/pr.json")" '
      {files_listed: length, changed_files: $cm, files_complete: ($cm != null and ($cm|type)=="number" and length >= $cm and length < $fcap),
         unlisted: (if ($cm|type)=="number" and $cm > length then $cm - length else 0 end), unreadable: null, no_content: null}' "$out/files.json")" \
  --arg out "$out" --arg fetched "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  '{repo:$repo, pr:$pr, head:$head, base:$base, merge_base:(if $merge_base=="" then null else $merge_base end), merge_base_source:$mbsrc, mode:$mode, me:$me, pr_meta:$prj,
    my_last_review:(if $mine==null then null else {id:$mine.id, state:$mine.state, commit_id:$mine.commit_id, submitted_at:$mine.submitted_at, marker_head:$marker_head, html_url:$mine.html_url} end),
    humans:$humans, modelling:$modelling, bot_assessment:$bot, threads:$threads, threads_complete:$complete, checks:$checks, coverage:$cov, context_dir:$out, fetched_at:$fetched}' \
  > "$out/manifest.json" 2>>"$ERR" || fail "manifest build failed (see $ERR)"

# ---- bundle: the files at head and base, per-file patches, KB traps — fetched once, in parallel, by shell ----
bundled_head=0; bundled_base=0; skipped=0
if [ "$bundle" = 1 ]; then
  # a fetch for a new head keeps nothing of an earlier one: files that left the PR, and a blob that fails now
  # must not show the content of an older head
  # bundle.json (written last, through a temp file) is the mark of a complete bundle: gone first, so a stop anywhere in between
  # leaves none, one line in errors.txt and a non-zero exit
  rm -f "$out/bundle.json" "$out/bundle.json.tmp"; rm -rf "$out/head" "$out/base" "$out/diffs" "$out/repo-rules"; mkdir -p "$out/head" "$out/base" "$out/diffs"
  BUNDLE_DONE=0
  trap '[ -z "$TRAW" ] || rm -f "$TRAW"; [ "$BUNDLE_DONE" = 1 ] || { echo "bundle incomplete: fetch stopped before bundle.json was written" >> "$ERR"; rm -f "$out/bundle.json.tmp"; }' EXIT
  trap 'exit 143' INT TERM HUP
  : > "$out/skipped.tsv"
  # per-file patches straight from files.json (no extra call); the `patch` field is dropped from files.json right after
  jq -r '.[] | select(.patch) | @base64' "$out/files.json" | while IFS= read -r b; do
    f=$(base64 -d <<<"$b"); p=$(jq -r .filename <<<"$f"); mkdir -p "$out/diffs/$(dirname "$p")"
    jq -r '"--- a/\(.previous_filename // .filename)\n+++ b/\(.filename)\n\(.patch)"' <<<"$f" > "$out/diffs/$p.patch"; done
  NOPATCH=$(jq -c '[.[] | select(.patch | not) | {path: .filename, status, prev: (.previous_filename // .filename), n: ((.additions // 0) + (.deletions // 0))}]' "$out/files.json") || fail "files.json unreadable for the coverage record"
  # files.json keeps no `patch` field from here on: the same text is in diffs/ and diff.patch (#781)
  jq -c 'map(del(.patch))' "$out/files.json" > "$out/files.json.tmp" && mv "$out/files.json.tmp" "$out/files.json" || { rm -f "$out/files.json.tmp"; echo "files.json patch strip failed" >> "$ERR"; }
  # contents at head (added/modified/renamed) and base (modified/removed/renamed) — capped by count and size.
  # files.json carries no byte size, only `.changes` (added+deleted LINES); bundle_max_kb treats one line as ~80 bytes
  # (a rough proxy for a file's changed part); bundle_blob_max_kb then caps the real bytes of each blob in fetch_blob.
  # fetch_blob retries a transient failure up to 3 times, backing off longer when the error looks like a
  # rate limit (403/429) — a swallowed error must never read as "the file is unchanged".
  # PR_REVIEW_FETCH_RETRY_DELAY: base backoff in seconds (default 2; a test sets it near 0 to stay fast).
  RDELAY=${PR_REVIEW_FETCH_RETRY_DELAY:-2}
  fetch_blob(){ # fetch_blob <ref> <path> <dest> <file path> [<previous path> [rule]]  (`rule`: a 404 is a final `absent` skip row, no retry)
    local o attempt err nbytes; mkdir -p "$(dirname "$3")"; err=$(mktemp "${TMPDIR:-/tmp}/fetch-blob.XXXXXX")
    for attempt in 1 2 3; do
      if o=$(gh api "repos/$repo/contents/$(jq -rn --arg p "$2" '$p|@uri')?ref=$1" -H 'Accept: application/vnd.github.raw+json' 2>"$err"); then
        nbytes=$(printf '%s' "$o" | wc -c)
        if [ "$nbytes" -gt $((BLOBKB*1024)) ]; then
          # too big to keep: nothing is written; one file per skip (like BLOBERR), merged into skipped.tsv after the wait
          if sk=$(mktemp "$BLOBSKIP/XXXXXX"); then
            printf '%s\t%s\tsize: %s bytes > bundle_blob_max_kb=%s\n' "$4" "${5:-$4}" "$nbytes" "$BLOBKB" > "$sk"; rm -f "$err"; return 0
          fi
          printf '%s\t%s\tblob %s:%s failed after 0 attempts: over bundle_blob_max_kb but the skip could not be recorded\n' "$4" "${5:-$4}" "$1" "$2" > "$(mktemp "$BLOBERR/XXXXXX")"; rm -f "$err"; return 1
        fi
        printf '%s' "$o" > "$3"; rm -f "$err"; return 0
      fi
      if [ "${6:-}" = rule ] && grep -qE 'HTTP 404' "$err"; then
        if sk=$(mktemp "$BLOBSKIP/XXXXXX"); then printf '%s\t%s\tabsent: not in the repository at the baseline ref %s\n' "$4" "${5:-$4}" "${1:0:9}" > "$sk"; rm -f "$err"; return 0; fi
        break
      fi
      if [ "$attempt" -lt 3 ]; then
        if grep -qiE '(^|[^0-9])(403|429)([^0-9]|$)|rate limit|retry.?after' "$err"; then sleep $((attempt * RDELAY)); else sleep "$RDELAY"; fi
      fi
    done
    # one file per failure (never a shared append target): concurrent background fetches writing their own
    # file each, created atomically by mktemp, cannot interleave or clobber one another's line.
    rm -f "$3"   # a failed fetch leaves no file at its path
    printf '%s\t%s\tblob %s:%s failed after 3 attempts: %s\n' "$4" "${5:-$4}" "$1" "$2" "$(tr '\n' ' ' < "$err" | cut -c1-160)" > "$(mktemp "$BLOBERR/XXXXXX")"; rm -f "$err"; return 1
  }
  # bounded concurrency: PR_REVIEW_FETCH_CONCURRENCY background fetches at a time (default 6), never one per file —
  # a 300-file PR must not fire 300 parallel requests and trip GitHub's secondary rate limit.
  BLOBERR=$(mktemp -d "${TMPDIR:-/tmp}/fetch-blob-errors.XXXXXX") || fail "cannot create a temp dir for the blob fetch errors"
  BLOBSKIP=$(mktemp -d "${TMPDIR:-/tmp}/fetch-blob-skips.XXXXXX") || fail "cannot create a temp dir for the blob size skips"; i=0; n=0; CONC=${PR_REVIEW_FETCH_CONCURRENCY:-6}
  spawn(){ "$@" & n=$((n+1)); [ $((n % CONC)) -eq 0 ] && wait; }
  # the optional previous_filename is the LAST field: read with a tab IFS drops an empty field in the middle and shifts the rest
  while IFS=$'\t' read -r status size path prev; do
    globhit=""
    while IFS= read -r g; do
      [ -n "$g" ] || continue
      # shellcheck disable=SC2254
      case "$path" in $g) globhit=$g; break;; esac
      # shellcheck disable=SC2254
      case "${path##*/}" in $g) globhit=$g; break;; esac
    done <<<"$SKIPGLOBS"
    if [ -n "$globhit" ]; then   # before the file count: a lockfile must not use up a bundle_max_files slot
      skipped=$((skipped+1)); printf '%s\tglob: matches bundle_skip_globs %s\n' "$path" "$globhit" >> "$out/skipped.tsv"; continue
    fi
    i=$((i+1))
    if [ "$i" -gt "$BMAXF" ]; then skipped=$((skipped+1)); printf '%s\tcap: over bundle_max_files=%s\n' "$path" "$BMAXF" >> "$out/skipped.tsv"; continue; fi
    if [ $(( ${size:-0} * 80 )) -gt $((BMAXKB*1024)) ] 2>/dev/null; then
      skipped=$((skipped+1))
      printf '%s\tsize: ~%sKB > bundle_max_kb=%s\n' "$path" "$(( ${size:-0} * 80 / 1024 ))" "$BMAXKB" >> "$out/skipped.tsv"
      continue
    fi
    case "$status" in
      added)           spawn fetch_blob "$head" "$path" "$out/head/$path" "$path" ;;
      removed)         spawn fetch_blob "$base_ref" "$path" "$out/base/$path" "$path" ;;
      renamed|copied)  spawn fetch_blob "$head" "$path" "$out/head/$path" "$path" "${prev:-$path}"; spawn fetch_blob "$base_ref" "${prev:-$path}" "$out/base/${prev:-$path}" "$path" "${prev:-$path}" ;;
      *)               spawn fetch_blob "$head" "$path" "$out/head/$path" "$path"; spawn fetch_blob "$base_ref" "$path" "$out/base/$path" "$path" ;;
    esac
  done < <(jq -r '.[] | [.status, ((.changes // 0)|tostring), .filename, (.previous_filename // "")] | @tsv' "$out/files.json")
  # the repo's own review rules, at the baseline ref, for each root rule file the PR did not touch by .filename or .previous_filename
  # (a touched one is judged by base/<path>, fetched above; a file the files API did not list at all reads as untouched, which is right at the baseline)
  for rf in CLAUDE.md AGENTS.md; do
    jq -e --arg p "$rf" 'any(.[]; .filename == $p or (.previous_filename // "") == $p)' "$out/files.json" >/dev/null 2>&1 && continue
    spawn fetch_blob "$base_ref" "$rf" "$out/repo-rules/$rf" "repo-rules/$rf" "repo-rules/$rf" rule
  done
  wait
  # a file over bundle_blob_max_kb on either side is dropped from both (one side without the other misleads a diff reader);
  # one skipped.tsv line per path however many sides were too big
  if find "$BLOBSKIP" -mindepth 1 -print -quit | grep -q .; then
    while IFS=$'\t' read -r p pv msg; do
      case $p in repo-rules/CLAUDE.md|repo-rules/AGENTS.md) ;; *) rm -f "$out/head/$p" "$out/base/$pv";; esac   # a rename: the head side is the new path, the base side the old (never head/<old>)
      printf '%s\t%s\n' "$p" "$msg"
    done < <(cat "$BLOBSKIP"/* | sort -u -t$'\t' -k1,1) >> "$out/skipped.tsv"
    skipped=$((skipped + $(cat "$BLOBSKIP"/* | cut -f1 | grep -v '^repo-rules/' | sort -u | wc -l)))   # a rule-file row is no touched file
  fi
  rm -rf "$BLOBSKIP"
  # a blob fetch exhausting its retries is a recorded, visible skip (skipped.tsv + errors.txt), not a
  # non-zero exit: the bundle still degrades gracefully, same as the file-count/size caps above, and
  # callers already see it in the printed "skipped" summary.
  if find "$BLOBERR" -mindepth 1 -print -quit | grep -q .; then
    # one skipped.tsv line per file path, however many sides failed (a rename's two blobs are one file); errors.txt keeps every line
    for f in "$BLOBERR"/*; do
      raw=$(cat "$f"); p=${raw%%$'\t'*}; rest=${raw#*$'\t'}; pv=${rest%%$'\t'*}; ln=${rest#*$'\t'}
      # one side of a file without the other misleads a diff reader (the size skip drops both too)
      case $p in repo-rules/CLAUDE.md|repo-rules/AGENTS.md) ;; *) [ -n "$p" ] && [ "$rest" != "$raw" ] && rm -f "$out/head/$p" "$out/base/$pv";; esac
      if [ -n "$p" ] && [ "$p" != "$raw" ] && ! cut -f1 "$out/skipped.tsv" | grep -qxF -- "$p"; then
        case "$ln" in *" failed after 0 attempts:"*) why="fetch-failed: over cap, skip not recorded";; *) why="fetch-failed: after retries, see errors.txt";; esac
        printf '%s\t%s\n' "$p" "$why" >> "$out/skipped.tsv"; case $p in repo-rules/CLAUDE.md|repo-rules/AGENTS.md) ;; *) skipped=$((skipped+1));; esac
      fi
      echo "$ln" >> "$ERR"
    done
  fi
  rm -rf "$BLOBERR"
  # coverage, final: a no-patch file is unreadable unless nothing changed in it AND the copies in the bundle prove it (header)
  UNR=$(mktemp "${TMPDIR:-/tmp}/fetch-unread.XXXXXX") && NOC=$(mktemp "${TMPDIR:-/tmp}/fetch-nocontent.XXXXXX") || fail "cannot create a temp file for the coverage record"
  while IFS=$'\t' read -r p st pv n; do
    [ -n "$p" ] || continue
    same=0
    if [ "${n:-1}" = 0 ]; then
      case $st in
        added) [ -f "$out/head/$p" ] && [ ! -s "$out/head/$p" ] && same=1 ;;
        removed) [ -f "$out/base/$p" ] && [ ! -s "$out/base/$p" ] && same=1 ;;
        *) [ -f "$out/head/$p" ] && [ -f "$out/base/$pv" ] && cmp -s "$out/head/$p" "$out/base/$pv" && same=1 ;;
      esac
    fi
    if [ "$same" = 1 ]; then printf '%s\tno-content-change: %s, no changed lines, identical or empty\n' "$p" "$st" >> "$NOC"
    else printf '%s\tno-patch: GitHub sent no patch (binary file, or a diff too large)\n' "$p" >> "$UNR"; fi
  done < <(jq -r '.[] | [.path, .status, .prev, (.n|tostring)] | @tsv' <<<"$NOPATCH")
  tsv_list(){ jq -Rn '[inputs | split("\t") | {path: .[0], reason: .[1]}]' "$1"; }
  jq -c --slurpfile u <(tsv_list "$UNR") --slurpfile nc <(tsv_list "$NOC") '.coverage.unreadable = $u[0] | .coverage.no_content = $nc[0]' "$out/manifest.json" > "$out/manifest.json.tmp" \
    && mv "$out/manifest.json.tmp" "$out/manifest.json" || { rm -f "$out/manifest.json.tmp" "$UNR" "$NOC"; fail "coverage record could not be written to manifest.json"; }
  # a file GitHub sent no `patch` for and the bundle cannot show has no diffs/ file: one `no-patch` row unless a glob, cap, size or fetch row already names it
  NEWROWS=$(mktemp "${TMPDIR:-/tmp}/fetch-nopatch.XXXXXX") || fail "cannot create a temp file for the no-patch rows"
  awk -F'\t' -v seenf="$out/skipped.tsv" 'FILENAME == seenf {seen[$1] = 1; next} !($1 in seen)' "$out/skipped.tsv" "$UNR" > "$NEWROWS"
  nrows=$(wc -l < "$NEWROWS"); cat "$NEWROWS" >> "$out/skipped.tsv"; rm -f "$NEWROWS" "$UNR" "$NOC"
  skipped=$((skipped + nrows))
  bundled_head=$(find "$out/head" -type f | wc -l); bundled_base=$(find "$out/base" -type f | wc -l)
  # KB traps pre-grepped: every `## ` or `### ` section whose heading contains the word "traps" (case-insensitive, word-bounded so "Trapsheet" is not kept: "Known
  # traps", "Repo-specific traps", "Traps", "Traps & machinery facts"), plus every `## ` section whose heading shares
  # a word with a touched path. A `### ` heading under a kept `## ` section stays inside it; a kept `### ` section
  # ends at the next `##`/`###` heading. When the KB has no traps heading at all the whole doc is passed, with a
  # one-line note first, so a KB that names its section differently never reaches the runner empty.
  # The traps heading is a fixed word-bounded regex ("Trapsheet" is not kept); filename words are matched as a plain
  # substring (index(), never a regex): a word taken from a filename may carry parentheses,
  # brackets or other regex metacharacters, and building a live pattern from it used to break the match (or the
  # whole awk program) silently — a fixed-string search cannot mis-parse.
  kb="$CTX/pr-reviews/$r.md"; : > "$out/kb-traps.md"; traps_note=""; paths_dropped=0; traps_filter="skipped (no KB for this repo)"
  if [ -f "$kb" ]; then
    words=$(jq -r '[.[] | .filename | split("/")[] | split(".")[0] | select(length>3)] | unique | .[]' "$out/files.json" | tr '\n' '|' | sed 's/|$//')
    awk -v words="$words" 'BEGIN{n = split(words, arr, "|"); keep = 0; lvl = 0; found = 0}
      /^###? /{
        l = ($0 ~ /^### /) ? 3 : 2
        istrap = (tolower($0) ~ /(^|[^a-z])traps([^a-z]|$)/)
        if (istrap) found = 1
        if (!(keep && l > lvl)) {
          keep = istrap
          if (!keep && l == 2 && n > 0) {
            line = tolower($0)
            for (i = 1; i <= n; i++) { if (arr[i] != "" && index(line, tolower(arr[i])) > 0) { keep = 1; break } }
          }
          lvl = l
        }
      }
      keep{print}
      END{exit (found ? 0 : 3)}' "$kb" > "$out/kb-traps.md"; awk_rc=$?
    if [ "$awk_rc" -ne 0 ] && [ "$awk_rc" -ne 3 ]; then
      echo "kb-traps awk rc=$awk_rc" >> "$ERR"
    fi
    # path-scoped traps (#788): a bullet tagged `[paths: a/**, *.sql]` stays only when one of its globs matches a touched path
    # (the file's name or, for a rename, its previous name). Every other case keeps the bullet: no tag, a tag that cannot be read
    # (no closing bracket, an empty list or item, a glob character outside A-Za-z0-9_.*?+@~/-, a leading slash, a `.` or `..`
    # segment, two tags, a tag inside a backtick span), a bullet inside a code fence or whose block holds or is followed by a fence
    # line or by an indented paragraph after a blank line (dropping it could unbalance the fence), a file list that is not complete (coverage.files_complete is not true), an
    # unreadable files.json, a filter that failed. Fence lines are never dropped, so the output's fences stay as balanced as the
    # input's. A KB with no `[paths:` text at all is never touched: its kb-traps.md is byte-identical to what it was before the tag.
    # The outcome goes to manifest.json `traps` ({filter: "applied" | "skipped (<why>)", dropped: n}) and one summary line.
    paths_dropped=0; traps_filter="skipped (no traps heading: the whole KB is passed)"
    [ "$awk_rc" -eq 0 ] || [ "$awk_rc" -eq 3 ] || traps_filter="skipped (the traps sections could not be read)"
    if [ "$awk_rc" -eq 0 ]; then traps_filter="skipped (no [paths:] tag in the KB)"; fi
    if [ "$awk_rc" -eq 0 ] && grep -qi '\[paths:' "$out/kb-traps.md"; then
      files_complete=$(jq -r '.coverage.files_complete' "$out/manifest.json" 2>/dev/null)
      if pd=$(python3 -I -c '
import json, re, sys
kbp, fp, complete = sys.argv[1], sys.argv[2], sys.argv[3]
SAFE = re.compile(r"[A-Za-z0-9_.*?+@~/-]+")
TAG = re.compile(r"\[paths:([^\]]*)\]", re.I)
FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
def rx(g):
    if g.endswith("/"):
        g += "**"
    pre = "" if "/" in g else "(?:.*/)?"
    out, i = "", 0
    while i < len(g):
        if g.startswith("**/", i):
            out += "(?:.*/)?"; i += 3
        elif g.startswith("**", i):
            out += ".*"; i += 2
        elif g[i] == "*":
            out += "[^/]*"; i += 1
        elif g[i] == "?":
            out += "[^/]"; i += 1
        else:
            out += re.escape(g[i]); i += 1
    return re.compile(pre + out)
def readable(x):
    if x.startswith("./"):
        x = x[2:]
    segs = x.split("/")
    if x.endswith("/"):
        segs = segs[:-1]
    if not x or not SAFE.fullmatch(x) or x.startswith("/") or "***" in x or any(s in ("", ".", "..") for s in segs):
        return None
    return x
def globs(line):
    """The compiled globs of a well-formed tag on this bullet line; None when there is no tag or it cannot be read (keep the bullet).
    A `[paths:` inside a backtick span is text about the tag, not a tag; a line whose backticks do not pair is not judged."""
    if line.count("`") % 2:
        return None
    bare = re.sub(r"`+[^`]*`+", "", line)
    tags = TAG.findall(bare)
    if len(tags) != 1 or len(re.findall(r"\[paths:", bare, re.I)) != 1:
        return None
    items = [readable(x.strip()) for x in tags[0].split(",")]
    if not items or any(x is None for x in items):
        return None
    return [rx(x) for x in items]
files, why = set(), ""
try:
    with open(fp, encoding="utf-8") as fh:
        listed = json.load(fh)
    for e in listed:
        for k in ("filename", "previous_filename"):
            v = e.get(k)
            if isinstance(v, str) and v:
                files.add(v)
    if complete != "true":
        why = "the file list is not complete"
    elif not files:
        why = "no touched file is listed"
except Exception:
    why = "files.json cannot be read"
with open(kbp, encoding="utf-8", errors="surrogateescape", newline="") as f:
    lines = f.read().splitlines(True)
def fence(ln):
    m = FENCE.match(ln)
    return m.group(1) if m else None
out, i, dropped, n, opened = [], 0, 0, len(lines), None
while i < n:
    ln = lines[i]
    if opened is not None:  # inside a fence: copied as is, and a bullet here is never judged
        fv = fence(ln)
        if fv and fv[0] == opened[0] and len(fv) >= len(opened) and not ln.strip()[len(fv):].strip():
            opened = None
        out.append(ln); i += 1
        continue
    fv = fence(ln)
    if fv:
        opened = fv; out.append(ln); i += 1
        continue
    if ln.startswith("- "):
        j = i + 1
        while j < n and lines[j].strip() and not lines[j].startswith(("- ", "#")) and not fence(lines[j]):
            j += 1
        k = j
        while k < n and not lines[k].strip():
            k += 1
        near_fence = k < n and fence(lines[k]) is not None  # a fence right after the bullet may belong to it: keep, unjudged
        # an indented paragraph after a blank line is its continuation: dropping the first line would leave it behind
        cont = k > j and k < n and lines[k][:1].isspace()
        g = globs(ln) if not why and not near_fence and not cont else None
        if g is not None and not any(r.fullmatch(x) for r in g for x in files):
            dropped += 1
        else:
            out.extend(lines[i:j])
        i = j
    else:
        out.append(ln); i += 1
if dropped:
    with open(kbp + ".tmp", "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write("".join(out))
print("skipped (%s)" % why if why else "applied %d" % dropped)
' "$out/kb-traps.md" "$out/files.json" "$files_complete" 2>>"$ERR"); then
        case $pd in
          "applied "[0-9]*) n_pd=${pd#applied }
            if [ "$n_pd" -gt 0 ] 2>/dev/null; then
              if mv "$out/kb-traps.md.tmp" "$out/kb-traps.md"; then paths_dropped=$n_pd; traps_filter=applied
              else rm -f "$out/kb-traps.md.tmp"; traps_filter="skipped (the filtered file could not be written: every trap kept)"; fi
            else traps_filter=applied; fi ;;
          "skipped ("*) traps_filter=$pd ;;
          *) rm -f "$out/kb-traps.md.tmp"; traps_filter="skipped (the filter failed: every trap kept)"; echo "kb-traps path filter printed '$pd': every tagged trap kept" >> "$ERR" ;;
        esac
      else rm -f "$out/kb-traps.md.tmp"; traps_filter="skipped (the filter failed: every trap kept)"; echo "kb-traps path filter failed: every tagged trap kept" >> "$ERR"; fi
    fi
    if [ "$awk_rc" -eq 3 ]; then
      traps_note="TRAPS: no traps section, whole KB passed"
      { echo "$traps_note"; echo ""; cat "$kb"; } > "$out/kb-traps.md"
      echo "<!-- source: .context/pr-reviews/$r.md — no traps heading found, whole KB -->" >> "$out/kb-traps.md"
    else
      pd_note=""; [ "$paths_dropped" -gt 0 ] && pd_note="; $paths_dropped trap(s) left out: their [paths:] globs match none of the touched files"
      echo "" >> "$out/kb-traps.md"; echo "<!-- source: .context/pr-reviews/$r.md — sections: traps headings + headings matching touched paths$pd_note -->" >> "$out/kb-traps.md"
    fi
  fi
  jq -c --arg f "$traps_filter" --argjson d "$paths_dropped" '.traps = {filter: $f, dropped: $d}' "$out/manifest.json" > "$out/manifest.json.tmp" \
    && mv "$out/manifest.json.tmp" "$out/manifest.json" || { rm -f "$out/manifest.json.tmp"; fail "the traps record could not be written to manifest.json"; }
  jq -n --slurpfile m "$out/manifest.json" --slurpfile f "$out/files.json" --slurpfile t "$out/threads.json" --slurpfile c "$out/checks.json" --slurpfile s "$out/status.json" \
     --slurpfile np <(jq -c '[.[].path]' <<<"$NOPATCH") --argjson bh "$bundled_head" --argjson bb "$bundled_base" --argjson sk "$skipped" --arg kb "$out/kb-traps.md" --arg skd "$out/skipped.tsv" \
     '{manifest: $m[0],
       files: [$f[0][] | {filename, status, additions, deletions, changes, previous_filename, head: ("head/" + .filename), base: ("base/" + (.previous_filename // .filename)), diff: (.filename as $fn | if ($np[0] | map(. == $fn) | any) then null else "diffs/" + .filename + ".patch" end)}],
       unresolved_threads: [$t[0][] | select(.is_resolved|not) | {id, path, line, root_author, last_author, mine, n_comments, last_comment: ((.last_comment // .comments[-1]) | {author, body: .body[:600], url})}],
       checks: $c[0], status: $s[0],
       coverage: $m[0].coverage,
       bundle: {head_files: $bh, base_files: $bb, skipped: $sk, skipped_detail: $skd, kb_traps: $kb, traps: $m[0].traps, note: "the review reads this dir: for a touched file listed in skipped.tsv (a repo-rules/ row is a rule file, never a touched one), diffs/<path>.patch is the evidence and one bounded live read is allowed (agents/review-runner.md § Contract); a file with diff null or listed in coverage.unreadable has no patch here: it is not reviewed until read, never assumed clean"}}' > "$out/bundle.json.tmp" 2>>"$ERR" && mv "$out/bundle.json.tmp" "$out/bundle.json" || fail "bundle.json build failed (see $ERR)"
  BUNDLE_DONE=1
fi

# ---- delta (#785): follow_up mode with at least one earlier finding of ours; no finding, no file and no line (the full runner) ----
delta_line=""
if [ "$mode" = follow_up ] && [ -n "$TRAW" ] && DIN=$(mktemp -d "${TMPDIR:-/tmp}/fetch-delta.XXXXXX"); then
  jq -n --arg repo "$repo" --argjson pr "$pr" --arg head "$head" --arg mh "$marker_head" --arg me "$ME" --argjson dmax "$DMAX" --argjson mg "$DMARGIN" \
    --arg footer "$(jq -r '.footer // ""' "$ROOT/config.json" 2>/dev/null)" --argjson mine "$mine" --slurpfile m "$out/manifest.json" \
    '{repo: $repo, pr: $pr, head: $head, marker_head: $mh, me: $me, dmax: $dmax, margin: $mg, footer: $footer, mine: $mine,
      pr_author: $m[0].pr_meta.author, threads_complete: $m[0].threads_complete, coverage: $m[0].coverage}' > "$DIN/in.json" 2>>"$ERR" \
    && nf=$(python3 -I -c "$DELTA_PY" count "$DIN/in.json" "$TRAW" 2>>"$ERR") || nf=x
  case $nf in
    0) ;;
    ''|*[!0-9]*) delta_line="delta: full runner - the earlier findings could not be read"; echo "delta: the earlier findings could not be read: no prior.json" >> "$ERR" ;;
    *) cmp_ok=0; ev_ok=0
       get "repos/$repo/compare/$marker_head...$head" > "$DIN/compare.json" && cmp_ok=1
       pages "repos/$repo/issues/$pr/events?per_page=100" > "$DIN/events.json" && ev_ok=1
       mkdir -p "$ROOT/delta-seal" 2>>"$ERR"
       delta_line=$(python3 -I -c "$DELTA_PY" prior "$out" "$DIN/in.json" "$TRAW" "$cmp_ok" "$ev_ok" "$DIN" "$SEAL" 2>>"$ERR") \
         || { rm -f "$out/prior.json" "$out/prior.json.tmp" "$out/delta.patch" "$out/delta.patch.tmp" "$SEAL" "$SEAL.tmp"; echo "delta: prior.json could not be built" >> "$ERR"; delta_line="delta: full runner - prior.json could not be built"; } ;;
  esac
  rm -rf "$DIN"
fi
[ -z "$TRAW" ] || rm -f "$TRAW"
echo "context: $out"
jq -r '"\(.repo)#\(.pr) · head \(.head[:9]) · base \(.base[:9]) (merge base \(if .merge_base then .merge_base[:9] else "unknown, base.sha used" end)) · mode \(.mode) · \(.pr_meta.author): \(.pr_meta.title)\n+\(.pr_meta.additions)/-\(.pr_meta.deletions) in \(.pr_meta.changed_files) files · \(.pr_meta.mergeable_state) · draft=\(.pr_meta.draft) · \(.pr_meta.state) · base \(.pr_meta.base_ref)\(if .pr_meta.base_ref!=.pr_meta.default_branch then " (STACKED, default \(.pr_meta.default_branch))" else "" end) · labels \(.pr_meta.labels|join(","))\nhumans: \(if (.humans|length)==0 then "none" else (.humans|map("\(.login)=\(.state)@\(.commit)")|join(" ")) end) · bot: \(.bot_assessment)\nthreads: \(.threads.unresolved)/\(.threads.total) unresolved (mine \(.threads.mine_unresolved), awaiting me \(.threads.mine_awaiting_me)) complete=\(.threads_complete) · checks not green: \(.checks.not_green|join("; ")|if .=="" then "none" else . end) pending=\(.checks.pending) · status \(.checks.status.state)/\(.checks.status.total)\(if (.checks.status.not_success|length)>0 then " (" + (.checks.status.not_success|join("; ")) + ")" else "" end)\nmy last kit review: \(if .my_last_review==null then "none (no marker review of ours)" else "\(.my_last_review.state) on \(.my_last_review.commit_id[:9]) (marker \(.my_last_review.marker_head[:9]))" end)"' "$out/manifest.json"
if [ "$bundle" = 1 ]; then
  skip_summary="$skipped skipped"
  if [ "$skipped" -gt 0 ] && [ -s "$out/skipped.tsv" ]; then
    br=$(grep -v '^repo-rules/' "$out/skipped.tsv" | cut -f2 | cut -d: -f1 | sort | uniq -c | awk '{printf "%s %s, ", $2, $1}' | sed 's/, $//')
    skip_summary="$skipped skipped ($br)"
  fi
  echo "bundle: $bundled_head files at head · $bundled_base at base · $skip_summary · diffs/ kb-traps.md bundle.json skipped.tsv"
  jq -r '.coverage | "coverage: \(.files_listed) of \(.changed_files // "?") changed files listed" + (if .files_complete then "" else " — INCOMPLETE: files_complete=false, \(.unlisted) not listed" end) + " · unreadable: \(.unreadable|length)" + (if (.unreadable|length)>0 then " (\([.unreadable[:3][].path]|join(", "))\(if (.unreadable|length)>3 then ", …" else "" end))" else "" end)' "$out/manifest.json"
  [ -n "${traps_note:-}" ] && echo "$traps_note"
  if [ "$traps_filter" = applied ]; then echo "traps: [paths:] filter applied · $paths_dropped trap(s) left out (kb-traps.md, manifest.json traps)"
  else echo "traps: [paths:] filter $traps_filter · every trap kept"; fi
fi
[ -z "$delta_line" ] || echo "$delta_line"
[ -s "$ERR" ] && echo "errors: $(wc -l < "$ERR") lines in $ERR"
exit 0
