#!/usr/bin/env python3
"""done_when.py — a ticket's `## Done when` block as stable, checkable criteria, and which of them a PR body covers.

`ticket-open` writes the block, `ticket-pickup` probes it, the worker brief quotes it, `pr-open` proves each
criterion or names the gap, `ticket-close` delivers per id. One grammar, one line per criterion, under a
`## Done when` heading:

  - [ ] DW-<n> <criterion> · check: <command | test | observation>

`DW-<n>` is stable for the ticket's life (a later criterion takes the next number, never a reused one). The
check is a command when it is exactly one backticked span (`` `make test` ``), else a test or an observation a
person confirms — only a command is runnable.

Usage:
  done_when.py parse <ticket-file | ->
      One line per criterion: `DW-<n>`, `command` or `manual`, the check (a command is printed without its
      backticks), the criterion — tab-separated. Reads every `## Done when` section in the text (pass the body,
      then the comments, oldest first). A command check that diffs against a branch ref or `HEAD`
      instead of a pinned commit is named on stderr (`DW-<n> diffs against <ref>`); the exit code is unchanged.
  done_when.py coverage --ticket <ticket-file | -> --body <pr-body-file | -> [--key <key>]
      Prints exactly `DONE WHEN: covered` or `DONE WHEN: gap DW-<n>[, DW-<n>…]`. An id is covered when
        - a line in the body's `## Verified` section reads `DW-<n>[, DW-<m>…] · <evidence>` and the evidence
          is one of evidence_check.py's shapes (a `cmd` → `output`, a URL, a #<n> or commit reference), or
        - a line in its `## One honest limit` section reads `DW-<n>[, DW-<m>…] · <why it is not verified>`
          (covered with a limit: stated, not proven — each such id is also named on stderr).
      Anything else, including a Verified line whose evidence is bare, leaves the id in the gap. An id the body
      cites that the ticket never defined is named on stderr and changes nothing.
      A PR that closes several tickets whose ids collide qualifies each line with the ticket's key as the body
      writes it, `DW-<n>[, DW-<m>…] (<key>) · …` (`DW-1 (#654) · …` beside `DW-1 (#650) · …`), and runs
      coverage once per ticket with `--key <key>`: a line qualified with another key is ignored, an unqualified
      line counts as it always did. Without `--key` every line counts, qualified or not (the keys the body uses
      are then named on stderr). The qualifier sits before the ` · `, so it is never read as evidence.
  done_when.py probe (--issue <owner/repo>#<n> | --ticket <ticket-file | ->) --repo-dir <dir> [--timeout <s>]
                     [--skip DW-<n>]…
      Runs each command check in <dir> (shell, default 120 s timeout) and prints one line per id:
      `DW-<n> passing`, `DW-<n> failing (exit <code>)`, `DW-<n> timeout` or `DW-<n> manual`. A `--skip`
      id is not run and prints `DW-<n> skipped`: the verifier leaves out the CI-command id whose evidence is
      the hosted run (`ci_evidence.py check`). Only an id whose check is exactly the repo's CI command (config
      `swarm.ci_command`, default `make -C context-db ci`) may be skipped; any other id, an id the ticket does not
      define, or a `swarm.ci_command` that is not a non-empty string is refused (exit 2). It runs the
      ticket's text as a shell command, so who wrote that text decides whether it may run. `--issue` reads the
      GitHub issue itself (its body, never a comment) and refuses it (exit 2, one line, nothing run) unless
      GitHub gives its author as OWNER of the repository, or as MEMBER or COLLABORATOR with write access to it. `--ticket` cannot tell who
      wrote a file: the caller answers for it and passes only the body of a ticket the user or a collaborator
      wrote — never comments, which anyone can post; a file holding more than one `## Done when` section is
      refused (exit 2). A timeout kills the check's whole process group.
  done_when.py close --ticket <ticket-file | -> --comment <file | -> [--key <key>]
      Checks a close comment against the ticket's ids. Under `**Delivered**` (the whole comment when it has no
      such line) every `DW-<n>` of the ticket is named by a line `DW-<n>[, DW-<m>…] [(<key>)] · <evidence>` —
      one id, several ids, or an id with its key, with an optional `- [x]` box — where the evidence is
      `not delivered — <why>` (an em dash, an en dash or a hyphen) or a pointer evidence_check.py accepts (`delivered in #<n>`, a URL, a commit, a
      `cmd` → `output`); a bare word after ` · ` is no evidence. Lines in a ``` or ~~~ fence are skipped. With `--key` a line
      qualified with another ticket's key is ignored, as `coverage --key` does. Prints `CLOSE: ok`, or exit 3 with `CLOSE: missing DW-<n>…` and one line per
      `DW-<n>` line that carries no evidence after its ` · `. Exit 1: the ticket has no `DW-<n>` ids, so the
      gate does not apply; exit 2: a bad call, an unreadable file or a malformed block.

Exit codes: 0 ok (`coverage`: covered); 1 the ticket has no `DW-<n>` criteria (it predates the ids, including a
`## Done when` block of plain checkboxes); 2 bad usage, an unreadable file or issue, or a block that uses ids but is
malformed (a `DW-<n>` line with no `· check:`, a plain checkbox beside id lines, a repeated id), or `probe` on a
file with more than one `## Done when` section or on an issue of another author; 3 (`coverage` only) a gap, or (`close`) an id the comment skips or a line with no evidence. Stdlib only.
"""
from __future__ import annotations
import argparse
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import evidence_check as ec  # noqa: E402 — the one place the evidence-shape rules live
import fsutil  # noqa: E402 — the one `<file | ->` reader
import kit_profile as profile  # noqa: E402 — `swarm.ci_command`, the one id `--skip` may leave out

