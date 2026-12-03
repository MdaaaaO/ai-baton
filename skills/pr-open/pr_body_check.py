#!/usr/bin/env python3
"""pr_body_check.py — the one body check `pr-open` runs before `gh pr create` and after every push the session
makes. It prints one block and exits on one contract.

Usage:
  pr_body_check.py <file> [--pr <owner/repo> <n>] [--tracker-kind github|jira|...] [--allow-failed]
                    [--repo <owner/repo>] [--footer <text>]

On a file alone it runs `operator_brief.py check`, `verified.py check` and `length_check.py --surface pr`, plus
two rules of its own: FOOTER (skipped when no session is registered, `kit_profile.py footer` empty; else the last line that is not an HTML comment is the session footer, `session `<name>``)
and CLOSES (a `Closes #<n>` or `Refs #<n>` line, where the tracker is GitHub: `--tracker-kind`, else
`kit_profile.py get tracker.kind`; an absent key, exit 1, means no tracker and no rule). With `--pr` it adds the diagram marker check (`diagram-plan.py --check`), at
least one label on the PR, and `verified.py check --pr` (a recorded `Head:` older than the PR's head prints
`STALE <old> → <new>`).

Output lines: `OK <rule>` or `FIX <rule>: <why>` per rule, then the sub-checks' own lines, then `LENGTH: …`.
The length line and the diagram `LINT:` lines are warnings: they never change the exit code. Every other line
must be clean before the PR goes ready: an operator-brief warning refuses (exit 3), though `operator_brief.py` itself only warns.

`--allow-failed` is for the draft of a PR whose own verify command failed: it lets a non-zero `Exit:` pass, and is refused
with `--pr` (the ready gate never allows a failed run). With `--pr` the `## Verified` section may carry at most one `Head:` line (none: no stale comparison).

Exit codes: 0 ok (a length or lint warning may still print); 3 fix first (a rule or a sub-check refused);
            2 could not check (no file, no `gh`, an unreadable tracker kind, a sub-check that failed to run).
            A refusal (3) wins over a could-not-check (2) when both happen.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = HERE.parent.parent / "context-db" / "bin"
sys.path.insert(0, str(BIN))
sys.path.insert(0, str(HERE))
import verified  # noqa: E402 — the Head line shape and the `## Verified` section
import fsutil  # noqa: E402 — the one `<file | ->` reader

TIMEOUT = 120
HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
FOOTER_RE = re.compile(r"^session `[^`\n]+`$")
CLOSES_RE = re.compile(r"^(?:Closes|Refs)\s+(?:[\w.-]+/[\w.-]+)?#\d+\b")
FENCE_RE = re.compile(r"^\s*([`~]{3,})")


def run(cmd: list[str], stdout_only: bool = False, env: dict | None = None) -> tuple[int, str]:
    """(exit code, stdout + stderr, or stdout alone) of a sub-command; 2 and a message when it cannot run or times out."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, env=env)
    except subprocess.TimeoutExpired:
        return 2, f"{Path(cmd[1]).name if len(cmd) > 1 else cmd[0]} timed out after {TIMEOUT}s"
    except OSError as e:
        return 2, f"{cmd[0]}: {e}"
    return p.returncode, (p.stdout if stdout_only else p.stdout + p.stderr).strip()


def unfenced(text: str) -> list[str]:
    out, fence = [], None
    for line in text.splitlines():
        m = FENCE_RE.match(line)
        if fence is None and m:
            fence = m.group(1)[0] * len(m.group(1))
            continue
        if fence is not None:
            if m and m.group(1).startswith(fence):
                fence = None
            continue
        out.append(line)
    return out


def session_footer(flag: str | None) -> tuple[str | None, str]:
    """(footer, "") — "" when no session is registered (nothing to append, nothing to check) — or (None, why)."""
    if flag is not None:
        return flag.strip(), ""
    rc, out = run([sys.executable, str(BIN / "kit_profile.py"), "footer"], stdout_only=True)
    if rc != 0:
        return None, f"could not read the session footer (exit {rc})"
    return out.strip(), ""


def rule_footer(body: str) -> str | None:
    lines = [l.strip() for l in HTML_COMMENT.sub("", body).splitlines() if l.strip()]
    if not lines:
        return "FOOTER: the body is empty; the last line must be the session footer"
    if not FOOTER_RE.match(lines[-1]):
        shown = lines[-1] if len(lines) and len(lines[-1]) <= 60 else lines[-1][:59] + "…"
        return f"FOOTER: the last line that is not a comment must be the session footer, found: {shown}"
    return None


def rule_closes(body: str) -> str | None:
    for line in unfenced(HTML_COMMENT.sub("", body)):
        if CLOSES_RE.match(line.strip()):
            return None
    return "CLOSES: a GitHub tracker needs a `Closes #<n>` or `Refs #<n>` line"


def head_line_count(body: str) -> int:
    sec = verified.verified_section(body)
    if sec is None:
        return 0
    return sum(1 for _, line in verified.unfenced_lines(sec[1]) if line.startswith("Head:"))


