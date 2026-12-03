#!/usr/bin/env python3
"""ci_evidence.py — the hosted CI run as gate evidence, and whether a moved head only merged its base.

A swarm ticket used to re-run the repo's CI command on one machine at every read. The hosted workflow runs the same
gates on every push to a PR; this tool reads its result at one exact commit, and tells a head that only took
conflict-free merges of the base from one that changed anything else (docs/swarm.md § Hosted CI as evidence).

Usage:
  ci_evidence.py check --repo <owner/repo> --sha <full sha> [--workflow <name>] [--event <event>]
      Asks `gh run list` for the runs of the workflow (`--workflow`, else config `swarm.ci_workflow`, default `ci`)
      at exactly that commit, with `--event` only those of that trigger (`pull_request` on a PR head, `push` on the
      default branch), and prints one line. Every run at the sha counts, never the newest alone:
        `CI: failed <workflow> run <id> at <sha> (<conclusion>)`        exit 1 — any run concluded otherwise than
                                                                         success, cancelled, skipped, stale, neutral
        `CI: pending <workflow> run <id> at <sha> (<status>)`           exit 3 — else any run not completed
        `CI: pass <workflow> run <id> at <sha> (event <e>, branch <b>)` exit 0 — else at least one success
        `CI: no run of <workflow> at <sha>[ that counts (<n> <conclusion>…)]`
                                                                         exit 4 — none, or only cancelled, skipped,
                                                                         stale or neutral runs (no evidence either way)
        `CI: other sha — run <id> of <workflow> is at <sha'>, not <sha>` exit 5 — gh answered with another commit
        `CI: not available — <why>`                                     exit 6 — no gh, or no such workflow here
        `CI: error — <why>`                                             exit 7 — gh failed otherwise, or bad JSON,
                                                                         or the run list came back cut at 100
      The sha must be the full 40 (or 64) hex characters: a short one is refused (exit 2), never matched by prefix.
      What each exit makes the caller do is docs/swarm.md § Hosted CI as evidence.
  ci_evidence.py merge-only --repo-dir <clone> --from <read sha> --to <head> --base <ref>
      Whether <head> differs from the already read <from> only by conflict-free merges of <base>: every commit on
      the first-parent chain from <from> (exclusive) to <head> is a two-parent merge whose second parent is in
      <base> and whose tree equals git's own merge of its parents (`git merge-tree --write-tree`, git 2.38 or later).
        `MERGE-ONLY: yes — <n> merge(s) of <base> from <from7> to <to7>`  exit 0 (n is 0 when the two are equal)
        `MERGE-ONLY: no — <commit7> <why>`                                  exit 1 — a hand edit, a conflict, a
                                                                             non-merge or octopus commit, a merge of
                                                                             another branch, or <from> off the chain
        `MERGE-ONLY: error — <why>`                                         exit 7 — git older than 2.38, no git,
                                                                             or a git call that failed
      A --repo-dir that is no directory or no git repository, and a ref that does not resolve to a commit: exit 2.

Exit 2: bad usage or a bad value (a short sha, a --repo that is not owner/repo, an empty workflow or event name, a
`swarm.ci_workflow` that is not a non-empty string, a --repo-dir or ref as above). Stdlib only; `gh` and `git` are
the only programs it runs.
"""
from __future__ import annotations
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kit_profile as profile  # noqa: E402  — same dir

DEFAULT_WORKFLOW = "ci"
FULL_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
WORKFLOW_NAME = re.compile(r"^\S(?:.*\S)?$")
NO_EVIDENCE = {"cancelled", "skipped", "stale", "neutral"}
MIN_GIT = (2, 38)
NOT_FOUND = ("could not find any workflows", "workflow not found", "http 404")
EXIT_PASS, EXIT_FAILED, EXIT_USAGE, EXIT_PENDING, EXIT_NONE, EXIT_OTHER, EXIT_NA, EXIT_ERROR = 0, 1, 2, 3, 4, 5, 6, 7


class UsageError(Exception):
    """A bad value: printed on stderr, exit 2."""


def workflow_name(flag: str | None) -> str:
    """The flag when given, else `swarm.ci_workflow`, else `ci`; an empty or non-string value is refused."""
    if flag is not None:
        value, origin = flag, "--workflow"
    else:
        value, origin = profile.get("swarm.ci_workflow", DEFAULT_WORKFLOW), "swarm.ci_workflow"
        if value is None:
            return DEFAULT_WORKFLOW
    if not isinstance(value, str) or not WORKFLOW_NAME.match(value):
        raise UsageError(f"{origin} must be a non-empty workflow name, got {value!r}")
    return value