DONE_WHEN_HEAD = "## Done when"
VERIFIED_HEAD = "## Verified"
LIMIT_HEAD = "## One honest limit"
FOOTER_RE = re.compile(r"^session `")  # a PR body's mandatory last line ends the section above it
FENCE_RE = re.compile(r"^(`{3,})")
# A tracker round trip can escape the brackets (`* \[ \] DW-3 …`); both spellings read the same.
BOX = r"\\?\[[ xX]\\?\]"
BOX_RE = re.compile(rf"^\s*[-*]\s*{BOX}")
DW_BOX_RE = re.compile(rf"^\s*[-*]\s*{BOX}\s+DW-\d+\b")
# `- [ ] DW-3 <criterion> · check: <check>` — the criterion may hold ` · ` itself; the LAST `· check:` splits.
CRITERION_RE = re.compile(
    rf"^\s*[-*]\s*{BOX}\s+DW-(?P<n>\d+)\s+(?P<crit>\S.*?)\s+·\s+check:\s*(?P<check>\S.*?)\s*$"
)
COMMAND_RE = re.compile(r"^`(?P<cmd>[^`]+)`$")
# `[- ]DW-1[, DW-2…] [(<key>)] · <tail>` — a covering line in `## Verified` / `## One honest limit`; the optional
# `(<key>)` names the ticket the line proves when one PR closes several whose ids collide (`DW-1 (#654) · …`).
IDS_LINE_RE = re.compile(
    r"^(?:[-*]\s+)?(?P<ids>DW-\d+(?:\s*,\s*DW-\d+)*)(?:\s+\((?P<key>[^()\s]+)\))?\s+·\s+(?P<tail>\S.*)$"
)
ID_RE = re.compile(r"DW-\d+")
DEFAULT_CI_COMMAND = "make -C context-db ci"  # swarm.ci_command's default, as in environment-template/config.json
DEFAULT_PROBE_TIMEOUT = 120
ISSUE_REF_RE = re.compile(r"^(?P<repo>[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*)#(?P<n>[1-9][0-9]*)$")
# Whose checks are run: the repository's owner, and a member or collaborator who may write to it. GitHub's
# `author_association` alone does not say that: MEMBER is anyone in the owning organization, COLLABORATOR also read-only.
TRUSTED_AUTHORS = ("OWNER", "MEMBER", "COLLABORATOR")
WRITE_PERMISSIONS = ("admin", "write")
GH_TIMEOUT = 60
# A `git diff` operand that names a moving ref (HEAD, a remote branch, a default-branch name) — an "unchanged" check
# against one passes before the work and again at the merge commit, whatever the change did (#749).
MOVING_REF_RE = re.compile(r"^(?:HEAD(?:[~^@]\S*)?|(?:refs/\S+|origin/\S+|upstream/\S+)|main|master|develop|trunk)$")


