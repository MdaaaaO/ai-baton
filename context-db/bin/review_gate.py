#!/usr/bin/env python3
"""review_gate.py — the review's tier 0: what a diff against the base branch decides without a model.

Two checks, both diff-based, both failing the PR in `ci.yml` (`make -C $BATON/context-db review-gate BASE=origin/main`
locally):

  leak   every line the PR ADDS is scanned with the shared leak shapes (`leak_shapes.LEAK_SHAPES`: chat/user ids,
         ticket keys, account ids, org hosts, timezone literals, …) plus the PII shapes only a diff scan needs:
         e-mail addresses, home paths (`/home/<x>`, `/Users/<x>`), token shapes (GitHub, Slack, AWS, API keys, private
         keys). Pre-existing lines are not findings (the reviewer's rule), `skills/kit-health/allow.txt` AS THE BASE HAS IT is honoured (a PR never widens the list that judges it, #129), and
         the scanners' own files are skipped. A login or a person's name has no shape — that stays with kit-health's
         identity scan (this machine's values) and the reviewer's leak-by-meaning lens.
  bump   a pull request leaves `metadata.version` and `metadata.updated` of an existing skill or agent alone: the
         release bumps both, once, for every unit with a file changed since the last tag (`release_units.py`, run by
         `kit_release`, #906), so two open PRs on one skill never conflict on its version line. A PR that changes
         either line of a unit the base has is refused (restore the line from the base); a unit new in the PR starts
         at `version: "1"` with an `updated` date that is not in the future. A release PR (it raises `VERSION`
         above the base and adds a CHANGELOG.md heading for that version, what `kit_release` cuts) is judged by the
         plan instead: the gate runs `release_units.plan` against the last `v*` tag reachable from the base and
         refuses a missing, an extra or a wrong bump, any other unit change, and a base with no reachable tag.
         Each bumped `updated` must equal the date of that CHANGELOG.md heading (`## X.Y.Z (YYYY-MM-DD)`), a date
         no older than the last tag's commit day and no later than tomorrow in UTC. `--skip-bump` is still accepted (ci.yml passes it
         for the `wording` label, `[skip-bump]`, or a Dependabot manifest-only diff) and is now a no-op: no PR has
         a bump to skip, and the refusal above holds for every PR.

Every finding is one line in the review's fixed shape: `[STOP] path:line — claim (rule)` (docs/REVIEW.md § Findings).
Exit 1 on any finding, 0 with a one-line summary otherwise; `--json` prints the findings as a list for
review_evidence.py. Stdlib only; needs `git` and a checkout that has the base ref (`fetch-depth: 0`).

`--tree` (#95) runs the leak check over EVERY file at `--head` instead of the added lines: a release commit pushed straight
to `main`, a squash of many PRs or a repo's first push is never a diff the PR scan sees. No base is needed and no bump check
runs; `ci.yml` runs it on every PR and every push to `main` (`make -C $BATON/context-db review-gate-tree` locally).
"""
from __future__ import annotations
import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import frontmatter as fmt  # noqa: E402
import leak_shapes  # noqa: E402

KIT = HERE.parents[1]
RULE_LEAK = "REVIEW.md § 2.1"
RULE_BUMP = "docs/contributing.md § Versioning"
ALLOW = "skills/kit-health/allow.txt"

