#!/usr/bin/env python3
"""verified.py — the mechanical half of pr-open's `## Verified` section: run the repo's declared verify
command in the pushed worktree and print the block the body pastes, or check a drafted body's `## Verified`
section for a bare claim and (with --pr) a stale recorded head. Stdlib only; reuses evidence_check.py's
evidence-shape checks (`CLAIM_SEP`, `has_evidence`, `CMD_OUTPUT`) rather than writing a second checker.

Usage:
  verified.py run --repo-dir <dir> --cmd "<cmd>" [--timeout <s>]
      Runs <cmd> through a shell in <dir>, with a <s>-second timeout (default 300). Prints the block
      `pr-open` pastes under `## Verified`: the command, <dir>'s HEAD (9-char, pr-merge.sh's display
      width), the exit code (or `timeout` when <s> ran out), then the last 15 lines of combined
      stdout+stderr — ANSI colour codes stripped, capped at 1200 bytes — in a fenced block.

  verified.py check <body-file | -> [--allow-failed] [--pr <owner/repo> <n>]
      Reads the body's `## Verified` section and judges each line alone: a `` `cmd` → `output` `` line
      (evidence_check.py's own CMD_OUTPUT shape) or a `claim · <evidence>` line passes; the lines of a
      declared-command block (`Command:`/`Exit:` with a non-empty fenced tail) and a `Not verified
      locally: <reason>` line exempt only themselves. Any other line is refused, one per bare claim on
      stderr, in the same style as evidence_check.py. A non-zero or `timeout` `Exit:` prints `FAILED EXIT
      <value>` and exits 3 unless --allow-failed (pr-open passes it only when its own verify command
      failed — the draft case). A `Head: <sha>` line is provenance and passes; a prose sentence about the head
      does not. A heading that starts with `## Verified` but is not exactly that exits 3
      and is named. No `## Verified` heading at all passes too (same as
      evidence_check.py on a body with no `**Verified**` section — this tool checks claim shape, never
      whether the section exists). With --pr, also reads the section's recorded `Head:` sha and compares
      it with the PR's current head, printing `STALE <old> → <new>` when they differ — the diagram
      check's re-run-on-head-move reminder (SKILL.md § Diagrams step 5) applies here too.

Exit codes: 0 clean; 2 bad usage, an unreadable file, or a failed `gh`/`git` call; 3 (`check` only) a bare
claim and/or a stale recorded head.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
sys.path.insert(0, str(KIT / "context-db" / "bin"))
import evidence_check as ec  # noqa: E402 — the one place the evidence-shape regexes live
import fsutil  # noqa: E402 — the one `<file | ->` reader

try:
    import kit_profile  # type: ignore  # noqa: E402
except Exception:  # env store absent (bare checkout) — gh still runs with the plain environment
    kit_profile = None  # type: ignore[assignment]

MAX_LINES = 15
MAX_BYTES = 1200
HEAD_DISPLAY_LEN = 9  # pr-merge.sh's `head_of` convention — a short sha, never the full 40 chars
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
VERIFIED_HEAD = "## Verified"
NOT_VERIFIED_RE = re.compile(r"^Not verified locally:\s*\S")
FENCE_RE = re.compile(r"^(`{3,})[^\n]*\n(.*?)\n\1[ \t]*$", re.DOTALL | re.MULTILINE)
FENCE_OPEN_RE = re.compile(r"^(([`~])\2{2,})")  # a backtick or tilde fence; it closes with its own mark
# The lines `run` prints, by shape: a line only starts like one when its value has the block's shape.
CMD_PAREN_OUTPUT = re.compile(  # `cmd` (on <sha>) → output; ``cmd with a ` inside`` too
    r"(?:`[^`\n]+`|``[^\n]+?``)\s*(?:\([^()\n]*\)\s*)?→\s*\S")
BLOCK_KIND_RE = re.compile(r"^(Command|Exit):")
BLOCK_SHAPE = {
    # what render_block prints: the command may itself hold backticks, so anything between the outer two
    "Command": re.compile(r"^Command:\s*`[^\n]*[^`\s\n][^\n]*`(?:\s*\(timeout \d+s\))?\s*$"),
    "Exit": re.compile(r"^Exit:\s*`?(?:\d+|timeout)`?\s*$"),
}
HEAD_ONLY_RE = re.compile(r"^Head:\s*`?([0-9A-Fa-f]{7,40})`?\.?$")  # the one provenance spelling
EXIT_ANY_RE = re.compile(r"^Exit:(.*)$")
FOOTER_RE = re.compile(r"^session `")  # the body's mandatory last line (SKILL.md step 1)


# ── run ──────────────────────────────────────────────────────────────────────────────────────
def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s)


def bound_tail(text: str, max_lines: int = MAX_LINES, max_bytes: int = MAX_BYTES) -> str:
    """The last `max_lines` lines of `text`, colour codes stripped, capped at `max_bytes` (kept from the
    tail end — a cut that lands mid-line drops that partial leading line, unless it is all there is)."""
    text = strip_ansi(text)
    lines = text.splitlines()
    out = "\n".join(lines[-max_lines:] if len(lines) > max_lines else lines)
    data = out.encode("utf-8", errors="replace")
    if len(data) > max_bytes:
        data = data[-max_bytes:]
        out = data.decode("utf-8", errors="ignore")
        if "\n" in out:
            out = out.split("\n", 1)[1]
    return out


def git_head(repo_dir: str) -> str:
    try:
        p = subprocess.run(["git", "-C", repo_dir, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"FAIL git -C {repo_dir} rev-parse HEAD timed out after 30s")
    if p.returncode != 0:
        raise SystemExit(f"FAIL git -C {repo_dir} rev-parse HEAD: {p.stderr.strip()[:300]}")
    return p.stdout.strip()[:HEAD_DISPLAY_LEN]


def run_cmd(repo_dir: str, cmd: str, timeout: int) -> dict:
    head = git_head(repo_dir)
    try:
        p = subprocess.run(cmd, shell=True, cwd=repo_dir, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, timeout=timeout)
        exit_code: int | str = p.returncode
        output = p.stdout or ""
    except subprocess.TimeoutExpired as e:
        exit_code = "timeout"
        raw = e.output
        output = raw if isinstance(raw, str) else (raw.decode("utf-8", "replace") if raw else "")
    return {"command": cmd, "head": head, "exit": exit_code, "tail": bound_tail(output)}


def fence_for(text: str) -> str:
    """A backtick fence longer than any backtick run in `text` (minimum 3), so a stray ``` line in the
    tail can never close the block early."""
    longest = max((len(m.group(0)) for m in re.finditer(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def render_block(r: dict, timeout: int) -> str:
    fence = fence_for(r["tail"])
    return "\n".join([
        f"Command: `{r['command']}` (timeout {timeout}s)",
        f"Head: `{r['head']}`",
        f"Exit: `{r['exit']}`",
        "",
        fence,
        r["tail"],
        fence,
    ])


# ── check ────────────────────────────────────────────────────────────────────────────────────
def verified_section(body: str) -> tuple[int, str] | None:
    """(the 1-based line the section's text starts on, that text) — None when the body carries no
    `## Verified` heading at all. The section ends at the next `## ` heading, the mandatory footer line
    (`session `<name>``), an HTML comment line (a diagram-plan marker can follow the footer too), or end
    of text — whichever comes first — so a `## Verified` section that is the body's last heading does not
    swallow the footer. A line inside a fenced tail (shape 1) is never mistaken for one of those endings,
    and blank lines never end the section themselves."""
    lines = body.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.strip() == VERIFIED_HEAD:
            start = i + 1
            break
    if start is None:
        return None
    end = len(lines)
    in_fence = False
    fence_len, fence_ch = 0, "`"
    for j in range(start, len(lines)):
        line = lines[j]
        stripped = line.strip()
        if in_fence:
            if re.fullmatch(rf"{re.escape(fence_ch)}{{{fence_len},}}", stripped):
                in_fence = False
            continue
        if not stripped:
            continue
        m = FENCE_OPEN_RE.match(stripped)
        if m:
            in_fence = True
            fence_len = len(m.group(1))
            fence_ch = m.group(2)
            continue
        if line.startswith("## ") or stripped.startswith("<!--") or FOOTER_RE.match(stripped):
            end = j
            break
    while end > start and not lines[end - 1].strip():
        end -= 1
    return start + 1, "\n".join(lines[start:end])


def has_line_evidence(claim: str) -> bool:
    """One line's evidence, judged alone and by evidence_check.py's rule: a `cmd` → `output` shape (a
    parenthesis may stand between the command and the arrow), or an evidence item in the tail after ` · `.
    A number, URL or word inside the claim itself never counts."""
    return bool(CMD_PAREN_OUTPUT.search(claim)) or ec.has_evidence(claim)


def unfenced_lines(text: str):
    """(1-based index, stripped line) for every line outside a fenced block (and not a fence line itself)."""
    in_fence = False
    fence_len, fence_ch = 0, "`"
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if in_fence:
            if re.fullmatch(rf"{re.escape(fence_ch)}{{{fence_len},}}", line):
                in_fence = False
            continue
        fm = FENCE_OPEN_RE.match(line)
        if fm:
            in_fence = True
            fence_len = len(fm.group(1))
            fence_ch = fm.group(2)
            continue
        yield i, line


def bare_claims(section_start: int, section: str) -> list[tuple[int, str]]:
    """Lines in a `## Verified` section with no evidence, each judged alone. Exempt, and only themselves: a
    `Not verified locally: <reason>` line, a `Head: <sha>` provenance line, and the `Command:`/`Exit:` lines
    plus the closed, non-empty fenced tail of one declared-command block (each block needs its own tail).
    A line that only starts like one of those is judged as a claim; every other non-blank line needs a
    `claim · <evidence>` tail or a `cmd` → `output` shape, else it is bare."""
    lines = section.splitlines()
    if not section.strip():
        return [(section_start, "(empty ## Verified section)")]
    out: list[tuple[int, str]] = []

    def judge(idx: int) -> None:
        line = lines[idx].strip()
        if not line or NOT_VERIFIED_RE.match(line) or HEAD_ONLY_RE.match(line):
            return
        claim = line[2:].strip() if line.startswith("- ") else line
        if not has_line_evidence(claim):
            out.append((section_start + idx, claim))

    run: list[int] = []  # Command:/Exit: lines of the block being read
    kinds: set[str] = set()

    def flush(has_tail: bool) -> None:
        if "Command" in kinds and "Exit" in kinds:
            if not has_tail:
                out.append((section_start + run[0], "declared-command block has no pasted output"))
        else:
            for k in run:
                judge(k)
        run.clear()
        kinds.clear()

    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        fm = FENCE_OPEN_RE.match(line)
        if fm:
            close = next((j for j in range(i + 1, len(lines))
                          if re.fullmatch(rf"`{{{len(fm.group(1))},}}", lines[j].strip())), None)
            is_tail = bool(run) and "Command" in kinds and "Exit" in kinds and close is not None
            if is_tail:
                flush(any(x.strip() for x in lines[i + 1:close]))
                i = close + 1
                continue
            flush(False)
            if close is not None:  # a fence that is no block's tail exempts nothing: judge its content
                for k in range(i + 1, close):
                    judge(k)
                i = close + 1
            else:
                i += 1
            continue
        if HEAD_ONLY_RE.match(line):  # provenance: exempt, and no break in a block's run
            i += 1
            continue
        km = BLOCK_KIND_RE.match(line)
        if km and BLOCK_SHAPE[km.group(1)].match(line):
            run.append(i)
            kinds.add(km.group(1))
        else:
            flush(False)
            judge(i)
        i += 1
    flush(False)
    return out


def exit_values(section: str) -> list[str]:
    """The value of every `Exit:` line outside a fence that is not exactly `0` (bare or backticked) — a
    non-zero code, `timeout`, or anything else; trailing prose never rescues it."""
    vals: list[str] = []
    for _, line in unfenced_lines(section):
        m = EXIT_ANY_RE.match(line)
        raw = m.group(1).strip() if m else ""
        bt = re.fullmatch(r"`([^`]*)`", raw)
        val = bt.group(1).strip() if bt else raw
        if m and val != "0":
            vals.append(val)
    return vals


def near_miss_headings(body: str) -> list[tuple[int, str]]:
    """Lines (outside fences) that start with `## Verified` but are not exactly that heading."""
    return [(i, line) for i, line in unfenced_lines(body)
            if line.startswith(VERIFIED_HEAD) and line != VERIFIED_HEAD]


def sh(cmd: list[str], env: dict | None = None, timeout: int = 60) -> str:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"FAIL {' '.join(cmd[:3])}… timed out after {timeout}s")
    if p.returncode != 0:
        raise SystemExit(f"FAIL {' '.join(cmd[:3])}…: {p.stderr.strip()[:300]}")
    return p.stdout


def gh_env() -> dict:
    """os.environ plus `github.sandbox_token_prefix` (kit_profile is its one reader); unchanged without an
    env store — same pattern as diagram-plan.py's `gh_env`."""
    if kit_profile is None:
        return dict(os.environ)
    try:
        return kit_profile.gh_env()
    except (SystemExit, Exception):
        return dict(os.environ)