class Criterion:
    __slots__ = ("id", "text", "check", "command")

    def __init__(self, n: int, text: str, check: str):
        self.id = f"DW-{n}"
        self.text = text
        self.check = check
        m = COMMAND_RE.match(check)
        self.command = m.group("cmd").strip() if m else None


def moving_ref(command: str | None) -> str | None:
    """The first moving ref a `git diff` command compares against (a branch or `HEAD`, not a pinned commit), else None.
    Only the revision operands are read: the scan ends at the `--` before the paths and at the end of that command."""
    if not command or not re.search(r"\bgit\b.*\bdiff\b", command):
        return None
    for tok in re.split(r"[;&|]", command.split("diff", 1)[1], maxsplit=1)[0].split():
        if tok == "--":
            break
        for part in re.split(r"\.{2,3}", tok.strip("'\"")):
            if MOVING_REF_RE.match(part):
                return part
    return None


# ── sections ─────────────────────────────────────────────────────────────────────────────────
def sections(text: str, heading: str, pr_body: bool = False) -> list[list[tuple[int, str]]]:
    """Every section headed by exactly `heading`, as its (1-based line no, line) pairs outside code fences. A
    section ends at the next `## ` heading or the end of the text — and, in a PR body (`pr_body`), at the footer
    line (`session `<name>``) or an HTML comment line too; a fenced block inside it is skipped whole, so command
    output never reads as a line."""
    out: list[list[tuple[int, str]]] = []
    cur: list[tuple[int, str]] | None = None
    fence = 0
    for i, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if fence:
            if re.fullmatch(rf"`{{{fence},}}", stripped):
                fence = 0
            continue
        m = FENCE_RE.match(stripped)
        if m:
            fence = len(m.group(1))
            continue
        if stripped == heading:
            cur = []
            out.append(cur)
            continue
        if cur is not None and (line.startswith("## ") or (pr_body and (stripped.startswith("<!--") or FOOTER_RE.match(stripped)))):
            cur = None
            continue
        if cur is not None and stripped:
            cur.append((i, line))
    return out


# ── parse ────────────────────────────────────────────────────────────────────────────────────
def parse_ticket(text: str) -> tuple[list[Criterion], list[str]]:
    """(the criteria in file order, the problems). A problem is a checkbox line in a `## Done when` section that
    is not criterion-shaped, or an id defined twice; a section with no checkbox line adds nothing. A text whose
    checkbox lines carry no `DW-<n>` id at all is a block that predates the ids: no criteria, no problems."""
    if not any(DW_BOX_RE.match(line) for sec in sections(text, DONE_WHEN_HEAD) for _, line in sec):
        return [], []
    crits: list[Criterion] = []
    problems: list[str] = []
    seen: set[str] = set()
    for sec in sections(text, DONE_WHEN_HEAD):
        for lineno, line in sec:
            if not BOX_RE.match(line):
                continue
            m = CRITERION_RE.match(line)
            if m is None:
                problems.append(f"{lineno}: not `- [ ] DW-<n> <criterion> · check: <check>`: {line.strip()[:80]}")
                continue
            c = Criterion(int(m.group("n")), m.group("crit"), m.group("check"))
            if c.id in seen:
                problems.append(f"{lineno}: {c.id} is defined twice")
                continue
            seen.add(c.id)
            crits.append(c)
    return crits, problems


# ── coverage ─────────────────────────────────────────────────────────────────────────────────
def ids_in(section_lines: list[tuple[int, str]], needs_evidence: bool, key: str | None = None) -> set[str]:
    """The ids the section's covering lines name. In `## Verified` the line must carry an evidence item
    (`needs_evidence`); in `## One honest limit` any non-empty reason after ` · ` does. With `key`, a line
    qualified with another ticket's key (`DW-1 (#650) · …` when `key` is `#654`) is not this ticket's and is
    skipped; an unqualified line always counts. The evidence is read after the ` · ` only, so the qualifier's
    `#654` never passes as a reference."""
    found: set[str] = set()
    for _, line in section_lines:
        m = IDS_LINE_RE.match(line.strip())
        if m is None:
            continue
        if key is not None and m.group("key") not in (None, key):
            continue
        if needs_evidence and not ec.has_evidence(line.strip().lstrip("-* ").strip()):
            continue
        found.update(ID_RE.findall(m.group("ids")))
    return found