# Shapes a diff scan adds to the shared list: they are PII/secret shapes, not environment facts, so kit-health's
# every-file scan (which has this machine's real values) does not need them, and a diff scan has nothing else.
# The token/key shapes themselves live in leak_shapes.SECRET_SHAPES (kit_profile.py's resolved-profile block
# reuses the same list), so the two never drift apart on what counts as a secret.
PII_SHAPES = [
    (r"(?<![\w.+-])(?!git@)[\w.+-]+@(?!example\.(?:com|org|net)\b)(?![\w-]+(?:\.[\w-]+)*\.(?:invalid|test|example)(?!\.?[\w-]))(?!users\.noreply\.github\.com\b)(?!noreply\.github\.com\b)[\w-]+(?:\.[\w-]+)+(?![\w-])", "e-mail address"),
    (r"(?<![\w-])/(?:home|Users)/(?!<)(?!user\b)(?!runner\b)(?!\$)[A-Za-z][\w.-]*(?=[/\s`'\")]|$)", "home path (use `~`, `$HOME` or `<user>`)"),
] + leak_shapes.SECRET_SHAPES
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def repo_root() -> Path:
    """The repository the gate runs in: the git top level of the working directory when that is a kit checkout (CI runs
    from the kit; the tests from a throw-away kit-shaped repo), else this kit — never an unrelated repo the caller
    happens to stand in (a workspace root that is its own git repo)."""
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    top = Path(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
    if top and ((top / "context-db" / "bin" / "review_gate.py").is_file() or (top / "skills").is_dir() and (top / "docs").is_dir()):
        return top
    return KIT


def git(*args: str, cwd: Path = KIT) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"review_gate: git {' '.join(args)} failed — {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


def merge_base(base: str, head: str, cwd: Path = KIT) -> str:
    return git("merge-base", base, head, cwd=cwd).strip()


def changed_files(base: str, head: str, cwd: Path = KIT) -> dict[str, str]:
    """{path: status} for the PR's own files (status A/M/D/R/C…), from the merge base so a base merge is not the PR's.
    NUL-separated (`-z`, #129): a path git would quote (non-ASCII, a tab, a quote) arrives verbatim; a rename or copy
    (`R100`/`C075`, two paths) is keyed by its new path."""
    mb = merge_base(base, head, cwd)
    out: dict[str, str] = {}
    rec = git("diff", "--name-status", "-z", "-M", "-C", mb, head, cwd=cwd).split("\0")
    i = 0
    while i < len(rec) and rec[i]:
        status = rec[i]
        paths = 2 if status[0] in "RC" else 1
        out[rec[i + paths]] = status[0]
        i += 1 + paths
    return out


def binary_files(base: str, head: str, cwd: Path = KIT) -> set[str]:
    """The PR's files git treats as binary (`--numstat` prints `-\t-`): no text hunks to scan."""
    mb = merge_base(base, head, cwd)
    out: set[str] = set()
    rec = git("diff", "--numstat", "-z", "-M", "-C", mb, head, cwd=cwd).split("\0")
    i = 0
    while i < len(rec) and rec[i]:
        added, deleted, path = (rec[i].split("\t", 2) + ["", ""])[:3]
        if path == "":             # rename/copy: `<a>\t<d>\t` then the old and the new path
            path, i = rec[i + 2], i + 3
        else:
            i += 1
        if added == "-" and deleted == "-":
            out.add(path)
    return out


def allowed_at(ref: str, cwd: Path = KIT) -> tuple[re.Pattern, ...]:
    """The allow-list as `ref` has it (#129): a PR never widens the list it is judged by — its own new lines count
    from the next PR on, after a human merged them."""
    text = show(ref, ALLOW, cwd)
    if text is None:
        return ()
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "allow.txt"
        f.write_text(text, encoding="utf-8")
        return leak_shapes.allowed(f)


def added_lines(base: str, head: str, path: str, cwd: Path = KIT) -> list[tuple[int, str]]:
    """(new line number, text) for every line the PR adds to `path`."""
    mb = merge_base(base, head, cwd)
    out: list[tuple[int, str]] = []
    n = 0
    for line in git("diff", "-U0", "--no-color", mb, head, "--", path, cwd=cwd).splitlines():
        m = HUNK.match(line)
        if m:
            n = int(m.group(1))
            continue
        if line.startswith("+") and not line.startswith("+++"):
            out.append((n, line[1:]))
            n += 1
        elif line.startswith("-") and not line.startswith("---"):
            continue
        elif not line.startswith("\\"):
            n += 1
    return out


def leak_findings(base: str, head: str, cwd: Path = KIT, files: dict[str, str] | None = None) -> list[str]:
    files = changed_files(base, head, cwd) if files is None else files
    shapes = leak_shapes.shapes() + [(re.compile(rx), what) for rx, what in PII_SHAPES]
    allow = allowed_at(merge_base(base, head, cwd), cwd)  # the BASE's allow-list, never the PR's (#129)
    binary = binary_files(base, head, cwd)
    out: list[str] = []
    for path, status in sorted(files.items()):
        if status == "D" or leak_shapes.skip_path(path) or path in binary:  # the one skip rule kit-health uses too
            continue
        if path == "context-db/bin/review_gate.py":  # this file names the shapes it scans for
            continue
        for n, text in added_lines(base, head, path, cwd):
            hits = leak_shapes.scan(text, shapes=shapes, rel=path, allow=allow)
            for _one, what, hit in hits:
                out.append(f"[STOP] {path}:{n} — {what} `{hit}` added; an environment's or a person's value never ships with the kit ({RULE_LEAK})")
    return out


def latest_date() -> str:
    """The latest `updated:` date that is not "in the future" anywhere: UTC today + 1 day (#145). The author stamps
    their local date; a UTC runner is up to a day behind UTC+14 and must not fail a PR another machine passes."""
    return (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()


def unit_of(path: str) -> str | None:
    """The unit a changed path belongs to (`skills/<x>/SKILL.md` or `agents/<x>.md`), None for engine/docs/CI files."""
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] == "skills":
        return None if parts[-1] == "README.md" else f"skills/{parts[1]}/SKILL.md"
    if len(parts) == 2 and parts[0] == "agents" and path.endswith(".md"):
        return path
    return None


def unit_name(unit: str) -> str:
    return unit.split("/")[1] if unit.startswith("skills/") else Path(unit).stem


def show(ref: str, path: str, cwd: Path = KIT) -> str | None:
    r = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=cwd, capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def show_raw(ref: str, path: str, cwd: Path = KIT) -> bytes | None:
    """The blob's exact bytes: no newline translation, no decoding (a release PR is compared byte for byte)."""
    r = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=cwd, capture_output=True)
    return r.stdout if r.returncode == 0 else None