def full_sha(sha: str) -> str:
    s = sha.strip().lower()
    if not FULL_SHA.match(s):
        raise UsageError(f"--sha must be a full commit sha (40 or 64 hex characters), got {sha!r}: a short one "
                         "could name more than one commit")
    return s


# ── check ────────────────────────────────────────────────────────────────────────────────────
RUN_LIMIT = 100


def check(repo: str, sha: str, workflow: str, event: str | None = None) -> tuple[int, str]:
    cmd = ["gh", "run", "list", "-R", repo, "--workflow", workflow, "--commit", sha, "--limit", str(RUN_LIMIT),
           "--json", "databaseId,status,conclusion,headSha,createdAt,event,headBranch"]
    if event:
        cmd += ["--event", event]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        return EXIT_NA, "CI: not available — no gh on PATH"
    except subprocess.TimeoutExpired:
        return EXIT_ERROR, "CI: error — gh run list did not answer in 120 s"
    if p.returncode != 0:
        why = (p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[0]
        if any(m in why.lower() for m in NOT_FOUND):
            return EXIT_NA, f"CI: not available — no workflow {workflow!r} in {repo} ({why})"
        return EXIT_ERROR, f"CI: error — gh exit {p.returncode}: {why}"
    try:
        runs = json.loads(p.stdout or "[]")
        if not isinstance(runs, list) or not all(isinstance(r, dict) for r in runs):
            raise ValueError("not a list of runs")
    except ValueError as e:
        return EXIT_ERROR, f"CI: error — gh printed no run list ({e})"
    if len(runs) >= RUN_LIMIT:
        return EXIT_ERROR, f"CI: error — run list truncated at {RUN_LIMIT}"
    if event:
        runs = [r for r in runs if r.get("event") == event]
    if not runs:
        return EXIT_NONE, f"CI: no run of {workflow} at {sha}"
    here = [r for r in runs if str(r.get("headSha", "")).lower() == sha]
    if not here:
        r = runs[0]
        return EXIT_OTHER, f"CI: other sha — run {r.get('databaseId')} of {workflow} is at {r.get('headSha')}, not {sha}"
    here.sort(key=lambda r: str(r.get("createdAt", "")), reverse=True)  # newest first: the line names the newest

    def concl(r: dict) -> str:
        return str(r.get("conclusion") or "")

    done = [r for r in here if r.get("status") == "completed"]
    failed = [r for r in done if concl(r) != "success" and concl(r) not in NO_EVIDENCE]
    if failed:
        r = failed[0]
        return EXIT_FAILED, f"CI: failed {workflow} run {r.get('databaseId')} at {sha} ({concl(r) or 'no conclusion'})"
    open_ = [r for r in here if r.get("status") != "completed"]
    if open_:
        r = open_[0]
        return EXIT_PENDING, f"CI: pending {workflow} run {r.get('databaseId')} at {sha} ({r.get('status') or 'no status'})"
    passed = [r for r in done if concl(r) == "success"]
    if passed:
        r = passed[0]
        return EXIT_PASS, (f"CI: pass {workflow} run {r.get('databaseId')} at {sha} "
                           f"(event {r.get('event') or '?'}, branch {r.get('headBranch') or '?'})")
    counts: dict[str, int] = {}
    for r in done:
        counts[concl(r)] = counts.get(concl(r), 0) + 1
    seen = ", ".join(f"{n} {c}" for c, n in sorted(counts.items()))
    return EXIT_NONE, f"CI: no run of {workflow} at {sha} that counts ({seen})"


# ── merge-only ───────────────────────────────────────────────────────────────────────────────
class GitError(Exception):
    pass


def git(repo_dir: str, *args: str, ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
    try:
        p = subprocess.run(["git", "-C", repo_dir, *args], capture_output=True, text=True)
    except FileNotFoundError as e:
        raise GitError("no git on PATH") from e
    if p.returncode not in ok:
        why = (p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[0]
        raise GitError(f"git {args[0]} exit {p.returncode}: {why}")
    return p


def resolve(repo_dir: str, ref: str, flag: str) -> str:
    p = git(repo_dir, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", ok=(0, 1, 128))
    if p.returncode != 0 or not p.stdout.strip():
        raise UsageError(f"{flag} {ref!r} is not a commit in {repo_dir}")
    return p.stdout.strip()


def git_version() -> tuple[int, int]:
    m = re.search(r"(\d+)\.(\d+)", git(".", "version").stdout)
    if not m:
        raise GitError("git version printed no version")
    return int(m.group(1)), int(m.group(2))


def merge_only(repo_dir: str, frm: str, to: str, base: str) -> tuple[int, str]:
    if git(repo_dir, "rev-parse", "--git-dir", ok=(0, 128)).returncode != 0:
        raise UsageError(f"--repo-dir {repo_dir!r} is not a git repository")
    have = git_version()
    if have < MIN_GIT:
        raise GitError(f"git {have[0]}.{have[1]} is older than {MIN_GIT[0]}.{MIN_GIT[1]}: no `merge-tree --write-tree`")
    a, b, base_sha = resolve(repo_dir, frm, "--from"), resolve(repo_dir, to, "--to"), resolve(repo_dir, base, "--base")
    if a == b:
        return EXIT_PASS, f"MERGE-ONLY: yes — 0 merges of {base} from {a[:7]} to {b[:7]}"
    chain = git(repo_dir, "rev-list", "--first-parent", "--parents", f"{a}..{b}").stdout.split("\n")
    rows = [line.split() for line in chain if line.strip()]
    if not rows or rows[-1][1:2] != [a]:
        return EXIT_FAILED, f"MERGE-ONLY: no — {a[:7]} is not on the first-parent chain of {b[:7]}"
    for commit, *parents in rows:
        c7 = commit[:7]
        if len(parents) != 2:
            kind = "not a merge" if len(parents) < 2 else f"a merge of {len(parents)} parents"
            return EXIT_FAILED, f"MERGE-ONLY: no — {c7} is {kind}"
        if git(repo_dir, "merge-base", "--is-ancestor", parents[1], base_sha, ok=(0, 1)).returncode != 0:
            return EXIT_FAILED, f"MERGE-ONLY: no — {c7} merges {parents[1][:7]}, which is not in {base}"
        mt = git(repo_dir, "merge-tree", "--write-tree", parents[0], parents[1], ok=(0, 1))
        if mt.returncode == 1:
            return EXIT_FAILED, f"MERGE-ONLY: no — {c7} resolves a conflict by hand"
        merged = (mt.stdout.split() or [""])[0]
        tree = git(repo_dir, "rev-parse", f"{commit}^{{tree}}").stdout.strip()
        if merged != tree:
            return EXIT_FAILED, f"MERGE-ONLY: no — {c7} differs from git's own merge of its parents (a hand edit)"
    n = len(rows)
    return EXIT_PASS, f"MERGE-ONLY: yes — {n} merge{'s' if n != 1 else ''} of {base} from {a[:7]} to {b[:7]}"


# ── CLI ──────────────────────────────────────────────────────────────────────────────────────
def _main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_check = sub.add_parser("check", help="did the hosted CI workflow pass at exactly this commit "
                             "(exit 0 pass · 1 failed · 2 bad call · 3 pending · 4 no run · 5 other sha · "
                             "6 not available · 7 gh error)")
    p_check.add_argument("--repo", required=True, help="owner/repo")
    p_check.add_argument("--sha", required=True, help="the full commit sha")
    p_check.add_argument("--workflow", help="the workflow name or file (default: swarm.ci_workflow, else ci)")
    p_check.add_argument("--event", help="only runs of this trigger: pull_request on a PR head, push on the default "
                         "branch")
    p_mo = sub.add_parser("merge-only", help="does the head differ from a read head only by conflict-free merges "
                          "of the base (exit 0 yes · 1 no · 2 bad call or ref · 7 git error)")
    p_mo.add_argument("--repo-dir", required=True, help="the clone that holds every commit named")
    p_mo.add_argument("--from", dest="frm", required=True, help="the head that was read")
    p_mo.add_argument("--to", required=True, help="the new head")
    p_mo.add_argument("--base", required=True, help="the base ref the merges take (origin/main)")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "check":
            if not re.match(r"^[^/\s]+/[^/\s]+$", a.repo):
                raise UsageError(f"--repo must be owner/repo, got {a.repo!r}")
            if a.event is not None and not re.match(r"^[a-z_]+$", a.event):
                raise UsageError(f"--event must be an event name such as pull_request or push, got {a.event!r}")
            rc, line = check(a.repo, full_sha(a.sha), workflow_name(a.workflow), a.event)
        else:
            if not Path(a.repo_dir).is_dir():
                raise UsageError(f"--repo-dir {a.repo_dir!r} is not a directory")
            rc, line = merge_only(a.repo_dir, a.frm, a.to, a.base)
    except UsageError as e:
        print(f"ci_evidence: {e}", file=sys.stderr)
        return EXIT_USAGE
    except GitError as e:
        rc, line = EXIT_ERROR, f"MERGE-ONLY: error — {e}"
    print(line)
    return rc


def main(argv: list[str]) -> int:
    try:
        return _main(argv)
    except OSError as e:
        print(f"ci_evidence: {e}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