def keys_in(body: str) -> list[str]:
    """Every ticket key the body's covering lines are qualified with, in first-seen order."""
    keys: list[str] = []
    for head in (VERIFIED_HEAD, LIMIT_HEAD):
        for sec in sections(body, head, pr_body=True):
            for _, line in sec:
                m = IDS_LINE_RE.match(line.strip())
                if m and m.group("key") and m.group("key") not in keys:
                    keys.append(m.group("key"))
    return keys


def coverage(crits: list[Criterion], body: str, key: str | None = None
             ) -> tuple[list[str], list[str], list[str]]:
    """(gap ids, ids covered only by a limit line, ids the body cites that the ticket never defined). `key` is
    this ticket's key as the body writes it; lines qualified with another key are left out of all three."""
    proven: set[str] = set()
    for sec in sections(body, VERIFIED_HEAD, pr_body=True):
        proven |= ids_in(sec, needs_evidence=True, key=key)
    limited: set[str] = set()
    for sec in sections(body, LIMIT_HEAD, pr_body=True):
        limited |= ids_in(sec, needs_evidence=False, key=key)
    defined = [c.id for c in crits]
    gap = [i for i in defined if i not in proven and i not in limited]
    with_limit = [i for i in defined if i not in proven and i in limited]
    unknown = sorted((proven | limited) - set(defined), key=lambda s: int(s[3:]))
    return gap, with_limit, unknown


# ── close ────────────────────────────────────────────────────────────────────────────────────
DELIVERED_RE = re.compile(r"^\s*\*\*Delivered\*\*")
DW_LINE_RE = re.compile(rf"^(?:[-*]\s+)?(?:{BOX}\s+)?DW-\d+\b")
LEAD_RE = re.compile(rf"^(?:[-*]\s+)?(?:{BOX}\s+)?")
NOT_DELIVERED_RE = re.compile(r"^not delivered\s+[—–-]\s+\S")


def _unfenced(text: str) -> list[str]:
    out: list[str] = []
    fence = ""
    for line in text.splitlines():
        stripped = line.strip()
        m = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence:
            if re.fullmatch(rf"{re.escape(fence[0])}{{{len(fence)},}}", stripped):
                fence = ""
            continue
        if m:
            fence = m.group(1)
            continue
        out.append(line)
    return out


def close_check(crits: list[Criterion], comment: str, key: str | None = None
                ) -> tuple[list[str], list[str], list[str]]:
    """(ids no line names, DW lines with no evidence, ids named that the ticket never defined). Fenced lines
    are skipped; with `key`, a line qualified with another ticket's key is not this ticket's."""
    lines = _unfenced(comment)
    for i, line in enumerate(lines):
        if DELIVERED_RE.match(line):
            lines = lines[i + 1:]
            break
    named: set[str] = set()
    bad: list[str] = []
    for line in lines:
        t = line.strip()
        if not DW_LINE_RE.match(t):
            continue
        t = LEAD_RE.sub("", t, count=1)
        m = IDS_LINE_RE.match(t)
        if m is not None and key is not None and m.group("key") not in (None, key):
            continue
        if m is None or not (NOT_DELIVERED_RE.match(m.group("tail")) or ec.has_evidence(t)):
            bad.append(t[:80])
            continue
        named.update(ID_RE.findall(m.group("ids")))
    defined = [c.id for c in crits]
    missing = [i for i in defined if i not in named]
    unknown = sorted(named - set(defined), key=lambda x: int(x[3:]))
    return missing, bad, unknown


# ── probe ────────────────────────────────────────────────────────────────────────────────────
class Refused(Exception):
    """Nothing is run: the reason is one stderr line, exit 2."""