def meta(text: str | None) -> tuple[int | None, str]:
    """(metadata.version as int, metadata.updated) from a unit's text; (None, "") when absent or unparsable."""
    fm = fmt.parse(text) if text else None
    md = (fm or {}).get("metadata") if fm else None
    md = md if isinstance(md, dict) else {}
    v = fmt.unquote(md.get("version", ""))
    try:
        vi: int | None = int(v)
    except (TypeError, ValueError):
        vi = None
    return vi, fmt.unquote(md.get("updated", ""))




def tree_files(head: str = "HEAD", cwd: Path = KIT) -> list[str]:
    """Every tracked file at `head`."""
    return [p for p in git("ls-tree", "-r", "--name-only", head, cwd=cwd).splitlines() if p]


def tree_findings(head: str = "HEAD", cwd: Path = KIT) -> tuple[list[str], int]:
    """(findings, files scanned): the leak shapes over every line of every tracked file at `head` (#95)."""
    shapes = leak_shapes.shapes() + [(re.compile(rx), what) for rx, what in PII_SHAPES]
    allow = allowed_at(head, cwd)  # a pushed tree has no base: the list as that tree has it
    out: list[str] = []
    files = [p for p in tree_files(head, cwd) if not leak_shapes.skip_path(p) and p != "context-db/bin/review_gate.py"]
    for path in files:
        text = show(head, path, cwd)
        if text is None:
            continue
        for n, what, hit in leak_shapes.scan(text, shapes=shapes, rel=path, allow=allow):
            out.append(f"[STOP] {path}:{n} — {what} `{hit}` in the tree; an environment's or a person's value never ships with the kit ({RULE_LEAK})")
    return out, len(files)


SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def semver(text: str | None) -> tuple[int, int, int] | None:
    m = SEMVER.match((text or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def release_version(base: str, head: str, cwd: Path = KIT) -> str | None:
    """The version a release PR cuts, None for any other PR: `VERSION` at the head is a higher X.Y.Z than at the
    merge base AND the PR adds a CHANGELOG.md heading naming it — the two files `kit_release`'s
    `chore(release): X.Y.Z` commit writes (conventional-release). Read from the diff alone: ci.yml passes the gate
    no title, label or branch name."""
    mb = merge_base(base, head, cwd)
    old, new = semver(show(mb, "VERSION", cwd)), semver(show(head, "VERSION", cwd))
    if old is None or new is None or new <= old:
        return None
    v = ".".join(map(str, new))
    heading = re.compile(r"^#{1,3}\s*\[?v?" + re.escape(v) + r"\b")
    return v if any(heading.match(t) for _n, t in added_lines(base, head, "CHANGELOG.md", cwd)) else None


def renamed_from(base: str, head: str, cwd: Path = KIT) -> dict[str, str]:
    """{new path: old path} for the PR's renames and copies: a unit moved to a new name keeps its version line."""
    mb = merge_base(base, head, cwd)
    out: dict[str, str] = {}
    rec = git("diff", "--name-status", "-z", "-M", mb, head, cwd=cwd).split("\0")
    i = 0
    while i < len(rec) and rec[i]:
        if rec[i][0] in "RC":
            out[rec[i + 2]] = rec[i + 1]
            i += 3
        else:
            i += 2
    return out


def meta_line(text: str, key: str) -> int:
    """The 1-based line of `metadata.<key>` in a unit's text (1 when it is not found)."""
    lines = text.splitlines()
    inside = False
    for n, line in enumerate(lines[1:], start=2):
        if line.strip() == "---":
            break
        if re.match(r"^metadata:\s*$", line):
            inside = True
            continue
        if inside and line[:1] not in (" ", "\t"):
            inside = False
        if inside and re.match(rf"^\s+{re.escape(key)}:", line):
            return n
    return 1


def tag_day(tag: str, cwd: Path = KIT) -> str:
    """The UTC date of the tag's commit: a release's heading date may not be older (the tag does not move)."""
    ts = int(git("show", "-s", "--format=%ct", f"{tag}^{{commit}}", cwd=cwd).strip())
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def is_unit_file(path: str) -> bool:
    """`skills/<x>/SKILL.md` or `agents/<x>.md`: the file that carries a unit's frontmatter."""
    parts = path.split("/")
    return (len(parts) == 3 and parts[0] == "skills" and parts[2] == "SKILL.md") or (len(parts) == 2 and parts[0] == "agents")


def unit_tree(ref: str, cwd: Path = KIT) -> dict[str, str]:
    """{path: "<mode> <object id>"} for every file under a unit at `ref`: anything under `skills/<x>/` (README.md
    included) and `agents/<x>.md`."""
    out: dict[str, str] = {}
    for line in git("ls-tree", "-r", "-z", ref, "--", "skills", "agents", cwd=cwd).split("\0"):
        if not line:
            continue
        info, path = line.split("\t", 1)
        mode, _kind, sha = info.split()
        parts = path.split("/")
        if (parts[0] == "skills" and len(parts) >= 3) or (parts[0] == "agents" and len(parts) == 2 and path.endswith(".md")):
            out[path] = f"{mode} {sha}"
    return out


def release_findings(base: str, head: str, release: str, cwd: Path, files: dict[str, str] | None = None) -> list[str]:
    """A release PR carries the planned unit bumps and nothing else under a unit (#906, DW-9). The gate computes the
    plan itself — `release_units.plan` against the last `v*` tag reachable from the BASE, over every unit changed on
    the base since that tag — and then holds ONE rule: every file under a unit at the head equals the base's file,
    except that a unit on a bump row has, in its frontmatter only, `metadata.version` at the planned number and
    `metadata.updated` equal to the date of the CHANGELOG.md heading the PR adds for its version (that date: not
    before the last tag's commit day, not after tomorrow in UTC). The
    expected text is built with the release script's own `set_meta` on the base text, so writer and judge cannot
    drift. Any other difference — a line, an added, deleted or renamed file, a keep row's unit — is refused. No
    reachable tag, or a plan that cannot be computed: refused. `files` is unused (the rule reads both trees whole)."""
    import release_units as ru  # lazy: release_units imports this module
    try:
        tag = ru.last_tag(cwd, base)
    except ru.Fail:
        return [f"[STOP] VERSION:1 — release {release}: no `v*` tag is reachable from {base}, so the gate cannot plan "
                f"the unit bumps and refuses; fetch the tags (`git fetch --tags origin`; ci.yml's checkout fetches "
                f"them with `fetch-depth: 0`) ({RULE_BUMP})"]
    try:
        planned = ru.plan(cwd, tag, base)
    except ru.Fail as e:
        return [f"[STOP] VERSION:1 — release {release}: the gate cannot plan the unit bumps — {e} ({RULE_BUMP})"]
    again = ("re-run `python3 context-db/bin/release_units.py` on the release branch and push; if the base changed "
             "the unit after the cut, merge the base in first or cut the release again")
    other = ("a release PR carries the planned bumps and nothing else under a unit: restore it from the base (merge "
             "the base in, or cut the release again, if the base changed it after the cut)")
    t_base, t_head = unit_tree(base, cwd), unit_tree(head, cwd)
    out: list[str] = []
    # the release date: the CHANGELOG.md heading this PR adds for its version, the one date release_units writes
    day = ru.heading_date(show(head, "CHANGELOG.md", cwd), release)
    floor = tag_day(tag, cwd)
    if day is None:
        out.append(f"[STOP] CHANGELOG.md:1 — release {release}: the heading for {release} carries no date; the release "
                   f"date is `## {release} (YYYY-MM-DD)`, the form kit_release writes ({RULE_BUMP})")
    elif day < floor or day > latest_date():
        out.append(f"[STOP] CHANGELOG.md:1 — release {release}: the heading's date {day} is "
                   + (f"before the last tag {tag} ({floor}); the heading is stale: check the clock of the machine that cut "
                      "the release and cut the release again"
                      if day < floor else
                      f"after tomorrow in UTC ({latest_date()}); check the clock of the machine that cut the release")
                   + f" ({RULE_BUMP})")
    done: set[str] = set()  # paths already refused with a more specific message
    judged = {row[0] for row in planned}
    expected: dict[str, bytes] = {}  # bump rows: the head bytes the plan allows
    for unit, v_tag, v_base, action in planned:
        after = show(head, unit, cwd) if unit in t_head else None
        if after is None:
            out.append(f"[STOP] {unit}:1 — release {release}: the base has this unit but the release branch does not; "
                       f"cut the release again from the current base ({RULE_BUMP})")
            done.add(unit)
            continue
        if action != "bump":
            continue  # a keep row: its files must equal the base's, checked below with every other path
        want = v_tag + 1
        v_head, u_head = meta(after)
        if v_head != want:
            what = "misses its bump" if v_head == v_base else "has the wrong version"
            out.append(f"[STOP] {unit}:{meta_line(after, 'version')} — release {release}: `{unit_name(unit)}` changed "
                       f"since {tag} and {what}: `metadata.version` is {v_head!r}, the plan says {want}; {again} ({RULE_BUMP})")
            done.add(unit)
            continue
        if day is not None and u_head != day:
            out.append(f"[STOP] {unit}:{meta_line(after, 'updated')} — release {release}: `metadata.updated` is "
                       f"{u_head!r}; a bump sets the release date, {day} (the CHANGELOG.md heading for {release}); "
                       f"{again} ({RULE_BUMP})")
            done.add(unit)
            continue
        try:
            raw = (show_raw(base, unit, cwd) or b"").decode("utf-8")  # line endings kept, as release_units reads it
            expected[unit] = ru.set_meta(raw, unit, want, u_head).encode("utf-8")
        except (ru.Fail, UnicodeDecodeError) as e:
            out.append(f"[STOP] {unit}:1 — release {release}: the base text cannot take the bump — {e} ({RULE_BUMP})")
            done.add(unit)
    for path in sorted(set(t_base) | set(t_head)):
        if path in done:
            continue
        if path in expected:
            same = show_raw(head, path, cwd) == expected[path] and t_base.get(path, "").split()[0] == t_head[path].split()[0]
        else:
            same = t_base.get(path) == t_head.get(path)
        if not same and path not in judged and path in t_base and path in t_head and is_unit_file(path):
            v_was, v_now = meta(show(base, path, cwd))[0], meta(show(head, path, cwd))[0]
            if v_was != v_now:
                out.append(f"[STOP] {path}:{meta_line(show(head, path, cwd), 'version')} — release {release}: "
                           f"`{unit_name(path)}` has no change since {tag}, so the plan has no bump for it; {other} ({RULE_BUMP})")
                continue
        if not same:
            how = "is not on the base" if path not in t_base else "is gone" if path not in t_head else "differs from the base's"
            beyond = " beyond its planned bump" if path in expected else ""
            out.append(f"[STOP] {path}:1 — release {release}: this file {how}{beyond}; {other} ({RULE_BUMP})")
    return out


def bump_findings(base: str, head: str, cwd: Path = KIT, files: dict[str, str] | None = None) -> list[str]:
    """The version rule (#906): a PR never changes an existing unit's `metadata.version` / `metadata.updated`; a new
    unit starts at version 1; a release PR (release_version) is judged by release_findings instead."""
    files = changed_files(base, head, cwd) if files is None else files
    mb = merge_base(base, head, cwd)
    release = release_version(base, head, cwd)
    if release:
        return release_findings(base, head, release, cwd, files)
    moved = renamed_from(base, head, cwd)
    units = sorted({u for u in (unit_of(p) for p in files) if u})
    out: list[str] = []
    for unit in units:
        after = show(head, unit, cwd)
        if after is None:  # a removed unit needs nothing: the squash commit and the release log record it
            continue
        before = show(mb, moved.get(unit, unit), cwd)
        v_new, u_new = meta(after)
        if before is None:  # new unit
            if v_new != 1:
                out.append(f"[STOP] {unit}:{meta_line(after, 'version')} — a new unit starts at `version: \"1\"`, not "
                           f"{v_new!r}; the release raises it from there ({RULE_BUMP})")
            if not u_new:
                out.append(f"[STOP] {unit}:{meta_line(after, 'updated')} — a new unit needs `metadata.updated`: the date it was "
                           f"written ({RULE_BUMP})")
            elif u_new > latest_date():
                out.append(f"[STOP] {unit}:{meta_line(after, 'updated')} — `metadata.updated` {u_new!r} is in the future ({RULE_BUMP})")
            continue
        v_old, u_old = meta(before)
        md_old, md_new = fmt.meta(fmt.parse(before)), fmt.meta(fmt.parse(after))
        raw = {k: (fmt.unquote(md_old.get(k, "")), fmt.unquote(md_new.get(k, ""))) for k in ("version", "updated")}
        for key in ("version", "updated"):
            old, new = raw[key]
            if old != new:
                out.append(f"[STOP] {unit}:{meta_line(after, key)} — the PR changes `metadata.{key}` {old!r} → {new!r}; the "
                           f"release sets it, never a PR: restore the base's line `{key}: \"{old}\"` ({RULE_BUMP})")
    return out


def run(base: str, head: str = "HEAD", skip_bump: bool = False, cwd: Path = KIT,
        check: str = "all") -> tuple[list[str], dict[str, str]]:
    """(findings, changed files) for base..head — `check` is all | leak | bump. The one path the CLI and
    review_evidence.py take."""
    files = changed_files(base, head, cwd)
    findings: list[str] = []
    if check in ("all", "leak"):
        findings += leak_findings(base, head, cwd, files)
    if check in ("all", "bump"):  # `skip_bump` is a no-op since #906: no PR bumps, so none has a bump to skip
        findings += bump_findings(base, head, cwd, files)
    return findings, files


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="tier-0 review gate: leak shapes on added lines, the unit version rule")
    ap.add_argument("check", nargs="?", choices=("all", "leak", "bump"), default="all")
    ap.add_argument("--base", default="origin/main", help="the base ref (default origin/main)")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--skip-bump", action="store_true", help="accepted, a no-op since #906 (ci.yml still passes it)")
    ap.add_argument("--json", action="store_true", help="print the findings as a JSON list")
    ap.add_argument("--repo", type=Path, default=None, help="the repository (default: the working directory's git top level)")
    ap.add_argument("--tree", action="store_true", help="leak-scan every file at --head, not the diff (no base, no bump check)")
    a = ap.parse_args(argv)
    cwd = a.repo or repo_root()
    if a.tree:
        findings, n = tree_findings(a.head, cwd)
        if a.json:
            print(json.dumps(findings))
        else:
            for f in findings:
                print(f)
            print(f"review-gate --tree: {'FAIL' if findings else 'OK'} — {n} file(s) at {a.head}, {len(findings)} finding(s)")
        return 1 if findings else 0
    findings, files = run(a.base, a.head, a.skip_bump, cwd, a.check)
    if a.json:
        print(json.dumps(findings))
    else:
        for f in findings:
            print(f)
        units = sorted({unit_name(u) for u in (unit_of(p) for p in files) if u})
        print(f"review-gate: {'FAIL' if findings else 'OK'} — {len(files)} changed file(s), {len(units)} unit(s){' [' + ', '.join(units) + ']' if units else ''}"
              f", {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