def tracker_kind(flag: str | None) -> tuple[str | None, str]:
    """(kind, "") · ("", "") when the key is absent (the profile reader exits 1: no tracker) · (None, why) on any
    other failure (exit 2: an unreadable store) or an empty --tracker-kind."""
    if flag is not None:
        if not flag.strip():
            return None, "--tracker-kind needs a value"
        return flag.strip().lower(), ""
    rc, out = run([sys.executable, str(BIN / "kit_profile.py"), "get", "tracker.kind"], stdout_only=True)
    if rc == 1:
        return "", ""
    if rc != 0:
        return None, "could not read tracker.kind (exit %d); pass --tracker-kind" % rc
    return (out.strip().splitlines() or [""])[-1].strip().lower(), ""


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n\n", 1)[1])
    ap.add_argument("file", help="the PR body file, or - for stdin")
    ap.add_argument("--pr", nargs=2, metavar=("OWNER/REPO", "N"), help="also check the live PR: diagram marker, labels, Head")
    ap.add_argument("--tracker-kind", help="github or another kind; default is `kit_profile.py get tracker.kind`")
    ap.add_argument("--footer", help="the session footer; default `kit_profile.py footer`; empty means none (the rule is skipped)")
    ap.add_argument("--repo", help="<owner>/<repo> for the length budget before create (with --pr it must match the PR's)")
    ap.add_argument("--allow-failed", action="store_true", help="draft of a PR whose own verify command failed; refused with --pr")
    a = ap.parse_args(argv[1:])
    if a.pr and not re.fullmatch(r"[\w.-]+/[\w.-]+", a.pr[0]):
        print(f"pr_body_check: --pr needs an <owner>/<repo> slug, got {a.pr[0]!r}", file=sys.stderr)
        return 2
    if a.repo is not None and not re.fullmatch(r"[\w.-]+/[\w.-]+", a.repo):
        print(f"pr_body_check: --repo needs an <owner>/<repo> slug, got {a.repo!r}", file=sys.stderr)
        return 2
    if a.pr and a.repo is not None and a.repo != a.pr[0]:
        print(f"pr_body_check: --repo {a.repo!r} differs from the --pr slug {a.pr[0]!r}", file=sys.stderr)
        return 2
    if a.pr and a.allow_failed:
        print("pr_body_check: --allow-failed is refused with --pr: the ready gate never allows a failed run", file=sys.stderr)
        return 2
    if a.pr and not a.pr[1].isdigit():
        print(f"pr_body_check: the PR number must be an integer, got {a.pr[1]!r}", file=sys.stderr)
        return 2
    try:
        body = fsutil.read_arg(a.file)
    except OSError as e:
        print(f"pr_body_check: {e}", file=sys.stderr)
        return 2
    path = a.file
    tmp = None
    if a.file == "-":  # sub-checks read a file; keep the stdin text for them
        import tempfile
        tmp = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
        tmp.write(body)
        tmp.close()
        path = tmp.name
    fix = could_not = False
    out: list[str] = []

    def refuse(line: str) -> None:
        nonlocal fix
        fix = True
        out.append(f"FIX {line}")

    def broke(line: str) -> None:
        nonlocal could_not
        could_not = True
        out.append(f"COULD NOT CHECK {line}")

    try:
        footer, err = session_footer(a.footer)
        if footer is None:
            broke(f"FOOTER: {err}")
        elif not footer:
            out.append("OK FOOTER (no session footer)")
        else:
            msg = rule_footer(body)
            refuse(msg) if msg else out.append("OK FOOTER")

        kind, err = tracker_kind(a.tracker_kind)
        if kind is None:
            broke(f"CLOSES: {err}")
        elif kind == "":
            out.append("OK CLOSES (no tracker)")
        elif kind == "github":
            msg = rule_closes(body)
            refuse(msg) if msg else out.append("OK CLOSES")
        else:
            out.append(f"OK CLOSES (tracker {kind}, no Closes line needed)")

        rc, text = run([sys.executable, str(HERE / "operator_brief.py"), "check", path])
        if rc != 0:
            broke(f"OPERATOR: operator_brief.py exit {rc}: {text}")
        elif "operator: warn" in text:
            refuse("OPERATOR: " + text)
        else:
            out.append("OK OPERATOR")

        vcmd = [sys.executable, str(HERE / "verified.py"), "check", path]
        if a.allow_failed:
            vcmd.append("--allow-failed")
        if a.pr:
            vcmd += ["--pr", a.pr[0], a.pr[1]]
            heads = head_line_count(body)
            if heads > 1:
                refuse(f"HEAD: the ## Verified section carries {heads} `Head:` lines; keep one (none is fine: no stale comparison)")
        rc, text = run(vcmd)
        if rc == 0:
            out.append("OK VERIFIED" + ("" if not text or text == "verified: ok" else f" ({text})"))
        elif rc == 3:
            refuse("VERIFIED: " + text)
        else:
            broke(f"VERIFIED: verified.py exit {rc}: {text}")

        if a.pr:
            repo, n = a.pr
            rc, text = run([sys.executable, str(HERE / "diagram-plan.py"), "--pr", repo, n, "--check"])
            if rc == 0:
                out.append("OK DIAGRAMS " + text.splitlines()[0] if text else "OK DIAGRAMS")
                out.extend(l for l in text.splitlines()[1:] if l.startswith("LINT:"))
            elif rc == 3:
                refuse("DIAGRAMS: " + text)
            else:
                broke(f"DIAGRAMS: diagram-plan.py exit {rc}: {text}")

            rc, text = run(["gh", "api", f"repos/{repo}/pulls/{n}", "--jq", "[.labels[].name] | length"], env=verified.gh_env())
            if rc != 0 or not text.strip().isdigit():
                broke(f"LABELS: gh exit {rc}: {text[:200]}")
            elif int(text.strip()) < 1:
                refuse("LABELS: the PR has no label; a PR without labels is not open")
            else:
                out.append(f"OK LABELS ({text.strip()})")

        rc, text = run([sys.executable, str(BIN / "length_check.py"), path, "--surface", "pr"]
                       + (["--repo", a.pr[0] if a.pr else a.repo] if (a.pr or a.repo) else []))
        if rc != 0:
            broke(f"LENGTH: length_check.py exit {rc}: {text}")
        else:
            out.append(text)
    finally:
        if tmp is not None:
            Path(tmp.name).unlink(missing_ok=True)

    print("\n".join(out))
    return 3 if fix else 2 if could_not else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