def pr_head(repo: str, n: int) -> str:
    out = sh(["gh", "api", f"repos/{repo}/pulls/{n}", "--jq", ".head.sha"], gh_env())
    return out.strip()[:HEAD_DISPLAY_LEN]


# ── CLI ──────────────────────────────────────────────────────────────────────────────────────
def cmd_run(a: argparse.Namespace) -> int:
    r = run_cmd(a.repo_dir, a.cmd, a.timeout)
    print(render_block(r, a.timeout))
    return 0


def cmd_check(a: argparse.Namespace) -> int:
    try:
        text = fsutil.read_arg(a.file)
    except OSError as e:
        print(f"verified: {e}", file=sys.stderr)
        return 2
    rc = 0
    for lineno, head in near_miss_headings(text):
        print(f"verified: {lineno}: heading {head!r} is not exactly {VERIFIED_HEAD!r}", file=sys.stderr)
        rc = 3
    sec = verified_section(text)
    if sec is None:
        if rc == 0:
            print("verified: ok — no ## Verified section")
        return rc
    start, section = sec
    for lineno, claim in bare_claims(start, section):
        print(f"verified: {lineno}: {claim}", file=sys.stderr)
        rc = 3
    if not a.allow_failed:
        for val in exit_values(section):
            if val != "0":
                print(f"FAILED EXIT {val}")
                rc = 3
    if a.pr:
        repo, n = a.pr[0], int(a.pr[1])
        recorded = None
        for _, line in unfenced_lines(section):
            hm = HEAD_ONLY_RE.match(line)
            if hm and recorded is None:
                recorded = hm.group(1)
            elif not hm and line.startswith("Head:"):
                print(f"verified: unreadable Head line, no stale-head comparison: {line}", file=sys.stderr)
                rc = 3
        if recorded is not None:
            old = recorded[:HEAD_DISPLAY_LEN]
            new = pr_head(repo, n)
            if not new:
                print(f"verified: could not read the PR head of {repo}#{n}; no stale-head comparison", file=sys.stderr)
                return 2
            lo, ln = recorded.lower(), new.lower()  # a 7-char or uppercase sha is the same head: compare by prefix
            if not (ln.startswith(lo) or lo.startswith(ln)):
                print(f"STALE {old} → {new}")
                rc = 3
    if rc == 0:
        print("verified: ok")
    return rc


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)

    r = sub.add_parser("run", help="run the declared verify command and print the ## Verified block")
    r.add_argument("--repo-dir", required=True, help="the worktree the command runs in (on the pushed head)")
    r.add_argument("--cmd", required=True, help="the shell command (verify.repos.<owner/repo>.cmd)")
    r.add_argument("--timeout", type=int, default=300, help="seconds before the command is killed (default 300)")

    c = sub.add_parser("check", help="check a drafted body's ## Verified section")
    c.add_argument("file", help="the PR body file, or - for stdin")
    c.add_argument("--allow-failed", action="store_true",
                   help="let a non-zero or timeout `Exit:` pass (pr-open's draft case: its own verify command failed)")
    c.add_argument("--pr", nargs=2, metavar=("OWNER/REPO", "N"), help="also compare the recorded head with the PR's current one")

    a = ap.parse_args(argv[1:])
    if a.mode == "run":
        return cmd_run(a)
    return cmd_check(a)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