def issue_body(ref: str) -> str:
    """The body of the GitHub issue `<owner>/<repo>#<n>`, for a caller that runs its checks: one `gh api` call gives the
    text and its author's association together; an author who is not the owner needs write access too (a second call),
    and any other author is refused."""
    m = ISSUE_REF_RE.match(ref)
    if m is None:
        raise Refused(f"--issue takes <owner>/<repo>#<n>, not {ref!r}")
    try:
        p = subprocess.run(["gh", "api", f"repos/{m['repo']}/issues/{m['n']}"], env=profile.gh_env(),
                           capture_output=True, text=True, timeout=GH_TIMEOUT)
        issue = json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise Refused(f"cannot read {ref}: {type(e).__name__}") from None
    if not isinstance(issue, dict):
        raise Refused(f"cannot read {ref}: {(p.stderr.strip().splitlines() or [f'gh exit {p.returncode}'])[0]}")
    who = issue.get("author_association")
    if who not in TRUSTED_AUTHORS:
        raise Refused(f"{ref} is not probed: its author is {who or 'unknown'} there, not {', '.join(TRUSTED_AUTHORS[:-1])} or "
                      f"{TRUSTED_AUTHORS[-1]}, so none of its checks is run — report every id manual")
    if who != "OWNER":
        login = (issue.get("user") or {}).get("login") if isinstance(issue.get("user"), dict) else None
        may, read = None, False
        if isinstance(login, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*(\[bot\])?", login):
            try:
                p = subprocess.run(["gh", "api", f"repos/{m['repo']}/collaborators/{login}/permission"], env=profile.gh_env(),
                                   capture_output=True, text=True, timeout=GH_TIMEOUT)
                read = p.returncode == 0
                may = json.loads(p.stdout).get("permission") if read else None
            except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
                may, read = None, False
        if may not in WRITE_PERMISSIONS:
            why = f"without write access ({may or 'none'})" if read else "and their permission could not be read"
            raise Refused(f"{ref} is not probed: its author is {who} there {why}, so none of its checks is run — "
                          "report every id manual")
    return str(issue.get("body") or "")


def probe(c: Criterion, repo_dir: str, timeout: int) -> str:
    """One line for `c`. A command runs in its own session so a timeout can kill the whole process group — the
    children of a compound check (`a && sleep 60`) die with the shell, not after it."""
    if c.command is None:
        return f"{c.id} manual"
    proc = subprocess.Popen(c.command, shell=True, cwd=repo_dir, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        return f"{c.id} timeout"
    return f"{c.id} passing" if rc == 0 else f"{c.id} failing (exit {rc})"


# ── CLI ──────────────────────────────────────────────────────────────────────────────────────
def load_ticket(text: str, body_only: bool = False) -> tuple[list[Criterion] | None, int]:
    """(criteria, 0), or (None, the exit code) after printing why: 1 no criteria, 2 a malformed block. With
    `body_only`, a text holding more than one `## Done when` section is refused (2): a second section means
    comments were concatenated onto the body, and a comment is anyone's text."""
    if body_only and len(sections(text, DONE_WHEN_HEAD)) > 1:
        print("done_when: probe runs the issue body only — this file holds more than one `## Done when` section "
              "(comments concatenated?)", file=sys.stderr)
        return None, 2
    crits, problems = parse_ticket(text)
    if problems:
        for p in problems:
            print(f"done_when: {p}", file=sys.stderr)
        return None, 2
    if not crits:
        print("done_when: no DW-<n> criteria in the ticket", file=sys.stderr)
        return None, 1
    return crits, 0


def _main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_parse = sub.add_parser("parse", help="list the ticket's criteria")
    p_parse.add_argument("file", help="the ticket text, or - for stdin")
    p_cov = sub.add_parser("coverage", help="which criteria a PR body covers")
    p_cov.add_argument("--ticket", required=True, help="the ticket text, or - for stdin")
    p_cov.add_argument("--body", required=True, help="the PR body file, or - for stdin")
    p_cov.add_argument("--key", help="this ticket's key as the body writes it (#654, KEY-123): a line qualified "
                       "`DW-<n> (<other key>) · …` is then ignored; without it every line counts")
    p_close = sub.add_parser("close", help="check a close comment names every id with evidence (exit 0 ok · 1 the ticket has no DW ids, the gate does not apply · 2 bad call or unreadable file · 3 an id skipped or a line without evidence)")
    p_close.add_argument("--ticket", required=True, help="the ticket text, or - for stdin")
    p_close.add_argument("--comment", required=True, help="the close comment file, or - for stdin")
    p_close.add_argument("--key", help="this ticket's key as the comment writes it: a line qualified with "
                         "another key is ignored")
    p_probe = sub.add_parser("probe", help="run each command check and report passing/failing")
    src = p_probe.add_mutually_exclusive_group(required=True)
    src.add_argument("--issue", metavar="<owner/repo>#<n>", help="read this GitHub issue's body; refused unless its author "
                     "is OWNER, MEMBER or COLLABORATOR there")
    src.add_argument("--ticket", help="the BODY of a ticket the user or a collaborator wrote, or - for stdin: its checks run "
                     "as shell commands and a file does not say who wrote it (never comments — they are anyone's text)")
    p_probe.add_argument("--repo-dir", required=True, help="the checkout the commands run in")
    p_probe.add_argument("--timeout", type=int, default=DEFAULT_PROBE_TIMEOUT, help="seconds per command")
    p_probe.add_argument("--skip", action="append", default=[], metavar="DW-<n>",
                         help="leave this id out (printed `DW-<n> skipped`, never run); repeatable")
    a = ap.parse_args(argv)

    if a.cmd == "probe" and a.issue:
        text = issue_body(a.issue)
    else:
        text = fsutil.read_arg(a.file if a.cmd == "parse" else a.ticket)
    crits, rc = load_ticket(text, body_only=a.cmd == "probe")
    if crits is None:
        return rc
    if a.cmd == "parse":
        for c in crits:
            ref = moving_ref(c.command)
            if ref:
                print(f"done_when: {c.id} diffs against {ref}, a moving ref — pin the base commit so the check can "
                      "still fail after the merge", file=sys.stderr)
            print(f"{c.id}\t{'command' if c.command else 'manual'}\t{c.command or c.check}\t{c.text}")
        return 0
    if a.cmd == "probe":
        if a.skip:
            ci_command = profile.get("swarm.ci_command", DEFAULT_CI_COMMAND)
            if ci_command is None:
                ci_command = DEFAULT_CI_COMMAND
            if not isinstance(ci_command, str) or not ci_command.strip():
                print(f"done_when: swarm.ci_command must be a non-empty command, got {ci_command!r}", file=sys.stderr)
                return 2
            by_id = {c.id: c for c in crits}
            for i in a.skip:
                if i not in by_id:
                    print(f"done_when: --skip names {i}, which the ticket does not define", file=sys.stderr)
                    return 2
                if (by_id[i].command or "").strip() != ci_command.strip():
                    print(f"done_when: --skip {i} refused — only the CI-command id (check `{ci_command}`, "
                          "swarm.ci_command) may be left out; its check is not that command", file=sys.stderr)
                    return 2
        for c in crits:
            print(f"{c.id} skipped" if c.id in a.skip else probe(c, a.repo_dir, a.timeout))
        return 0
    if a.cmd == "close":
        missing, bad, unknown = close_check(crits, fsutil.read_arg(a.comment), a.key)
        for i in unknown:
            print(f"done_when: {i} is named but the ticket defines no such criterion", file=sys.stderr)
        for line in bad:
            print(f"CLOSE: no evidence: {line}")
        if missing:
            print(f"CLOSE: missing {', '.join(missing)}")
        if missing or bad:
            return 3
        print("CLOSE: ok")
        return 0
    body = fsutil.read_arg(a.body)
    gap, with_limit, unknown = coverage(crits, body, a.key)
    if a.key is None:
        keys = keys_in(body)
        if keys:
            print(f"done_when: the body qualifies lines with {', '.join(keys)} — every line counted; pass --key "
                  "<key> for one ticket's", file=sys.stderr)
    for i in with_limit:
        print(f"done_when: {i} is covered by a limit line, not proven", file=sys.stderr)
    for i in unknown:
        print(f"done_when: {i} is cited but the ticket defines no such criterion", file=sys.stderr)
    if gap:
        print(f"DONE WHEN: gap {', '.join(gap)}")
        return 3
    print("DONE WHEN: covered")
    return 0


def main(argv: list[str]) -> int:
    try:
        return _main(argv)
    except (OSError, Refused) as e:
        print(f"done_when: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
