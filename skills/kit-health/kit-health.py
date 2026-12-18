#!/usr/bin/env python3
"""kit-health.py — is the kit sound everywhere it runs, and wired correctly on THIS machine?

Deterministic part of the `kit-health` skill (the judgement part — re-reading flagged skills — is the
skill's Sonnet fork). Prints a markdown report; exit 0 = green, 1 = warnings only, 2 = errors.

  python3 $BATON/skills/kit-health/kit-health.py [--stale N] [--stamp] [--report FILE] [--quiet] [--ci] [--sweep-scratch]

Sections:
  1. kit        — kit_verify (frontmatter + env store), stale units, install mode vs the recorded one (#34),
                  git state (sync-check), newer kit release (#33); clone install: release channel, installed
                  tag, a held preview, a WARN on an unverified last sync; plugin install: the cache checked
                  against the installed release's attested manifest, and the files a pending update would
                  change when a newer release is out
  2. leaks      — environment-specific values anywhere in the kit (every skill, agent, engine file, doc,
                  `.github/`): generic SHAPES (Slack ids, custom-field ids, ticket keys, account ids, hosts,
                  tz literals, memory-note pointers) plus every literal VALUE this environment has configured
                  (the env store's tables + config.json: org, repos, domains) and the user's identity
                  (WORKSPACE_USER / WORKSPACE_GITHUB_LOGIN from the plugin options or settings.local.json — matched, never printed).
                  No unit is exempt: the kit never names an environment, so no unit owns its values.
  3. config     — the env fact store (`.context/reference/env/`): config completeness, renamed flags,
                  a retired capability key (`slack.enabled`, `github.signed_commits`) still in config.json
  4. machine    — this machine's wiring: environment name, CLAUDE.md imports, Makefile include, memory
                  symlink, pr-review config vs github.org, the repo skills linked into `.claude/skills`, the review agents' rendered
                  `tools:` lists (#809), required CLIs, systems.* reachable from a shell,
                  the auto-compact backstop (`autoCompactWindow` / `CLAUDE_CODE_AUTO_COMPACT_WINDOW`),
                  free disk on `/`/`$HOME`/the scratch root with the usual build/package caches (those on the
                  same filesystem) named above DISK_WARN_PCT; the scratch dirs of ended sessions with their
                  sizes (`--sweep-scratch` removes them); a stale `$CLAUDE_ENV_FILE` (a `BATON`/`CLAUDE_PROJECT_DIR` path that no longer
                  exists, or an `export BATON=` line outside the session-env block); the auto-memory budget
                  (`memory-prune`'s `memory_check.py`: a WARN past it, within 10 % of it, or on a secret-shaped value); one legacy
                  line: a leftover `.claude/profiles/` clone (the layer retired 2026-09-25) → delete it
  5. engine     — smoke: verify + index on the live `.context/`, kit_profile.py from the env store, new.sh
                  scaffolds every doc type into a scratch content root and its epic takes a `ctx log` unmigrated; the ctx-store pin: `.context/` adopted,
                  and the pinned `ctx --version` answers the API the adapter expects; an environment's
                  `_templates/<type>.md` override dropping a section its type declares
  6. stamp      — last green run of THIS environment: `.context/kit-health/HEALTH-<env>.md` (local; each
                  machine keeps its own; records kit_commit, kit_version and install_mode)
--stamp writes that HEALTH file (kit_commit) when there are no errors and no un-accepted leak hit (other
warnings are recorded, not fatal). `--archive-logs [--keep-logs N]` (step 5, after the day's log exists) sets the
older `kit-health/<date>-<env>` logs to `status: archived` through the ctx adapter. Every reported value is redacted to `<kind>:<first2>…`.
Stdlib only. Never prints an identity value (plugin option or settings.local.json).
"""
from __future__ import annotations
import argparse
import datetime as dt
import functools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
LEGACY_PROFILES = KIT / "profiles"  # pre-2026-09-25 profiles clone — must be gone (gitignored so a leftover never blocks a pull)
BIN = KIT / "context-db" / "bin"
sys.path.insert(0, str(BIN))
import kit_profile  # noqa: E402
import kb  # noqa: E402
import frontmatter as fmt  # noqa: E402
import leak_shapes  # noqa: E402
import release_manifest as relman  # noqa: E402
import type_template  # noqa: E402

CTX: Path | None = None   # overrides for a caller (a test) that names the workspace outright; None = resolve per call
ROOT: Path | None = None


def ctx() -> Path:
    """The workspace's `.context/`, resolved when a section runs, not at import (#91): the `CTX` override, else
    `CONTEXT_ROOT`, else `kit_profile.context_root()` for the kit this script ships in, else the `.context/` beside a kit
    a caller pointed `KIT` at (a test's fixture), so a fixture never reads the developer's live workspace."""
    if CTX is not None:
        return CTX
    env = os.environ.get("CONTEXT_ROOT", "").strip()
    if env:
        return Path(env)
    if KIT.resolve() == kit_profile.KIT.resolve():
        return kit_profile.context_root()
    return KIT.parent / ".context"


def pr_review_home() -> Path:
    """The pr-review state directory the scripts use: `PR_REVIEW_HOME` where it is set, else `<context>/state/pr-review`."""
    env = os.environ.get("PR_REVIEW_HOME", "")  # as the shell's ${PR_REVIEW_HOME:-…}: unset or empty is the default, anything else literal
    return Path(env) if env else ctx() / "state" / "pr-review"


def root() -> Path:
    """The workspace root: the `ROOT` override, else the directory that holds `.context/`."""
    return ROOT if ROOT is not None else ctx().parent

ENV = kit_profile.ENV_DIR

OK, WARN, ERR = "OK", "WARN", "ERR"



class Report:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.counts = {OK: 0, WARN: 0, ERR: 0}
        self.findings: list[tuple[str, str, str]] = []  # (level, section, text)
        self.leak_hits = 0  # un-accepted leak hits block the stamp like an error would

    def h(self, title: str) -> None:
        self.lines.append(f"\n## {title}\n")

    def add(self, level: str, section: str, text: str) -> None:
        self.counts[level] += 1
        mark = {OK: "✅", WARN: "⚠️", ERR: "❌"}[level]
        self.lines.append(f"- {mark} {text}")
        if level != OK:
            self.findings.append((level, section, text))

    def raw(self, text: str) -> None:
        self.lines.append(text)


def sh(cmd: list[str] | str, cwd: Path | None = None, env: dict | None = None, timeout: int = 120) -> tuple[int, str, str]:
    """(exit status, stdout, stderr), both stripped — apart, so a summary line on stdout is never displaced by a
    warning on stderr. A command that cannot run is (127, "", <why>)."""
    e = dict(os.environ)
    e.setdefault("CONTEXT_ROOT", str(ctx()))  # children resolve the workspace as this run did, whatever their cwd (#3)
    if env:
        e.update(env)
    try:
        p = subprocess.run(cmd, cwd=cwd or root(), env=e, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as ex:
        return 127, "", str(ex)


def both(out: str, err: str) -> str:
    """stdout and stderr joined for a failure body."""
    return "\n".join(x for x in (out, err) if x)


def frontmatter(p: Path) -> dict[str, str]:
    """Flat `key: value` frontmatter (the HEALTH stamp) — the shared parser, values unquoted."""
    fm = fmt.load(p) or {}
    return {k: fmt.unquote(v) for k, v in fm.items() if isinstance(v, str)}


def settings_local_path() -> Path:
    """Where this install keeps the ignored settings.local.json: beside the kit on a clone; on a plugin install (the kit in
    Claude Code's plugin cache) setup.sh seeds it in `<workspace>/.claude/`, so look there when the kit has none."""
    beside = KIT / "settings.local.json"
    if beside.is_file() or KIT.name == ".claude":
        return beside
    return ctx().parent / ".claude" / "settings.local.json"


def settings_local_env() -> dict:
    """The `env` block of settings.local.json (`{}` when absent or invalid). Callers match, never print."""
    p = settings_local_path()
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("env", {}) or {}
    except json.JSONDecodeError:
        return {}


def identity_env() -> dict[str, str]:
    """The user's identity as `{WORKSPACE_*: value}` from every source: the plugin option
    (`CLAUDE_PLUGIN_OPTION_<KEY>` — visible when kit-health runs inside a hook) wins, then the `WORKSPACE_*` variable in
    the environment (on a plugin install the SessionStart hook re-exported the `/plugin configure ai-baton` values into Bash; on a clone
    Claude Code merged settings.local.json `env`), then settings.local.json read directly (a script run outside a
    session). Never printed — callers match against it or report which source a key came from."""
    file_env = settings_local_env()
    out: dict[str, str] = {}
    for var in kit_profile.IDENTITY_KEYS:
        v = kit_profile.identity(var, {**{k: str(x) for k, x in file_env.items() if isinstance(x, str)}, **os.environ})
        if v:
            out[var] = v
    return out


def identity_set(key: str) -> bool:
    """True when the identity variable is set through either source. Never returns the value."""
    return bool(identity_env().get(key))


def identity_sources() -> dict[str, str]:
    """`{WORKSPACE_*: "option" | "settings.local.json" | "environment" | ""}` — which source supplies each identity key,
    never the value. `environment`: the variable is in the process environment but not in settings.local.json — the
    plugin hook's re-export (kit-health never sees `CLAUDE_PLUGIN_OPTION_*` from Bash) or a shell export."""
    file_env = settings_local_env()
    out = {}
    for var in kit_profile.IDENTITY_KEYS:
        in_env = bool(os.environ.get(var, "").strip())
        in_file = bool(str(file_env.get(var) or "").strip())
        if os.environ.get(kit_profile.option_var(var), "").strip():
            out[var] = "option"
        elif in_file:
            out[var] = "settings.local.json"
        elif in_env:
            out[var] = "environment"
        else:
            out[var] = ""
    return out


def health_path(envname: str) -> Path:
    """Where this environment's stamp lives — local to the machine."""
    return ctx() / "kit-health" / f"HEALTH-{envname}.md"


def rel(p: Path) -> str:
    for base in (KIT, root()):
        try:
            return str(p.relative_to(base))
        except ValueError:
            continue
    return str(p)


# the `sync-check.sh` content-store WARNs § 5 (`ctx_store`) already reports under its own fix
STORE_SYNC_LINES = ("content store predates the kit's settings/types", "content store's resolve rule drifted")


# ── 1. kit ──────────────────────────────────────────────────────────────────────────────────
def sec_kit(r: Report, stale: int) -> None:
    r.h("1 · Kit — frontmatter, env store, git")
    rc, out, err = sh([sys.executable, str(BIN / "kit_verify.py"), "--stale", str(stale)])
    if rc == 0:
        r.add(OK, "kit", f"kit-verify: {out.splitlines()[-1] if out else 'OK'}")  # the summary line, never a stderr note
    else:
        r.add(ERR, "kit", "kit-verify failed:\n```\n" + both(out, err) + "\n```")
    for line in err.splitlines():
        if line.strip().startswith("~ stale:"):
            r.add(WARN, "kit", f"stale (reviewed >{stale}d ago): {line.split('~ stale:',1)[1].strip()} — re-read it and bump `reviewed`")
    head, plugin, mode = kit_head(), kit_profile.plugin_install(KIT), kit_profile.install_mode(KIT)
    if plugin is None:
        r.raw(f"- kit commit: `{head[:7] or 'unknown'}`")
    else:
        r.raw(f"- kit commit: `{head[:7] or 'unknown'}` — plugin install{' v' + plugin['version'] if plugin['version'] else ''}"
              f"{' from `' + plugin['repo'] + '`' if plugin['repo'] else ''} (no git checkout; the commit is the one Claude Code recorded)")
    install_mode_check(r, mode)
    rc, out, err = sh(["sh", str(KIT / "sync-check.sh")])
    out = both(out, err)  # sync-check warns on stderr
    # the content-store lines — behind (exit 6, or a `behind:` line next to 7) and resolve-rule drift (exit 7) —
    # are § 5's own WARNs below (ctx_store reads the same `adopt --check` and adds both for a store that is both):
    # forwarding them here too would be each finding twice; sync-check.sh's own output (session registration reads
    # it directly) is untouched
    lines = [ln for ln in out.splitlines() if not any(m in ln for m in STORE_SYNC_LINES)]
    if lines:
        for line in lines:
            r.add(WARN, "kit", line.replace("WARN kit sync: ", "sync: "))
    elif plugin is not None:  # sync-check skips the git half without a checkout: never claim "in step with origin" (#3)
        r.add(OK, "kit", "sync: plugin install — no checkout to sync (updates come from the marketplace, see the release "
              "line below); env store up to date")
    else:
        r.add(OK, "kit", "sync: in step with origin, tree clean")
    if plugin is None and mode == "clone":
        clone_channel_report(r)
    installed, latest, newer = release_check(r, plugin, mode)
    if plugin is not None:
        cache_wiring(r, plugin)
        manifest_check(r, plugin, installed, lookup_ok=latest is not None)
        if newer:
            pending_update_check(r, plugin, installed, latest)
    review_ratio(r)


def old_wiring() -> list[str]:
    """What a `.claude/` clone left in the workspace, which `mode` (not a clone) does not use."""
    left = ["the `.claude/` clone"] if (root() / ".claude" / ".git").exists() else []
    md, mk = root() / "CLAUDE.md", root() / "Makefile"
    if md.is_file() and re.search(r"^@\.claude/WORKSPACE\.md\s*$", md.read_text(encoding="utf-8", errors="replace"), re.M):
        left.append("`@.claude/WORKSPACE.md` in the root CLAUDE.md")
    if mk.is_file() and re.search(r"^include \.claude/workspace\.mk", mk.read_text(errors="replace"), re.M):
        left.append("`include .claude/workspace.mk` in the root Makefile")
    return left


def install_mode_check(r: Report, mode: str) -> None:
    """§ 1 (#34): the mode the kit runs in (`kit_profile.install_mode`) against `kit.install_mode`, which setup.sh
    records. Not recorded → WARN (re-run setup.sh); different → WARN naming the old mode's wiring still in the
    workspace; a dev checkout beside the workspace's `.claude/` clone is expected, not a switch."""
    recorded = kit_profile.recorded_install_mode()
    if not recorded:
        r.add(WARN, "kit", f"install mode: `{mode}` — not recorded in the env store (`kit.install_mode`); "
              "`sh $BATON/setup.sh` records it")
    elif kit_profile.mode_to_record(recorded, mode, root()) == recorded:
        r.add(OK, "kit", f"install mode: `{mode}` = recorded" if mode == recorded else
              f"install mode: `{mode}` — a development checkout beside the workspace's `.claude/` clone (recorded `{recorded}`, "
              "the installed kit)")
    else:
        left = old_wiring() if recorded == "clone" else []
        r.add(WARN, "kit", f"install mode: the kit runs as `{mode}`, but setup.sh recorded `{recorded}` — this machine "
              "switched install mode; " + (f"the old clone's wiring is still there ({', '.join(left)}) — remove what "
                                           f"`{mode}` does not use, then " if left else "")
              + "re-run `sh $BATON/setup.sh` (it records the mode and re-checks the wiring)")


UNVERIFIED = re.compile(r"\b(unverified|rejected)\b(?:\s*\((.*)\))?")


def unverified_mark() -> tuple[str, str]:
    """`(kind, reason)` from `.sync-unverified` (sync.sh's durable mark — one line, `<commit-sha> unverified
    (<reason>)`, written when `--accept` applies a release without being able to check its manifest, or
    `<commit-sha> rejected (<reason>)` once a later `--accept` ran the check on that applied release and it
    failed; kept past that one run and cleared only once `main` moves off that commit or a later `--accept`
    on it verifies). `kind` is `"unverified"` or `"rejected"`; `("", "")` when the file is missing, empty,
    carries neither word, or names a commit that is not `HEAD` (it says nothing about the commit checked out
    now)."""
    try:
        detail = (KIT / ".sync-unverified").read_text(encoding="utf-8").strip()
    except OSError:
        return "", ""
    rc, head, _ = sh(["git", "-C", str(KIT), "rev-parse", "HEAD"])
    if rc == 0 and head.strip() and detail.split(" ", 1)[0] != head.strip():
        return "", ""
    m = UNVERIFIED.search(detail)
    return (m.group(1), (m.group(2) or "no reason given").strip()) if m else ("", "")


def clone_channel_report(r: Report) -> None:
    """§ 1, clone install only: the release channel (`git config kit.channel` — `main` opts out to track
    origin/main directly, else the release-tag channel sync.sh and sync-check.sh both default to), the installed
    release tag (`installed_release_clone`, the same tag choice sync.sh/sync-check.sh make), and a held preview
    when `.sync-preview` exists — its own first line already names the tag and the apply command (sync.sh's
    `write_preview()`), so it is shown verbatim rather than re-derived. Informational, never a WARN of its own:
    sync-check.sh already WARNs on a waiting release from its own independent computation.

    Also reads `.sync-unverified` (not `.sync-status`, which only carries the word for the one run that applied
    it) for a state kit-health has no other way to learn: its presence means the last applied release could not
    have its manifest checked (e.g. offline or no `gh` — sync.sh writes the file, not this skill), and durably so
    — the mark outlives the run, unlike `.sync-status`. sync-check.sh does not warn on it, so this is kit-health's
    own WARN, naming the quoted reason and the `gh attestation verify …` command (docs/contributing.md §
    Releases) to check by hand. A mark that says `rejected` — a later check ran on the applied release and
    failed — is an ERR instead: the status line only says `error` for the one run that rejected it."""
    rc, out, _ = sh(["git", "-C", str(KIT), "config", "--get", "kit.channel"])
    channel = "`main` (tracks origin/main directly)" if rc == 0 and out.strip() == "main" else "release tags (default)"
    installed = installed_release_clone()
    line = f"- channel: {channel}; installed release: `{installed or 'none yet'}`"
    preview = KIT / ".sync-preview"
    if preview.is_file():
        try:
            first = preview.read_text(encoding="utf-8", errors="replace").splitlines()[0]
        except (OSError, IndexError):
            first = ""
        if first:
            line += f"; {first}"
    r.raw(line)
    kind, reason = unverified_mark()
    if kind:
        repo = kit_repo()
        tag = installed or "<tag>"
        r_ = repo or "<owner>/<repo>"
        # a scratch target: run from the checkout, a bare download would leave manifest.txt in the clone root
        cmd = (f'd=$(mktemp -d) && gh release download {tag} --repo {r_} --pattern manifest.txt --dir "$d" && '
               f'gh attestation verify "$d/manifest.txt" --repo {r_} '
               f"--signer-workflow {r_}/.github/workflows/release.yml")
        sync = "`sh $BATON/sync.sh --accept` (or `make claude_sync` in the workspace root)"
        if kind == "rejected":
            r.add(ERR, "kit", f"the installed release failed a later manifest check ({reason}) and is still "
                  f"applied — check it by hand: `{cmd}` (docs/contributing.md § Releases); {sync} "
                  "checks it again and drops this error once it verifies")
        else:
            r.add(WARN, "kit", f"last sync applied an update unverified ({reason}) — verify by hand: `{cmd}` "
                  f"(docs/contributing.md § Releases); {sync} checks it again and drops this warning "
                  "once it verifies")


def semver(tag: str) -> tuple[int, ...] | None:
    """`v0.3.0` / `0.3.0` → (0, 3, 0); None for anything else (a pre-release, a `+N` suffix, a non-version tag)."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", tag.strip())
    return tuple(int(x) for x in m.groups()) if m else None


def latest_release_plugin(repo: str) -> tuple[dict | None, str]:
    """({tag, published, url}, "") for the kit repo's latest GitHub release, or (None, why) when it cannot be read."""
    if not repo:
        return None, "plugin.json names no `repository`"
    if not shutil.which("gh"):
        return None, "`gh` not installed"
    rc, out, err = sh(["gh", "release", "view", "-R", repo, "--json", "tagName,publishedAt,url"], env=kit_profile.gh_env(), timeout=30)
    if rc != 0:
        return None, f"`gh release view -R {repo}` failed: {(err or out).splitlines()[-1] if (err or out) else f'exit {rc}'}"
    try:
        d = json.loads(out)
        return {"tag": d["tagName"], "published": str(d.get("publishedAt") or "")[:10], "url": str(d.get("url") or "")}, ""
    except (ValueError, KeyError, TypeError):
        return None, "`gh release view` returned no release"


def latest_release_clone() -> tuple[dict | None, str]:
    """({tag, published, url}, "") for the highest `vX.Y.Z` tag on the checkout's origin, or (None, why). Asks origin
    with `git ls-remote` — read-only, no local ref moves (kit-health writes nothing without `--stamp`)."""
    rc, out, err = sh(["git", "-C", str(KIT), "ls-remote", "--tags", "--refs", "origin", "v*"], timeout=30)
    if rc != 0:
        return None, f"`git ls-remote origin` failed: {(err or out).splitlines()[-1] if (err or out) else f'exit {rc}'}"
    tags = [ln.rsplit("refs/tags/", 1)[-1] for ln in out.splitlines() if "refs/tags/" in ln]
    tags = [t for t in tags if semver(t)]
    if not tags:
        return None, "origin has no `vX.Y.Z` tag"
    return {"tag": max(tags, key=semver), "published": "", "url": ""}, ""


def installed_release_clone() -> str:
    """The release tag the checkout's HEAD descends from (`v0.2.2` also for `v0.2.2+3`), "" before the first tag."""
    rc, out, _ = sh(["git", "-C", str(KIT), "describe", "--tags", "--match", "v[0-9]*", "--abbrev=0"])
    return out if rc == 0 else ""


def plugin_names() -> tuple[str, str]:
    """(plugin, marketplace) as the kit's own manifests name them — the `claude plugin update` arguments."""
    names = []
    for f, default in (("plugin.json", "ai-baton"), ("marketplace.json", "ai-baton-kit")):
        try:
            names.append(str(json.loads((KIT / ".claude-plugin" / f).read_text(encoding="utf-8")).get("name") or default))
        except (OSError, ValueError, AttributeError):
            names.append(default)
    return names[0], names[1]


def release_check(r: Report, plugin: dict | None, mode: str) -> tuple[str, dict | None, bool]:
    """§ 1: is a newer kit release out than the one installed (#33)? Newer → WARN with the update command for this
    install mode (`kit_profile.MODES`, #34); unreadable → an informational `latest release unknown` line, never a ✅
    (a failed lookup is not "up to date"); otherwise ✅. A plugin install asks GitHub, a checkout (clone or dev
    checkout) asks its origin's tags. Returns `(installed, latest, newer)` — `latest` is the `{tag, published,
    url}` dict (or None when the lookup failed), `newer` is True only when both versions parsed and a comparison
    found one actually newer — so callers (the plugin cache manifest check, the pending-update file list) reuse
    this one lookup instead of asking GitHub again."""
    if plugin is not None:
        installed = f"v{plugin['version']}" if plugin.get("version") else ""
        latest, why = latest_release_plugin(plugin.get("repo", ""))
    else:
        installed = installed_release_clone()
        latest, why = latest_release_clone()
    name, market = plugin_names()
    how = kit_profile.mode_hint("update", mode, KIT, plugin=name, market=market) + ", re-run /kit-health"
    if latest is None:
        r.raw(f"- ❔ release: latest release unknown — {why}; installed {installed or 'unknown'}")
        return installed, None, False
    have, want = semver(installed), semver(latest["tag"])
    if have is None or want is None:  # a pre-release or non-version tag on either side: say so, never crash
        r.raw(f"- ❔ release: latest is {latest['tag']}, installed {installed or 'unknown'} — cannot compare")
        return installed, latest, False
    if want > have:
        when = f", published {latest['published']}" if latest["published"] else ""
        notes = f" — release notes: {latest['url']}" if latest["url"] else ""
        r.add(WARN, "kit", f"release: {latest['tag']} available (installed {installed}{when}) — run {how}{notes}")
        return installed, latest, True
    r.add(OK, "kit", f"release: {installed} = latest release" if want == have
          else f"release: {installed} is ahead of the latest release {latest['tag']}")
    return installed, latest, False


def cache_runtime(parts: tuple[str, ...]) -> bool:
    """The plugin cache's own runtime files, never a hand edit: bytecode anywhere, Claude Code's top-level `.in_use/`
    markers, and what `.gitignore` names at its own depth — the top-level `sign-queue/` queue (not the
    `skills/sign-queue/` skill) and `evals/…/results/`."""
    return ("__pycache__" in parts or parts[-1].endswith(".pyc") or parts[0] in (".in_use", "sign-queue")
            or (parts[0] == "evals" and "results" in parts[1:3]))


def cache_edits(kit: Path, updated: str, grace: int = 120) -> list[str] | None:
    """Kit files in a plugin cache modified after Claude Code wrote the install (`updated`, the registry's ISO
    `lastUpdated`) — a hand edit that `claude plugin update` would overwrite and no PR carries (#11). None when the
    install time is unknown; runtime files (`cache_runtime`) are skipped. `grace` seconds absorb the unpack."""
    try:
        since = dt.datetime.fromisoformat(updated.replace("Z", "+00:00")).timestamp() + grace
    except ValueError:
        return None
    out = []
    for p in sorted(kit.rglob("*")):
        parts = p.relative_to(kit).parts
        if p.is_file() and not cache_runtime(parts) and p.stat().st_mtime > since:
            out.append("/".join(parts))
    return out


def cache_wiring(r: Report, plugin: dict) -> None:
    edits = cache_edits(KIT, plugin.get("updated", ""))
    if edits:
        r.add(WARN, "kit", f"plugin cache: {len(edits)} kit file(s) changed after the install ("
              + ", ".join(f"`{e}`" for e in edits[:3]) + (", …" if len(edits) > 3 else "")
              + ") — `claude plugin update` overwrites them: make the change in a kit checkout and open a PR (skill step 4)")
    elif edits is not None:
        r.add(OK, "kit", "plugin cache: no kit file changed since the install")
    else:
        r.raw("- plugin cache: edit check skipped — `installed_plugins.json` records no install time for this path")


GH_NO_ANSWER = re.compile(r"could not resolve (?:host|hostname)|temporary failure in name resolution|name or service not known"
                          r"|failed to connect|network is unreachable|no route to host|connection (?:refused|timed out)"
                          r"|operation timed out|no such host|dial tcp|i/o timeout|tls handshake timeout|error connecting to"
                          r"|gh auth login|bad credentials|rate limit|HTTP (?:401|403|429|5\d\d)", re.I)
GH_NO_ASSET = re.compile(r"no assets (?:to download|match)", re.I)
MANIFESTS: dict[tuple[str, str], tuple[bytes | None, str]] = {}  # one download per (repo, tag) and run
GH_SILENT: list[str] = []  # why `gh` got no answer, once it did not: later downloads in this run do not ask again


def download_manifest(repo: str, tag: str, timeout: int = 30) -> tuple[bytes | None, str]:
    """The bytes of the `manifest.txt` asset of `repo`'s `tag` (`gh release download`), or (None, why). The why
    covers every cannot-run cause `manifest_check`/`pending_update_check` must turn into a WARN, never a slow or
    flaky ERR: no repo slug, no `gh`, offline/unauthenticated (gh's own exit), or a release without the asset (gh
    exits 1 with `no assets …`). Bounded by `timeout` like every other `gh` call here; a (repo, tag) is asked for
    once per run, and after one call that got no answer (`GH_NO_ANSWER`, a timeout) no further one is made."""
    if not repo:
        return None, "no repo slug known for this install (plugin.json names no `repository`)"
    if not tag:
        return None, "no release tag known"
    if not shutil.which("gh"):
        return None, "`gh` not installed"
    if (repo, tag) in MANIFESTS:
        return MANIFESTS[(repo, tag)]
    if GH_SILENT:
        return None, GH_SILENT[0]
    with tempfile.TemporaryDirectory(prefix="kit-health-manifest-") as tmp:
        rc, out, err = sh(["gh", "release", "download", tag, "-R", repo, "--pattern", "manifest.txt", "--dir", tmp],
                           env=kit_profile.gh_env(), timeout=timeout)
        asset = Path(tmp) / "manifest.txt"
        no_asset = f"`{tag}` has no `manifest.txt` release asset (a release cut before the manifest existed)"
        if rc != 0:
            why = (f"`gh release download {tag}` failed: "
                   f"{(err or out).splitlines()[-1] if (err or out) else f'exit {rc}'}")
            if GH_NO_ASSET.search(both(out, err)):
                why = no_asset
            elif rc == 127 or GH_NO_ANSWER.search(both(out, err)):
                GH_SILENT.append(why)
            got: tuple[bytes | None, str] = (None, why)
        elif not asset.is_file():
            got = (None, no_asset)
        else:
            got = (asset.read_bytes(), "")
    MANIFESTS[(repo, tag)] = got
    return got


def attest_verify(repo: str, manifest_path: Path, timeout: int = 30) -> tuple[str, str]:
    """`gh attestation verify` a downloaded manifest against `repo`'s release workflow (docs/contributing.md §
    Releases) — proves the manifest's own provenance before `manifest_check` trusts its hashes. Three answers, the
    same split sync.sh makes: ("ok", "") verified; ("failed", why) the check ran and said no; ("cannot", why) it
    never got an answer — a `gh` from before `gh attestation` existed, a timeout, a network error, a rate limit
    or server error, or an unauthenticated `gh` (`GH_NO_ANSWER`, gh's own wording). An error text this does not
    recognise counts as failed: the strict reading is the safe one."""
    gh_env = kit_profile.gh_env()
    rc, _, err = sh(["gh", "attestation", "verify", "--help"], env=gh_env, timeout=timeout)
    if rc == 127:
        return "cannot", f"`gh` did not run: {err}"
    if rc != 0:
        return "cannot", "this `gh` has no `attestation` command — update `gh`"
    rc, out, err = sh(["gh", "attestation", "verify", str(manifest_path), "--repo", repo,
                        "--signer-workflow", f"{repo}/.github/workflows/release.yml"],
                       env=gh_env, timeout=timeout)
    if rc == 0:
        return "ok", ""
    why = (err or out).splitlines()[-1] if (err or out) else f"exit {rc}"
    if rc == 127 or GH_NO_ANSWER.search(both(out, err)):
        return "cannot", f"`gh attestation verify` got no answer: {why}"
    return "failed", why


def manifest_check(r: Report, plugin: dict, installed: str, lookup_ok: bool = True) -> None:
    """§ 1, plugin install: the plugin cache checked against the installed release's own attested manifest —
    `gh release download` the `manifest.txt` asset, `gh attestation verify` it (proves provenance), then
    `release_manifest.verify_no_git` it against the live cache (proves the cache's own files match). The repo slug
    is `plugin['repo']` — the same source `release_check` already asked GitHub with, never a hardcoded slug (a
    fork's manifest lives in the fork's own releases).

    Outcomes: verified and matching → OK; an attestation or hash failure → ERR naming the first few differing
    files (this is the one case this check can actually prove wrong); anything that stops it from running at all
    (no `gh` or one too old, unauthenticated, offline, no manifest asset on this release) → WARN naming why, never an ERR — a
    cannot-run is not a cache that is wrong. Files present but unlisted by the manifest are a note on the OK line,
    not a failure: `verify_no_git` cannot tell a hand edit from a file simply never tracked without a git checkout
    to ask (docs/packaging.md). `lookup_ok` False — `release_check`'s own lookup just failed with `gh` installed —
    is the same WARN without asking GitHub a second time."""
    repo = plugin.get("repo", "")
    if not installed:
        r.raw("- plugin cache vs manifest: skipped — installed release unknown")
        return
    if not lookup_ok and shutil.which("gh"):
        r.add(WARN, "kit", "plugin cache vs manifest: cannot check — the release lookup above failed, so GitHub "
              "was not asked again")
        return
    data, why = download_manifest(repo, installed)
    if data is None:
        r.add(WARN, "kit", f"plugin cache vs manifest: cannot check — {why}")
        return
    with tempfile.TemporaryDirectory(prefix="kit-health-manifest-") as tmp:
        manifest_file = Path(tmp) / "manifest.txt"
        manifest_file.write_bytes(data)
        state, why = attest_verify(repo, manifest_file)
        if state == "cannot":
            r.add(WARN, "kit", f"plugin cache vs manifest: cannot check — {why}")
            return
        if state == "failed":
            r.add(ERR, "kit", f"plugin cache vs manifest: attestation FAILED — {why}")
            return
        try:
            problems, notes = relman.verify_no_git(manifest_file.read_text(encoding="utf-8"), KIT)
        except (OSError, ValueError) as e:
            r.add(WARN, "kit", f"plugin cache vs manifest: cannot check — malformed manifest ({e})")
            return
        if problems:
            shown = ", ".join(f"`{p}`" for p in problems[:3])
            more = f" (+{len(problems) - 3} more)" if len(problems) > 3 else ""
            r.add(ERR, "kit", f"plugin cache vs manifest: {len(problems)} file(s) differ from the attested "
                  f"`{installed}` manifest: {shown}{more}")
            return
        commit_note = next((n for n in notes if n.startswith("commit not checked")), "")
        msg = f"plugin cache vs manifest: matches the attested `{installed}` manifest" + (f" ({commit_note})" if commit_note else "")
        untracked = [n.split(": ", 1)[1] for n in notes if n.startswith("untracked by the manifest:")]
        if untracked:
            shown = ", ".join(f"`{u}`" for u in untracked[:3])
            more = f", +{len(untracked) - 3} more" if len(untracked) > 3 else ""
            msg += f" — note: {len(untracked)} file(s) present but not in the manifest, not a failure: {shown}{more}"
        r.add(OK, "kit", msg)


def pending_update_check(r: Report, plugin: dict, installed: str, latest: dict) -> None:
    """§ 1, plugin install, only when `release_check` found a newer release out: the files a pending update
    would change — a path-level diff (added/removed/changed) between the installed and the newer release's
    manifests, so the warning above says what `claude plugin update` would actually touch. Reuses `release_check`'s
    already-fetched `latest` (never asks GitHub twice for the tag) and `download_manifest` (same timeout bound, and
    the installed release's manifest `manifest_check` already fetched):
    cannot fetch either manifest → one line saying so, never a failure — this is extra detail on an
    already-reported warning, not a check of its own."""
    repo, tag = plugin.get("repo", ""), latest.get("tag", "")
    if not (installed and tag and repo):
        r.raw("- pending update: files changed not listed — installed version or repo unknown")
        return
    texts = []
    for t in (installed, tag):
        data, why = download_manifest(repo, t)
        if data is None:
            r.raw(f"- pending update {tag}: files changed not listed — {why}")
            return
        texts.append(data)
    try:
        _, old_files = relman.parse(texts[0].decode("utf-8"))
        _, new_files = relman.parse(texts[1].decode("utf-8"))
    except ValueError as e:  # UnicodeDecodeError is one
        r.raw(f"- pending update {tag}: files changed not listed — malformed manifest ({e})")
        return
    added = sorted(set(new_files) - set(old_files))
    removed = sorted(set(old_files) - set(new_files))
    changed = sorted(p for p in (set(old_files) & set(new_files)) if old_files[p] != new_files[p])
    total = len(added) + len(removed) + len(changed)
    if not total:
        r.raw(f"- pending update {tag}: no tracked file changed (metadata-only release)")
        return
    cap = 10
    parts: list[str] = []
    for label, items in (("added", added), ("removed", removed), ("changed", changed)):
        for p in items:
            if len(parts) >= cap:
                break
            parts.append(f"{label} `{p}`")
        if len(parts) >= cap:
            break
    more = total - len(parts)
    text = "; ".join(parts) + (f", +{more} more" if more > 0 else "")
    r.raw(f"- pending update {tag}: {total} file(s) changed — {text}")


# ── review findings ────────────────────────────────
# The CI reviewer posts every finding in one shape, `[STOP|WARN|NIT] path:line — claim (rule)`, so the kit can count what
# happened to them: a thread resolved before the merge = acted on (fixed, or answered and deferred); still open on a
# merged PR = dismissed. Read from the kit's own repo through `gh` (GraphQL: thread resolution is not in REST); one OK
# line, or nothing when gh/the remote is unavailable — never a finding of its own.
FINDING = re.compile(r"^\s*\[(STOP|WARN|NIT)\]\s+(\S+?):(\d+)\s+—\s+(.*?)\s*(?:\(([^()]+)\))?\s*$", re.M)
REVIEW_QUERY = """query($owner:String!,$name:String!,$n:Int!){ repository(owner:$owner,name:$name){
  pullRequests(states:MERGED, last:$n, orderBy:{field:UPDATED_AT,direction:ASC}){ nodes{ number
    reviewThreads(first:100){ nodes{ isResolved comments(first:1){ nodes{ author{login} body } } } } } } } }"""


def finding_stats(prs: list[dict], bot: str = "claude") -> dict:
    """Counts over merged PRs' review threads whose first comment is a bot finding in the fixed shape: per level and per
    rule, acted-on (resolved) vs dismissed (open). Pure — the tests feed it the GraphQL shape."""
    stats = {"prs": len(prs), "findings": 0, "acted": 0, "dismissed": 0, "levels": {}, "rules": {}}
    for pr in prs:
        for th in (pr.get("reviewThreads") or {}).get("nodes") or []:
            first = ((th.get("comments") or {}).get("nodes") or [{}])[0]
            if ((first.get("author") or {}).get("login") or "") != bot:
                continue
            m = FINDING.search(first.get("body") or "")
            if not m:
                continue
            level, rule = m.group(1), (m.group(5) or "unnamed rule").strip()
            key = "acted" if th.get("isResolved") else "dismissed"
            stats["findings"] += 1
            stats[key] += 1
            stats["levels"].setdefault(level, {"acted": 0, "dismissed": 0})[key] += 1
            stats["rules"].setdefault(rule, {"acted": 0, "dismissed": 0})[key] += 1
    return stats


def review_ratio(r: Report, n: int = 10) -> None:
    if not shutil.which("gh"):
        return
    rc, remote, _ = sh(["git", "-C", str(KIT), "remote", "get-url", "origin"], timeout=10)
    m = re.search(r"github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?$", remote.strip()) if rc == 0 else None
    if not m:
        return
    rc, out, _ = sh(["gh", "api", "graphql", "-f", f"query={REVIEW_QUERY}", "-F", f"owner={m.group(1)}", "-F", f"name={m.group(2)}",
                     "-F", f"n={n}"], env=kit_profile.gh_env(), timeout=30)
    if rc != 0:
        return  # offline, no token, not a GitHub remote: nothing to say, nothing to flag
    try:
        prs = json.loads(out)["data"]["repository"]["pullRequests"]["nodes"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return
    st = finding_stats(prs)
    if not st["findings"]:
        r.add(OK, "kit", f"review findings: none in the fixed shape on the last {st['prs']} merged PRs (docs/REVIEW.md § 4)")
        return
    per_level = ", ".join(f"{lv} {v['acted']}/{v['acted'] + v['dismissed']}" for lv, v in sorted(st["levels"].items()))
    worst = sorted(st["rules"].items(), key=lambda kv: -kv[1]["dismissed"])[:3]
    rules = "; ".join(f"`{k}` {v['acted']}/{v['acted'] + v['dismissed']}" for k, v in worst if v["dismissed"])
    r.add(OK, "kit", f"review findings acted on: {st['acted']}/{st['findings']} over the last {st['prs']} merged PRs ({per_level})"
          + (f" — most dismissed: {rules}" if rules else ""))


# ── 2. leaks ────────────────────────────────────────────────────────────────────────────────
# Generic SHAPES of environment facts — `context-db/bin/leak_shapes.py`, shared with `kit_verify --no-env`. No
# organisation's own values live there or here — those are read at run time from the env store (`kb.py` tables +
# config.json), so the scanner finds exactly what THIS environment knows to be a fact, wherever it sits in the kit.
LEAK_SHAPES = leak_shapes.LEAK_SHAPES
# only the frontmatter declarations are exempt per line (leak_shapes owns the rule); the scanner's own files are
# skipped per file (SKIP_FILE) — a line that merely mentions `kit-health` is scanned like any other
SKIP_LINE = leak_shapes.SKIP_LINE
SKIP_FILE = set(leak_shapes.SKIP_FILES)  # the scanners' own files, per file (leak_shapes.py owns the set)
GENERIC = leak_shapes.GENERIC
COMMON_REPO_NAMES = leak_shapes.COMMON_REPO_NAMES  # kept as names here too: several call sites read them locally
IDENTITY = "identity"  # `what` prefix of patterns whose match is never printed (settings.local.json values)


def git_ignored(root: Path, rels: list[str]) -> set[str]:
    """The subset of `rels` (root-relative, `/`-separated) that `git check-ignore` reports: a vendored or build
    tree the project's own `.gitignore` excludes, beyond the fixed `SKIP_DIRS` list (e.g. a dependency directory
    other than `node_modules`, or one nested deeper than one level). Third-party text changes with every
    dependency bump, so it is dropped from the scan rather than accepted per hit. Empty set when `root` is not a
    git checkout (a plugin install has no `.git`: `check-ignore` exits >1) or the check otherwise fails to run —
    `scan_files()` then falls back to `SKIP_DIRS`/`SKIP_FILES` alone, same as before this existed."""
    if not rels:
        return set()
    try:
        # only the kit's OWN repo decides: a kit with no .git of its own inside a parent repo that ignores it
        # would otherwise drop every kit file from the scan, and an empty scan reads as GREEN
        top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, timeout=30)
        if top.returncode != 0 or Path(top.stdout.strip()).resolve() != Path(root).resolve():
            return set()
        p = subprocess.run(["git", "-C", str(root), "check-ignore", "--stdin"], input="\n".join(rels),
                            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if p.returncode not in (0, 1):  # 0 = some ignored, 1 = none ignored, other = no .git / fatal error
        return set()
    return {line for line in p.stdout.splitlines() if line}


def scan_files() -> list[Path]:
    files = [KIT / "WORKSPACE.md", KIT / "README.md", KIT / "setup.sh", KIT / "sync.sh", KIT / "sync-check.sh",
             KIT / "hooks" / "pre-push", KIT / "hooks" / "commit-msg",
             KIT / "workspace.mk", KIT / "settings.json", KIT / "settings.local.example.json", KIT / "CLAUDE.example.md",
             KIT / "CONTRIBUTING.md"]  # not the root CHANGELOG.md: the generated release log is history
    for sub in ("context-db", "agents", "environment-template", "docs", "skills", ".github"):
        files += [p for p in (KIT / sub).rglob("*") if p.is_file()]
    # leak_shapes.skip_path is the one rule; `fixtures/` files stay in the list so section 2 can count them
    candidates = sorted({f for f in files if f.is_file() and "__pycache__" not in f.parts
                         and ("fixtures" in f.relative_to(KIT).parts or not leak_shapes.skip_path(str(f.relative_to(KIT))))})
    ignored = git_ignored(KIT, [str(f.relative_to(KIT)) for f in candidates])
    return [f for f in candidates if str(f.relative_to(KIT)) not in ignored]


def kit_repo() -> str:
    """`owner/repo` of the kit itself (its own name is not a leak), "" when unknown: the checkout's origin, else
    plugin.json `repository` on a plugin install (#3 — without it the kit's own install lines read as leaks)."""
    rc, out, _ = sh(["git", "-C", str(KIT), "remote", "get-url", "origin"])
    m = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?$", out.strip()) if rc == 0 else None
    if m:
        return m.group(1)
    plugin = kit_profile.plugin_install(KIT)
    return plugin["repo"] if plugin else ""


def kit_head() -> str:
    """The kit's full commit: git HEAD, else the commit Claude Code recorded for a plugin install, else ""."""
    rc, head, _ = sh(["git", "-C", str(KIT), "rev-parse", "HEAD"])
    if rc == 0 and head:
        return head
    plugin = kit_profile.plugin_install(KIT)
    return plugin["commit"] if plugin else ""


def kit_owner_handle(frel: str, line: str, m: re.Match, owner: str) -> bool:
    """True for an `@<owner>` entry in `.github/CODEOWNERS` naming the kit repo's own owner (#5): CODEOWNERS must name a
    person, so the maintainer's handle there is the kit's own configuration, not a machine value. Any other login in
    CODEOWNERS, and the owner's handle anywhere else, still counts."""
    return (frel == ".github/CODEOWNERS" and bool(owner) and m.group(0).lower() == owner.lower()
            and m.start() > 0 and line[m.start() - 1] == "@")


@functools.lru_cache(maxsize=None)
def kit_dependencies() -> frozenset[str]:
    """Names of the tools the kit itself installs or calls (`uvx --from '<pkg>`, `uses: <owner>/<repo>`, the ctx
    adapter's pinned `CTX_REPO`) plus the kit's own repo name — naming a dependency is not a leak, even when a
    tracked repo shares the name."""
    deps = {kit_repo().rsplit("/", 1)[-1]} - {""}
    try:
        adapter = (KIT / "context-db" / "bin" / "ctx_adapter.py").read_text(encoding="utf-8")
    except OSError:
        adapter = ""
    deps |= set(re.findall(r'^CTX_REPO\s*=\s*"[^"]*/([\w.-]+?)(?:\.git)?"', adapter, re.M))
    for f in [KIT / "workspace.mk", *sorted((KIT / ".github" / "workflows").glob("*.yml"))]:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        deps |= set(re.findall(r"--from\s+'?([A-Za-z0-9_.-]+)", text))
        deps |= {m.rsplit("/", 1)[-1] for m in re.findall(r"uses:\s*([\w.-]+/[\w.-]+)", text)}
    return frozenset(deps)


def identity_values() -> list[tuple[re.Pattern, str]]:
    """The user's identity — full name, `first.last`, the GitHub login — from the plugin options and
    settings.local.json env (the option values are scanned too, so a login typed into `/plugin configure ai-baton` that
    lands in a kit file is a finding). Not the single name parts: many are ordinary words (Will, Page, Mark)
    and would flood the report. Case-insensitive; the caller never prints what these match, so the label
    names which form hit."""
    env = identity_env()
    forms: dict[str, str] = {}
    user = str(env.get("WORKSPACE_USER") or "").strip()
    if user:
        parts = [x for x in re.split(r"\s+", user) if x]
        forms[user] = "WORKSPACE_USER, full name"
        if len(parts) > 1:
            forms[".".join(parts)] = "WORKSPACE_USER, first.last"
    login = str(env.get("WORKSPACE_GITHUB_LOGIN") or "").strip()
    if len(login) >= 3:
        forms[login] = "WORKSPACE_GITHUB_LOGIN"
    return [(re.compile(rf"(?<![\w-]){re.escape(v)}{address_tail()}", re.I), f"{IDENTITY} ({k}, identity value)")
            for v, k in forms.items()]


def address_tail() -> str:
    """Regex tail for a login: a whole word, and not the owner part of the kit's own repo or a dependency
    (`<owner>/<dep>` is the kit's address, not a leak)."""
    deps = "|".join(re.escape(d) for d in sorted(kit_dependencies()))
    return rf"(?![\w-])(?!/(?:{deps})\b)" if deps else r"(?![\w-])"


def common_word_kinds() -> set[str]:
    """`<system>.<kind>` of every manifest fact flagged `common_word: true` — kinds whose values are ordinary words
    (a person's first name, a team, a label) and would flood the value scan. Read from the manifests, so an
    environment's own `_discovery/` overlay can add one. The predicate itself lives in `leak_shapes.py` (shared
    with `kit_profile.py public-text-check`, should it ever need it); this wrapper just supplies the live
    `kb.load_manifests()` read, and degrades to "none flagged" rather than raising on a broken manifest."""
    try:
        return leak_shapes.common_word_kinds(kb.load_manifests())
    except (OSError, ValueError, TypeError):
        return set()


# `keep_value` / `redact` are the shared predicates — `leak_shapes.py`, so `kit_profile.py public-text-check`
# reads the same rule for what counts as a real value worth scanning for, never a second copy of it.
keep_value = leak_shapes.keep_value
redact = leak_shapes.redact


def changed_units(commit: str) -> list[str] | None:
    """Skill/agent dirs and WORKSPACE.md changed since `commit` — what the judgement pass re-reads. None when git
    cannot answer (unknown commit, no checkout): the caller says so instead of "nothing changed"."""
    rc, out, _ = sh(["git", "-C", str(KIT), "diff", "--name-only", f"{commit}..HEAD", "--", "skills", "agents", "WORKSPACE.md"], timeout=30)
    if rc != 0:
        return None
    return group_units(out.split())


def group_units(paths: list[str]) -> list[str]:
    """Changed paths → the units the judgement pass re-reads (`skills/<name>`, `agents/<file>`, `WORKSPACE.md`), in
    first-seen order; every other path is dropped."""
    units: list[str] = []
    for path in paths:
        parts = path.split("/")
        if parts[0] == "skills" and len(parts) > 1:
            u = f"skills/{parts[1]}"
        elif parts[0] == "agents" or path == "WORKSPACE.md":
            u = path
        else:
            continue
        if u not in units:
            units.append(u)
    return units


def changed_units_remote(repo: str, base: str, head: str) -> list[str] | None:
    """The same list on a plugin install, which has no git history: GitHub's compare API between the stamp's commit
    and the installed one (#13). None when it cannot answer (no repo/commit, no `gh`, offline, unknown commit)."""
    if not (repo and base and head and shutil.which("gh")):
        return None
    rc, out, _ = sh(["gh", "api", f"repos/{repo}/compare/{base}...{head}", "--jq", ".files[].filename"],
                    env=kit_profile.gh_env(), timeout=30)
    return group_units(out.split()) if rc == 0 else None


def may_stamp(r: "Report") -> bool:
    """The stamp means "the kit works everywhere": no errors and no un-accepted leak hit."""
    return not r.counts[ERR] and not r.leak_hits


def configured_values() -> tuple[list[tuple[re.Pattern, str]], list[str]]:
    """(patterns, loader errors). Every literal value this environment has configured: env-store table values +
    config keys that carry identity (org, review bot, hosts, channel ids, colleague logins, tracked repos, domains)
    + the user's own identity. Short / numeric / generic values are skipped — they would match everywhere. A store
    that cannot be read is an ERROR the caller reports, never a silent shapes-only scan. The value-gathering itself
    is `leak_shapes.configured_values` (shared with `kit_profile.py public-text-check`); this wrapper supplies the
    live reads (`kb.all_facts()`, `kit_profile.load()`, `verify.CORE_DOMAINS`) and kit-health's own exclusions
    (the kit's own dependency address is not a leak) plus its own identity values, which public-text-check has no
    use for (mentioning yourself in your own issue/PR is normal, not a leak)."""
    errors: list[str] = []
    try:
        facts = kb.all_facts()
    except (OSError, ValueError, KeyError, SystemExit) as e:
        facts = {}
        errors.append(f"env-store tables could not be read ({e}) — the value scan is shapes-only until that is fixed")
    try:
        cfg = kit_profile.load()
    except SystemExit as e:
        errors.append(f"env-store config could not be loaded ({e}) — configured values not scanned")
        cfg = {}
    # a domain name is often an ordinary word — flag only its path-like uses; a domain the engine itself
    # owns (verify.py CORE_DOMAINS — e.g. `on-call`, where `new.sh TYPE=oncall` writes) is a kit constant,
    # not an environment value, even when the env config lists it under `domains`
    try:
        from verify import CORE_DOMAINS as _core  # same bin/ dir as kit_profile
    except (ImportError, SystemExit) as e:
        _core = set()
        errors.append(f"verify.py could not be imported for CORE_DOMAINS ({e}) — engine domains scanned as environment values")
    deps = kit_dependencies()
    not_dep = rf"(?!(?:{'|'.join(re.escape(d) for d in sorted(deps))})\b)" if deps else ""
    pats, verrors = leak_shapes.configured_values(cfg, facts, common=common_word_kinds(), core_domains=_core,
                                                   login_tail=address_tail(), org_not_dep=not_dep,
                                                   repo_dependencies=deps)
    return pats + identity_values(), errors + verrors


def sec_leaks(r: Report) -> None:
    r.h("2 · Leaks — environment-specific values anywhere in the kit")
    try:
        tracker = kit_profile.get("tracker") or {}
    except SystemExit as e:  # an unreadable config.json is section 3's ERR; the scan runs on the generic shapes
        r.add(ERR, "leaks", f"env-store config could not be loaded ({e}) — ticket shape is the generic one")
        tracker = {}
    shapes = leak_shapes.shapes(tracker.get("kind") if isinstance(tracker, dict) else None,
                                tracker.get("key_regex") if isinstance(tracker, dict) else None)
    values, load_errors = configured_values()
    for e in load_errors:
        r.add(ERR, "leaks", e)
    pats_all = shapes + values
    fixtures_skipped = 0
    allowed = leak_shapes.allowed()  # skills/kit-health/allow.txt — the same list kit-verify's unit scan reads
    repo = kit_repo()
    owner = repo.split("/", 1)[0] if "/" in repo else ""
    files = scan_files()
    hits = 0
    files_hit = 0
    for f in files:
        frel = str(f.relative_to(KIT))
        if leak_shapes.skip_path(frel):  # the review gate's rule too: fixtures/ dirs are test data
            fixtures_skipped += 1
            continue
        pats = pats_all
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        shown = 0
        more = 0
        for n, line in enumerate(text.split("\n"), 1):
            if SKIP_LINE.search(line):
                continue
            # every match on the line, each checked against the allow-list
            for what, hit in leak_shapes.line_hits(line, pats, frel, allowed,
                                                   keep=lambda m, line=line: not kit_owner_handle(frel, line, m, owner)):
                hits += 1
                if shown < 3:
                    shown += 1
                    shown_val = "(value withheld)" if what.startswith(IDENTITY) else f"`{redact(what, hit)}`"
                    r.add(WARN, "leaks", f"`{frel}:{n}` {what} {shown_val} — move it to the env store (`kb.py set <system>.<kind> <name> <value>`, read back with `kb.py get`) or use a `<placeholder>`")
                else:
                    more += 1
        if shown:
            files_hit += 1
        if more:
            r.raw(f"  - `{frel}`: +{more} more hit(s) of the same kind (fix the file, re-run)")
    if fixtures_skipped:
        r.raw(f"  - {fixtures_skipped} fixture file(s) skipped (`fixtures/` dirs hold test data, not kit prose)")
    if not hits:
        r.add(OK, "leaks", f"no environment-specific values in {len(files)} kit files ({len(shapes)} shapes + {len(values)} configured values checked"
              + (" — value scan degraded, see the errors above" if load_errors else "") + ")")
    else:
        r.raw(f"- **{hits} hit(s) in {files_hit} file(s)** — {len(pats_all)} shapes+values checked across {len(files)} files; "
              "`--stamp` refuses while any hit is un-accepted (fix it, or allow.txt with a reason)")
    r.leak_hits = hits


# ── 3. config ───────────────────────────────────────────────────────────────────────────────
def sec_config(r: Report) -> None:
    r.h("3 · Config — env fact store")
    if (ENV / "config.json").is_file():
        facts = kb.all_facts()
        n = sum(len(rows) for kinds in facts.values() for rows in kinds.values())
        per = ", ".join(f"{s} {sum(len(x) for x in kinds.values())}" for s, kinds in facts.items()) or "no tables yet"
        r.add(OK, "config", f"env store `{rel(ENV)}`: config.json + {n} facts ({per})")
        try:
            cfg = kb.load_config()
            # a key is only wanted where something reads it — github.org by a GitHub-tracked or bot-reviewed
            # store, tz_default only when the identity carries no zone
            wanted = ["environment", "tracker.kind", "systems"]
            if kb.dotted_get(cfg, "tracker.kind") == "github" or kb.dotted_get(cfg, "github.review_bot"):
                wanted.append("github.org")
            if not kit_profile.identity("WORKSPACE_TZ"):
                wanted.append("tz_default")
            for k in wanted:
                if kb.dotted_get(cfg, k) in (None, "", {}):
                    r.add(WARN, "config", f"env store config.json: `{k}` empty — `kb.py config-set {k} <value>`")
        except json.JSONDecodeError:
            r.add(ERR, "config", "env store config.json is not valid JSON")
        # rows past their manifest ttl: the monthly refresh is `/env-init --refresh` (env-facts.md § How a skill resolves a fact)
        rc, out, err = sh([sys.executable, str(BIN / "kb.py"), "stale", "--check"])
        out = both(out, err)
        if rc == 0:
            r.add(OK, "config", "`kb.py stale`: no tool-sourced row past its ttl")
        elif rc == 3:
            rows_ = [ln.strip() for ln in out.splitlines() if ln.strip() and not ln.lower().startswith("kb:")]
            r.add(WARN, "config", f"`kb.py stale`: {len(rows_)} row(s) past their ttl — run `/env-init --refresh` (re-verifies each via its "
                                  "discovery tool; never re-date by hand):\n```\n" + "\n".join(rows_[:20]) + ("\n…" if len(rows_) > 20 else "") + "\n```")
        else:
            r.add(ERR, "config", f"`kb.py stale --check` failed (exit {rc}): {out[-300:]}")
    else:
        r.add(ERR, "config", "env store missing — `python3 $BATON/context-db/bin/kb.py init --blank`, "
                             "then fill config.json (`kb.py config-set`) and facts (`kb.py set`)")
        return
    systems_active = kit_profile.get("systems") or {}
    # One source with `kb.py migrate --off`: skills *and* agents, `<unit> (<flag>, …)` per not-applicable unit.
    na = kb.unmet_units({"systems": systems_active})
    r.raw(f"  - skills/agents not applicable in this environment (a `requires:` flag is false): {', '.join(na) or 'none'}")
    renamed = [o for o in kb.RENAMED_SYSTEMS if o in systems_active]
    if renamed:
        r.add(WARN, "config", f"renamed capability flag(s) still in config.json: {', '.join('systems.' + o for o in renamed)} — "
                              "run `python3 $BATON/context-db/bin/kb.py migrate` (keeps the value)")
    # one flag per capability: `slack.enabled` / `github.signed_commits` are retired — every reader now
    # gates on `systems.slack` / `systems.signed_commits` (`kit_profile.DEPRECATED_ALIASES`). A store that still
    # carries the old key is not a kit-verify failure (an extra key kit-verify never checked for), so this is
    # the one place a machine hears about it — loudly when the two disagree, since that is exactly the split
    # read this refactor closes.
    _absent = object()
    for old, new in kit_profile.DEPRECATED_ALIASES.items():
        old_val = kit_profile.get(old, _absent)
        if old_val is _absent:
            continue
        new_val = bool(kit_profile.get(new))
        old_val = bool(old_val)
        disagree = (f" — THEY DISAGREE: `{old}` = {str(old_val).lower()}, `{new}` = {str(new_val).lower()}, "
                    f"and `{new}` is what's read" if old_val != new_val else "")
        r.add(WARN, "config", f"config.json still carries the deprecated `{old}`; `{new}` is what every skill/script "
                              f"reads now{disagree} — no `kb.py` command removes a config key yet: delete `{old}` "
                              "from config.json by hand")


# ── 4. machine ──────────────────────────────────────────────────────────────────────────────
def identity_wiring(r: Report) -> None:
    """§ 4's identity rows: which source supplies each key, one ERR only when no source supplies any."""
    src = identity_sources()
    settings = settings_local_path()
    hooked = [k for k, v in src.items() if v in ("option", "environment")]
    if hooked:  # the plugin path: /plugin configure ai-baton options re-exported by the SessionStart hook (or a shell export) — the file is optional
        r.add(OK, "machine", "identity from the environment (`/plugin configure ai-baton` via the SessionStart hook, or a shell export): "
              + ", ".join(f"`{k}`" for k in hooked))
        if not settings.is_file():
            r.add(OK, "machine", "`settings.local.json` absent — not needed, the environment carries the identity")
    elif not settings.is_file():
        r.add(ERR, "machine", "no identity from any source: `settings.local.json` missing (looked at `"
              + (str(settings.relative_to(root())) if settings.is_relative_to(root()) else str(settings))
              + "`) and no `WORKSPACE_*` in the environment — run `sh $BATON/setup.sh`, or `/plugin configure ai-baton` on a plugin install "
              "(values set there reach Bash from the next session on: restart it if you just configured them)")
    for k in ("WORKSPACE_USER", "WORKSPACE_GITHUB_LOGIN", "WORKSPACE_TZ"):
        if not src[k]:
            r.add(WARN, "machine", f"`{k}` unset — `/plugin configure ai-baton` (plugin) or settings.local.json env (clone); scripts fall back to `gh api user` / UTC where they can")
    zone_warning(r, src)


def zone_warning(r: Report, src: dict[str, str]) -> None:
    """An unknown display zone is a WARN, not a silent UTC fallback behind a GREEN verdict (#22): every timestamp and the
    log date would render in UTC. Names where the value comes from, never the value."""
    name = kit_profile.tz()
    try:
        kit_profile.ZoneInfo(name)
        return
    except Exception:  # ZoneInfoNotFoundError, ValueError, OSError on a directory-shaped name
        pass
    source = src.get("WORKSPACE_TZ", "")
    if source == "environment" and kit_profile.plugin_install(KIT) is not None:
        # Bash sees the hook's re-export of the /plugin configure ai-baton option and a shell export alike — name both (#30)
        source = "hook-or-shell"
    where = {"option": "the plugin option `tz` (`/plugin configure ai-baton`)",
             "hook-or-shell": "the plugin option `tz` (`/plugin configure ai-baton`, which the SessionStart hook exports as "
                              "`WORKSPACE_TZ`) or a shell export of `WORKSPACE_TZ`",
             "settings.local.json": "`WORKSPACE_TZ` in settings.local.json",
             "environment": "`WORKSPACE_TZ` in the environment"}.get(source, "the env store's `tz_default`")
    r.add(WARN, "machine", f"the display zone from {where} is not an IANA zone — timestamps and the log date render in UTC; "
          "set an IANA Region/City name (an abbreviation like `EST` or `EDT` is not one)")


def autocompact_wiring(r: Report) -> None:
    """The auto-compact backstop: env `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, env `CLAUDE_CODE_DISABLE_1M_CONTEXT=1`,
    or a top-level `autoCompactWindow` (or an `env` block carrying either variable) in any settings file this
    install reads — `~/.claude/settings.json`, the workspace's `.claude/settings.json` (a clone's own copy of
    the kit's `settings.json` — already set there), or the workspace's `.claude/settings.local.json`. A plugin
    install ships no settings.json, so there only the user setting or the env var backstops it. Read-only: a
    missing/unreadable/non-UTF-8/non-JSON file, or one whose top level is not an object, reads as unset, never
    an error. Unset is a WARN, not an ERR — the harness's own default still applies (about 967K on a 1M-window
    model)."""
    if os.environ.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW", "").strip():
        r.add(OK, "machine", "auto-compact backstop: `CLAUDE_CODE_AUTO_COMPACT_WINDOW` set in the environment")
        return
    if os.environ.get("CLAUDE_CODE_DISABLE_1M_CONTEXT", "").strip() == "1":
        r.add(OK, "machine", "auto-compact backstop: `CLAUDE_CODE_DISABLE_1M_CONTEXT=1` — the session compacts at 200K")
        return
    candidates = [
        (Path.home() / ".claude" / "settings.json", "`~/.claude/settings.json`"),
        (root() / ".claude" / "settings.json", "the workspace's `.claude/settings.json`"),
        (root() / ".claude" / "settings.local.json", "the workspace's `.claude/settings.local.json`"),
    ]
    for p, label in candidates:
        try:
            cfg = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
        except (OSError, ValueError):
            cfg = None
        if not isinstance(cfg, dict):
            continue
        window = cfg.get("autoCompactWindow")
        if isinstance(window, (int, float)) and not isinstance(window, bool) and window > 0:
            r.add(OK, "machine", f"auto-compact backstop: `autoCompactWindow` set in {label}")
            return
        env = cfg.get("env")
        if isinstance(env, dict):
            if str(env.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW", "")).strip():
                r.add(OK, "machine", f"auto-compact backstop: `CLAUDE_CODE_AUTO_COMPACT_WINDOW` set in {label}'s `env` block")
                return
            if str(env.get("CLAUDE_CODE_DISABLE_1M_CONTEXT", "")).strip() == "1":
                r.add(OK, "machine", f"auto-compact backstop: `CLAUDE_CODE_DISABLE_1M_CONTEXT=1` in {label}'s `env` block")
                return
    r.add(WARN, "machine", "auto-compact backstop unset — nothing in the environment or a settings file sets it, "
          "so a 1M-window model compacts only at about 967K; plugin install: `/autocompact 200k` sets the user "
          "setting (cloud: `CLAUDE_CODE_AUTO_COMPACT_WINDOW=200000`)")


def seed_pairs() -> list[tuple[Path, Path]]:
    """(template in the kit, seeded copy on this machine) — what setup.sh seeds once and never overwrites."""
    return [(KIT / "context-db" / "context-README.template.md", ctx() / "README.md"),
            (KIT / "environment-template" / "environment.md", ctx() / "reference" / "environment.md"),
            (KIT / "CLAUDE.example.md", root() / "CLAUDE.md"),
            (KIT / "context-db" / "_templates" / "self-assessment-charter.md", ctx() / "self-assessment" / "README.md")]


def stale_seeds(pairs: list[tuple[Path, Path]] | None = None, template_time=None) -> tuple[list[tuple[Path, Path]], list[tuple[Path, Path]]]:
    """(stale, unknown): `stale` = pairs whose seeded copy is older than the template's last commit (a template fix
    that never reached this machine); `unknown` = pairs that exist but could not be dated (no git history for the
    template — a plugin install, a copy without `.git`), which is reported as not compared, never as fresh.
    `template_time(path) -> int epoch` defaults to `git log -1 --format=%ct`, 0 when git cannot answer."""
    def git_time(p: Path) -> int:
        rc, out, _ = sh(["git", "-C", str(KIT), "log", "-1", "--format=%ct", "--", str(p)], timeout=30)
        return int(out.strip()) if rc == 0 and out.strip().isdigit() else 0
    ttime = template_time or git_time
    stale, unknown = [], []
    for tpl, copy in (pairs if pairs is not None else seed_pairs()):
        if not (tpl.is_file() and copy.is_file()):
            continue
        t = ttime(tpl)
        if not t:
            unknown.append((tpl, copy))
        elif t > int(copy.stat().st_mtime):
            stale.append((tpl, copy))
    return stale, unknown


def seed_wiring(r: Report) -> None:
    stale, unknown = stale_seeds()
    for tpl, copy in stale:
        r.add(WARN, "machine", f"seed `{rel(copy)}` predates its template `{rel(tpl)}` — `sh $BATON/setup.sh --refresh-seeds` shows the diff; merge what you want by hand")
    if unknown:
        r.raw("- seed freshness not checked for " + ", ".join(f"`{rel(c)}`" for _t, c in unknown)
              + " — the kit has no git history here (plugin install?); `sh $BATON/setup.sh --refresh-seeds` still prints the diffs")
    elif not stale:
        r.add(OK, "machine", "seeded files (.context/README.md, environment.md, CLAUDE.md, the self-assessment charter) are not older than their templates")


DISK_WARN_PCT = 85
CACHE_DIRS = (  # (label, safe-to-remove command) — the usual build/package caches that fill silently
    ("~/.cache/go-build", "rm -rf ~/.cache/go-build"),
    ("~/.npm", "npm cache clean --force"),
    ("~/.cache/pip", "pip cache purge"),
)


def human_size(n: float) -> str:
    for unit in ("B", "K", "M", "G"):
        if abs(n) < 1024 or unit == "G":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}T"


def du(path: Path) -> int:
    """Total bytes of the files under `path` (symlinks not followed) — `du -sb` without the shell-out."""
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
        for name in filenames:
            try:
                total += (Path(dirpath) / name).lstat().st_size
            except OSError:
                continue
    return total


def disk_targets() -> list[tuple[str, Path]]:
    """(label, path) pairs `disk_wiring` checks: root, `$HOME`, and the scratch root when one can be resolved
    (a machine where it cannot is section 5's problem, not this one's)."""
    targets = [("/", Path("/")), ("$HOME", Path.home())]
    try:
        targets.append(("scratch", kit_profile.scratch()))
    except Exception:
        pass
    return targets


def same_filesystem(a: Path, b: Path) -> bool:
    """True when `a` and `b` are on one filesystem (same `st_dev`); False when either cannot be read."""
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def disk_wiring(r: Report, targets: list[tuple[str, Path]] | None = None) -> None:
    """`df -P` on `/`, `$HOME` and the scratch root — the free-disk check kit-health lacked: a sandbox root
    overlay filled silently from `~/.cache/go-build` (~4 GB) plus the npm cache, and the first symptom was an
    ENOSPC inside an unrelated skill step, because nothing here looked at the machine, only at the kit. Above
    `DISK_WARN_PCT` full, names the usual caches with their size and the safe command to clear each one — each
    only under a filesystem it actually sits on (clearing a cache elsewhere frees nothing here) and once across
    targets; a `du` walk of those caches only runs once a filesystem IS tight, never on a healthy machine."""
    listed: set[str] = set()
    for label, path in (disk_targets() if targets is None else targets):
        try:
            usage = shutil.disk_usage(path)
        except OSError:
            continue
        pct = (usage.used / usage.total * 100) if usage.total else 0.0
        if pct < DISK_WARN_PCT:
            r.add(OK, "machine", f"disk {pct:.0f}% full on `{label}`")
            continue
        r.add(WARN, "machine", f"disk {pct:.0f}% full on `{label}` ({human_size(usage.used)} / {human_size(usage.total)})")
        for clabel, cmd in CACHE_DIRS:
            p = Path(clabel.replace("~", str(Path.home()), 1))
            if clabel in listed or not p.is_dir() or not same_filesystem(p, path):
                continue
            size = du(p)
            if size:
                listed.add(clabel)
                r.raw(f"  - `{clabel}`: {human_size(size)} — safe to remove: `{cmd}`")


SESSION_ENDED = "ended"
GRACE_SECONDS = 3600  # a dir touched more recently than this is never swept: its session may still be writing to it


def archived_row(sess: Path, name: str) -> bool:
    """True when `sessions/archive/` holds the row of `name`: `<name>.md`, or the date-suffixed form
    (`<name>-YYYYMMDD[-n].md`, `<name>-undated[-n].md`) `gen_sessions.archive_path` writes when the name is taken."""
    arch = sess / "archive"
    if not arch.is_dir():
        return False
    pat = re.compile(re.escape(name) + r"(-(\d{8}|undated)(-\d+)?)?\.md")
    return any(pat.fullmatch(f.name) for f in arch.iterdir())


def session_scratch_status(ctx_root: Path, d: Path) -> tuple[str, str]:
    """(registry name, status) of the session whose scratch dir is `d`; status is "unregistered" when no row
    can be found. The name comes from the dir's `session-name` file (written by `session-register`), else from a
    row (live, or archived) whose `session_id` is the dir's name; the status from `<ctx_root>/sessions/<name>.md`,
    and a row only in `sessions/archive/` counts as ended."""
    sess = ctx_root / "sessions"
    name = ""
    try:
        name = (d / "session-name").read_text(encoding="utf-8").strip()
    except OSError:
        pass
    if not re.fullmatch(r"[A-Za-z0-9][\w.-]{0,63}", name) or ".." in name:
        name = ""
        rows = sorted(sess.glob("*.md")) + sorted((sess / "archive").glob("*.md")) if sess.is_dir() else []
        for f in rows:
            try:
                fm = frontmatter(f)
            except OSError:
                continue
            sid = fm.get("session_id", "")
            if sid and re.sub(r"[^\w.-]", "_", sid) == d.name:
                if f.parent.name == "archive":
                    return fm.get("session", "") or f.stem, SESSION_ENDED
                name = f.stem
                break
    if not name:
        return "", "unregistered"
    row = sess / f"{name}.md"
    if row.is_file():
        try:
            return name, frontmatter(row).get("status", "") or "unregistered"
        except OSError:
            return name, "unregistered"
    if archived_row(sess, name):
        return name, SESSION_ENDED
    return name, "unregistered"


def newest_mtime(d: Path) -> float:
    """The newest modification time of `d` and everything under it (symlinks not followed)."""
    newest = 0.0
    for dirpath, dirs, files in os.walk(d, followlinks=False):
        for n in [*dirs, *files]:
            try:
                newest = max(newest, os.lstat(os.path.join(dirpath, n)).st_mtime)
            except OSError:
                continue
    try:
        newest = max(newest, os.lstat(d).st_mtime)
    except OSError:
        pass
    return newest


def pid_alive(pid: int) -> bool:
    """True unless no process `pid` exists (`os.kill(pid, 0)` raising ProcessLookupError)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # exists, owned by someone else
    return True


def session_scratch_dirs(root: Path | None, ctx_root: Path, keep: Path | None = None,
                         grace: float = GRACE_SECONDS, now: float | None = None) -> list[tuple[Path, str, str, int]]:
    """(dir, name, status, bytes) for every session scratch dir directly under `root` (symlinks skipped, `keep` —
    this session's own dir — left out), biggest first. [] when there is no root. Status is "ended" only for a dir that
    is safe to sweep: its row is ended (or archived), nothing under it changed within `grace` seconds, and a
    `pid-<n>` dir's process is gone; otherwise the row's own status, or "recent" / "pid alive" / "shared" (the
    per-user `uid-<uid>` fallback dir, which several sessions use)."""
    if root is None or not root.is_dir() or root.is_symlink():
        return []
    now = time.time() if now is None else now
    out = []
    for d in sorted(root.iterdir()):
        if d.is_symlink() or not d.is_dir() or (keep is not None and d.resolve() == keep.resolve()):
            continue
        name, status = session_scratch_status(ctx_root, d)
        m = re.fullmatch(r"pid-(\d+)", d.name)
        if d.name.startswith("uid-"):
            status = "shared"
        elif status == SESSION_ENDED and now - newest_mtime(d) < grace:
            status = "recent"
        elif status == SESSION_ENDED and m and pid_alive(int(m.group(1))):
            status = "pid alive"
        out.append((d, name, status, kit_profile.tree_bytes(d)))
    return sorted(out, key=lambda t: -t[3])


SWEEP_FIX = "python3 $BATON/skills/kit-health/kit-health.py --sweep-scratch"
ZOMBIE_SWEEP = KIT / "skills" / "session-register" / "zombie-sweep.sh"
ZOMBIE_FIX = "bash $BATON/skills/session-register/zombie-sweep.sh --kill"


def own_scratch() -> Path | None:
    """This session's own scratch dir, so the listing and the sweep can leave it out; raises when it cannot be
    resolved (the caller then stops: without it a live session's dir could be taken for an ended one)."""
    if kit_profile.session_scratch_root() is None:
        return None
    return kit_profile.scratch()


def scratch_wiring(r: Report, root: Path | None = None, ctx_root: Path | None = None, keep: Path | None = None,
                   grace: float = GRACE_SECONDS) -> None:
    """Lists the scratch dirs of ended sessions with their sizes and names the sweep as the Fix (nothing here
    removes anything); dirs of live, recent or unregistered sessions are only counted. The defaults are this machine's
    scratch root, the content root and this session's own dir; a test passes throw-away ones."""
    if root is None:
        root = kit_profile.session_scratch_root()
    if keep is None:
        try:
            keep = own_scratch()
        except Exception as e:
            r.add(WARN, "machine", f"scratch dirs not checked: this session's own scratch dir cannot be resolved ({e})")
            return
    dirs = session_scratch_dirs(root, ctx() if ctx_root is None else ctx_root, keep, grace)
    ended = [t for t in dirs if t[2] == SESSION_ENDED]
    other = len(dirs) - len(ended)
    if not ended:
        r.add(OK, "machine", f"no ended session leaves scratch behind ({other} other session dir(s))")
        return
    total = sum(t[3] for t in ended)
    r.add(WARN, "machine", f"{len(ended)} ended session(s) left {human_size(total)} of scratch ({other} other dir(s) kept) — Fix: `{SWEEP_FIX}`")
    for d, name, _status, size in ended:
        r.raw(f"  - `{name or d.name}`: {human_size(size)}")


def zombie_wiring(r: Report, env: dict | None = None) -> None:
    """Zombie sessions (#655): a session that ran session-handoff but whose claude process was never closed keeps
    its transcript's mtime fresh (a "move transcripts idle > N days" cleanup matches nothing, a dedicated transcript
    volume fills) and its heartbeat touching an `ended` row. Runs `zombie-sweep.sh` in list mode — nothing here
    kills anything — and names `--kill` as the Fix. `env` lets a test point TMPDIR (the heartbeat logs) and
    CONTEXT_ROOT (the registry) at a fixture."""
    rc, out, err = sh(["bash", str(ZOMBIE_SWEEP)], env=env, timeout=60)
    lines = out.splitlines()
    zombies = [line for line in lines if line.startswith("ZOMBIE ")]
    summary = next((line[len("zombie-sweep: "):] for line in lines if line.startswith("zombie-sweep: ")), "")
    if rc == 3 and zombies:
        r.add(WARN, "machine", f"{len(zombies)} ended session(s) still run a claude process — a handoff whose pane never "
                               f"closed ({summary}) — Fix: `{ZOMBIE_FIX}`")
        for line in zombies:
            r.raw(f"  - {line}")
    elif rc == 0:
        r.add(OK, "machine", f"no ended session still runs a claude process ({summary})")
    elif rc == 2 and "no sessions/" in err:
        r.add(OK, "machine", "no session registry on this machine yet — nothing to sweep for zombie sessions")
    else:
        r.add(WARN, "machine", f"zombie sweep did not run (exit {rc}): {both(out, err)}")


def sweep_scratch(root: Path | None = None, ctx_root: Path | None = None, keep: Path | None = None,
                  grace: float = GRACE_SECONDS) -> tuple[list[tuple[str, int]], list[tuple[str, str]]]:
    """Removes the scratch dirs of ended sessions (what `scratch_wiring` lists) and returns (removed, failed):
    (dir name, bytes) for each dir that is gone afterwards, (dir name, first path that would not go) for each that
    is not. Only what `session_scratch_dirs` calls ended is removed — never `root` itself, a symlink, this
    session's own dir (`keep`), a recently touched dir, a `pid-<n>` dir whose process lives, the shared `uid-<uid>`
    dir, or a live or unregistered session. Raises when this session's own dir cannot be resolved."""
    if root is None:
        root = kit_profile.session_scratch_root()
    if keep is None:
        keep = own_scratch()
    removed: list[tuple[str, int]] = []
    failed: list[tuple[str, str]] = []
    for d, _name, status, size in session_scratch_dirs(root, ctx() if ctx_root is None else ctx_root, keep, grace):
        if status != SESSION_ENDED:
            continue
        errs: list[str] = []
        if sys.version_info >= (3, 12):
            shutil.rmtree(d, onexc=lambda _f, path, _e: errs.append(str(path)))
        else:
            shutil.rmtree(d, onerror=lambda _f, path, _e: errs.append(str(path)))
        if os.path.lexists(d):
            failed.append((d.name, errs[0] if errs else str(d)))
        else:
            removed.append((d.name, size))
    return removed, failed


def archive_old_logs(envname: str, keep: int = 1, today: str | None = None,
                     ctx_root: Path | None = None) -> tuple[list[str], list[str], list[tuple[str, str]]]:
    """Step 5's tidy-up (#503): once today's `kit-health/<YYYY-MM-DD>-<env>` log exists, every older log of this
    environment (a same-day `-<n>` suffix included) is set to `status: archived` through `ctx_adapter.py ctx fm`
    (audited; never a raw write), so the INDEX folds them into one line. Returns (archived, kept, failed): doc keys
    archived now, live logs left alone, and (doc key, why) for each write that failed. Only a log with
    `status: active` is a candidate: `reference` (or any other status) and an already archived log are skipped and
    never written, so a second run changes nothing. A name whose date is not a real date is ignored. Never touches
    the HEALTH stamp or another environment's or a differently named doc. The `keep` newest candidates by (date,
    suffix) stay, and today's (`today`, default the local date) always does. The write names the same store the
    logs were read from (`--store <ctx_root>`; an ambient `CTX_STORE` is blanked for the child)."""
    root_ = (ctx() if ctx_root is None else ctx_root) / "kit-health"
    pat = re.compile(r"^(\d{4}-\d{2}-\d{2})-" + re.escape(envname) + r"(?:-(\d+))?$")
    today = today or dt.datetime.now(kit_profile.zone()[0]).strftime("%Y-%m-%d")
    logs = []
    for p in root_.glob("*.md"):
        m = pat.match(p.stem)
        if not m:
            continue
        try:
            dt.date.fromisoformat(m.group(1))
        except ValueError:
            continue
        logs.append((m.group(1), int(m.group(2) or 0), p.stem))
    logs.sort()
    live = [(day, stem) for day, _n, stem in logs if frontmatter(root_ / f"{stem}.md").get("status") == "active"]
    keepers = {stem for _day, stem in live[::-1][:max(keep, 1)]} | {stem for day, stem in live if day == today}
    kept = [stem for _day, stem in live if stem in keepers]
    archived: list[str] = []
    failed: list[tuple[str, str]] = []
    env = {"CONTEXT_ROOT": str(root_.parent), "CTX_STORE": ""}   # the adapter then passes --store <that root>
    for _day, stem in live:
        if stem in keepers:
            continue
        key = f"kit-health/{stem}"
        rc, out, err = sh([sys.executable, str(BIN / "ctx_adapter.py"), "ctx", "fm", key, "status", "archived"],
                          env=env, timeout=60)
        if rc == 0:
            archived.append(key)
        else:
            failed.append((key, both(out, err)[-200:] or f"exit {rc}"))
    return archived, [f"kit-health/{s}" for s in kept], failed


def pr_review_example_edited(example: Path | None = None) -> list[str]:
    """Keys in `pr-review/config.example.json` that no longer hold their placeholder shape (a leading `<`) —
    a sign the file itself was hand-edited instead of the seeded `.context/state/pr-review/config.json`
    (`docs/conventions.md`); editing the example changes nothing on this machine and shows up as a kit diff.
    `example` defaults to the kit's own copy; a test passes a throw-away one."""
    p = example if example is not None else KIT / "pr-review" / "config.example.json"
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(cfg, dict):
        return []
    edited = [k for k in ("sweep_repos",) if any(not str(x).startswith("<") for x in (cfg.get(k) or []))]
    # the facts it no longer carries (#48) — one put back by hand is an edit too
    return edited + [k for k in PR_REVIEW_FACT_KEYS if pr_review_key(cfg, k) is not None]


# config enums a pr-review config.json holds: dotted key -> allowed values (`approve_on_clean` may also be an object
# whose `.mode` is one of them). A value outside the set made a gate stay off with no warning (#776).
PR_REVIEW_ENUMS = {
    "auto_approve.mode": ("off", "shadow", "live"),
    "auto_comment.mode": ("off", "shadow", "live"),
    "auto_comment.approve_on_clean": ("off", "shadow", "live"),
    "auto_comment.on_stop": ("hold", "comment", "request_changes"),
    "walk.auto_dive": ("none", "warn", "all"),
}


def config_enum_errors(cfg: dict) -> list[str]:
    """One line per enum key of a pr-review config whose value is outside its allowed set (an absent key is fine).
    Lint and `submit-review.sh` agree: null and false read as off (jq's `//`), `approve_on_clean` may be an object
    whose `.mode` is read the same way. The retry window `auto_comment.approve_pending_hours` must be a positive number."""
    out = []
    for key, allowed in PR_REVIEW_ENUMS.items():
        val = pr_review_key(cfg, key)
        if key.endswith("approve_on_clean") and isinstance(val, dict):
            val = val.get("mode")
        if (val is None or val is False) and "off" in allowed:
            continue  # absent, null or false: the script's `// "off"`
        if val is None:
            continue
        if not isinstance(val, str) or val not in allowed:
            out.append(f"`{key}` is {json.dumps(val)} — must be one of {', '.join(allowed)}")
    hrs = pr_review_key(cfg, "auto_comment.approve_pending_hours")
    if hrs is not None and (isinstance(hrs, bool) or not isinstance(hrs, (int, float)) or hrs <= 0):
        out.append(f"`auto_comment.approve_pending_hours` is {json.dumps(hrs)} — must be a positive number (hours)")
    return out


_PLACEHOLDER = re.compile(r"<[^<>]+>")


def _placeholder_walk(node: object, path: str):
    """(dotted path, placeholder text) for every string under `node` that holds a `<...>` piece — lists, nested
    objects and per-repo overrides alike; a key starting with `_` is a note, not a value."""
    if isinstance(node, str):
        found = _PLACEHOLDER.findall(node)
        if found:
            yield path, " ".join(found)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _placeholder_walk(v, f"{path}[{i}]")
    elif isinstance(node, dict):
        for k, v in node.items():
            if not str(k).startswith("_"):
                yield from _placeholder_walk(v, f"{path}.{k}")


def config_placeholders(cfg: dict) -> list[str]:
    """One line per `<...>` piece left in any string under `auto_approve` (a half-edited `acme/<repo-a>` counts: the
    real repo is then missing from `require_bot_review` and is approved without its bot review). The line names the
    key and the placeholder text only. Nothing when `auto_approve.mode` is off or absent: a gate that is off reads none."""
    mode = pr_review_key(cfg, "auto_approve.mode")
    if not isinstance(mode, str) or mode == "off":
        return []
    return [f"`{path}` still holds the placeholder `{ph}` — replace it with the real value"
            for path, ph in _placeholder_walk(pr_review_key(cfg, "auto_approve"), "auto_approve")]


def config_date_warnings(cfg: dict, today: dt.date | None = None) -> list[str]:
    """In shadow mode: a `shadow_review_due` that is a past date, or no YYYY-MM-DD date at all (a placeholder is
    reported by `config_placeholders`). Nothing in any other mode."""
    if pr_review_key(cfg, "auto_approve.mode") != "shadow":
        return []
    due = pr_review_key(cfg, "auto_approve.shadow_review_due")
    if not isinstance(due, str) or _PLACEHOLDER.search(due):
        return []
    try:
        d = dt.date.fromisoformat(due.strip()) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", due.strip()) else None
    except ValueError:
        d = None
    if d is None:
        return ["`auto_approve.shadow_review_due` is not a YYYY-MM-DD date — the shadow review reminder cannot fire"]
    if d < (today or dt.date.today()):
        return [f"`auto_approve.shadow_review_due` {d.isoformat()} is past — review the shadow run, then go live or move the date"]
    return []


def config_placeholder_warnings(cfg: dict, today: dt.date | None = None) -> list[str]:
    """Every line of `config_placeholders` and `config_date_warnings`."""
    return config_placeholders(cfg) + config_date_warnings(cfg, today)


# keys a pr-review config.json no longer carries (#48): the scripts read them through `kit_profile.py review-facts`
# (the login from identity, the rest from github.* in the store) — a value left in the file is ignored
PR_REVIEW_FACT_KEYS = ("login", "owner", "bots", "auto_approve.owner_teams")


def pr_review_key(cfg: dict, dotted: str):
    """`cfg`'s value at a dotted key, None when absent."""
    cur: object = cfg
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def sandbox_detected(markers: list) -> bool:
    """True when any `kit.sandbox_markers` entry holds (#94): an absolute path that exists, or an environment variable
    that is set. The kit knows no sandbox product; a machine that runs in one names its own markers in the env store,
    and without markers there is no sandbox check (the `gh` reachability line above still warns)."""
    for mk in markers:
        mk = str(mk).strip()
        if mk and (os.path.exists(mk) if mk.startswith("/") else bool(os.environ.get(mk))):
            return True
    return False


_ENV_FILE_ASSIGN_RE = re.compile(r"^(?:export\s+)?(BATON|CLAUDE_PROJECT_DIR)=(.*)$")


def _env_file_path(raw: str) -> str | None:
    """The path an assignment's right-hand side names, or `None` when only a shell could tell: a line that
    does not split (an unbalanced quote), an empty value, a value a shell would expand (`$`, a backtick, a
    leading `~`) or a relative path. Only a literal absolute path is ever judged — or printed."""
    try:
        lex = shlex.shlex(raw, posix=True, punctuation_chars=True)  # `;`/`&&` end the value, `#` starts a comment
        lex.whitespace_split = True
        value = next(iter(lex), "")
    except ValueError:
        return None
    if not value.startswith("/") or "$" in value or "`" in value:
        return None
    return value


def env_file_wiring(r: Report) -> None:
    """`$CLAUDE_ENV_FILE` gone stale. Inside the `kit_profile.SESSION_ENV_BEGIN`/`SESSION_ENV_END` block the
    SessionStart hook replaces: a `BATON`/`CLAUDE_PROJECT_DIR` line whose path no longer exists (a workspace or
    install that moved or was removed since the hook last wrote it) — the next session start repairs it. Outside
    the block, which the hook never touches: any `BATON` line, and a `CLAUDE_PROJECT_DIR` line whose path is
    gone or that sits after the block (the file is sourced top to bottom, so it overrides the hook's value) —
    only deleting the line repairs those, so each gets that advice and no other. A begin marker without its end
    marker is no block: the hook does not replace what follows it. The file is `$CLAUDE_ENV_FILE`, else
    `$BATON_ENV_FILE` — the path the block itself exports (`kit_profile.SESSION_ENV_FILE_VAR`), because the
    Bash tool does not get the harness variable. Neither set, or the file missing or unreadable: no finding.
    A finding prints a value only when it is a literal absolute path (`_env_file_path`), never the rest of a
    line or the file's other content, which may hold secrets."""
    path = (os.environ.get("CLAUDE_ENV_FILE", "").strip()
            or os.environ.get("BATON_ENV_FILE", "").strip())
    if not path:
        return
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    in_block: set[int] = set()
    begin, block_end = None, -1
    for i, line in enumerate(lines):
        if begin is None and line == kit_profile.SESSION_ENV_BEGIN:
            begin = i
        elif begin is not None and line == kit_profile.SESSION_ENV_END:
            in_block.update(range(begin, i))
            begin, block_end = None, i
    for i, line in enumerate(lines):
        m = _ENV_FILE_ASSIGN_RE.match(line.strip())
        if not m:
            continue
        var, value = m.group(1), _env_file_path(m.group(2))
        shown = f"{var}={value}" if value else f"{var}=…"
        gone = value is not None and not Path(value).exists()
        if i in in_block:
            if gone:
                r.add(WARN, "machine", f"the session env file `{path}` exports `{shown}`, which does not exist "
                      "— start a new session to let the SessionStart hook refresh it")
            continue
        overrides = 0 <= block_end < i
        if var == "BATON" or gone or overrides:
            r.add(WARN, "machine", f"the session env file `{path}` carries `{shown}` outside the session-env "
                  "block" + (", and the path does not exist" if gone else "")
                  + (", after the block, so it overrides the hook's value" if overrides else "")
                  + " — delete the stray line, the hook only replaces the block")


def sync_wiring(r: Report) -> None:
    """§ 4's context-sync row (#515): what `ctx_sync.py status` says about the store's git sync — a conflict or a
    rebase left half-done is an error, work not pushed a warning, a git store with the sync switched off a warning."""
    rc, out, err = sh([sys.executable, str(BIN / "ctx_sync.py"), "status"], timeout=60)
    line = (out or err).splitlines()[-1] if (out or err) else ""
    if rc != 0 or not line:
        r.add(WARN, "machine", f"context sync: `ctx_sync.py status` did not answer ({line or err[:200] or f'exit {rc}'})")
        return
    if line.startswith("off ("):
        if "context.sync: off" in line and (ctx() / ".git").exists():
            r.add(WARN, "machine", "context sync: the store is a git repository but `context.sync` is `off` — nothing commits or "
                  "pushes your context; `kb.py config-set context.sync auto` turns it on (docs/context-sync.md)")
        else:
            r.add(OK, "machine", f"context sync: {line}")
        return
    if "conflict" in line or "REBASE IN PROGRESS" in line:
        r.add(ERR, "machine", f"context sync: {line}")
    elif "uncommitted" in line or re.search(r"\b[1-9]\d* ahead\b", line):
        r.add(WARN, "machine", f"context sync: work not pushed yet — `make -C $BATON/context-db context-sync` ({line})")
    else:
        r.add(OK, "machine", f"context sync: {line}")


def memory_wiring(r: Report) -> None:
    """§ 4's auto-memory row: `memory-prune`'s read-only check. Past its budget or holding a secret-shaped value
    (exit 1) one WARN naming `/memory-prune` and which of the two; within 10 % of the budget (a `NEAR_BUDGET` finding,
    exit 0) a WARN too, so the prune runs before the overflow instead of after it; otherwise an OK line with the
    summary; no memory dir (exit 2) is the symlink row's business, so a plain line."""
    rc, out, err = sh([sys.executable, str(KIT / "skills" / "memory-prune" / "memory_check.py")], timeout=60)
    line = (out or err).splitlines()[0] if (out or err) else ""
    if rc == 1:
        secrets = sum(1 for x in (out or "").splitlines() if x.startswith("SECRET "))
        why = ((["over budget"] if "OVER BUDGET" in line else [])
               + ([f"holds {secrets} secret-shaped value(s)"] if secrets else []))
        r.add(WARN, "machine", f"auto-memory {' and '.join(why) or 'needs a prune'} — run `/memory-prune` "
                               f"({line.removeprefix('memory-check: ')})")
    elif rc == 0 and any(x.startswith("NEAR_BUDGET ") for x in (out or "").splitlines()):
        r.add(WARN, "machine", f"auto-memory near its index budget — run `/memory-prune` before the next session's "
                               f"notes push it over ({line.removeprefix('memory-check: ')})")
    elif rc == 0:
        r.add(OK, "machine", f"auto-memory within budget ({line.removeprefix('memory-check: ')})")
    elif rc == 2:
        r.raw(f"- auto-memory: {line.removeprefix('memory-check: ') or 'no memory dir'}")
    else:
        r.add(WARN, "machine", f"auto-memory: `memory_check.py` did not answer ({line or f'exit {rc}'})")


REPO_SKILL_WAITS = {  # why a skill of a named repo is not linked
    "missing": "not linked (a session start does it; when it cannot, `hooks.log` in the scratch dir says why)",
    "taken": "not linked, `.claude/skills` holds something else under that name (another skill, a dead link, or a folder "
             "with a file added beside the links): rename or delete it there",
}


def repo_skills_wiring(r: Report, ws: Path | None = None) -> None:
    """§ 4's repo-skill rows: which skills of which repos a session start has linked into the workspace's
    `.claude/skills` (`kit_profile.link_repo_skills`), so the user sees what every session at the root loads. One ERR
    per skill that should not be there, linked from a repo that `skills.link_repos` does not name: a session start takes
    it away, so it could not, or the setting changed since. All else is a plain line, never a finding: a link there that
    leads anywhere else, the skills of a named repo that are not linked and why, a named repo with none to link, and the
    repos with skills that the setting does not name, with the command that names them. A malformed setting is
    kit-verify's error (§ 1). Nothing is said on a clone install, where the hook does not apply."""
    ws = (root() if ws is None else ws).resolve()
    if not kit_profile.repo_skills_applicable(ws):
        return
    shown = kit_profile.shown_name
    dst = ws / ".claude" / "skills"
    names, _problem = kit_profile.named_repos(ws)
    wanted, linked = kit_profile.repo_skills(ws, names), kit_profile.linked_skills(ws)
    listed: dict[str, list[str]] = {}
    foreign: list[str] = []
    for entry in sorted(dst.glob("*")):
        source = os.path.realpath(entry / "SKILL.md")
        skill = linked.get(entry) or kit_profile.repo_skill_dir(os.path.dirname(source), ws)
        repo = skill.parts[-4] if skill else ""
        if skill and repo not in names:
            r.add(ERR, "machine", f"repo skills: `{shown(entry.name)}` in `.claude/skills` should not be there: it is linked "
                  f"from `{shown(repo)}`, a repo that `skills.link_repos` does not name — delete it (a session start does so "
                  "too, but not through a symlink, nor to a folder that holds more than links)")
        elif entry in linked and (repo, skill) in wanted:
            listed.setdefault(repo, []).append(f"`{shown(entry.name)}`")
        elif not skill and (entry.is_symlink() or (entry / "SKILL.md").is_symlink()):
            foreign.append(f"`{shown(entry.name)}` → `{json.dumps(source)}`")
    if listed:
        r.add(OK, "machine", f"repo skills: {sum(map(len, listed.values()))} linked into `.claude/skills` — "
              + "; ".join(f"`{shown(repo)}`: {', '.join(found)}" for repo, found in sorted(listed.items())))
    if foreign:
        r.raw(f"- repo skills: other links in `.claude/skills`, which no session start touches: {', '.join(foreign)}")
    waiting: dict[str, list[str]] = {}
    for repo, skill in wanted:
        if skill not in linked.values():
            why = "taken" if os.path.lexists(dst / skill.name) else "missing"
            waiting.setdefault(why, []).append(f"`{shown(skill.name)}` in `{shown(repo)}`")
    for why, found in sorted(waiting.items()):
        r.raw(f"- repo skills: {REPO_SKILL_WAITS[why]}: {', '.join(found)}")
    without = [f"`{shown(repo)}`" for repo in names if repo not in {repo for repo, _skill in wanted}]
    if without:
        r.raw(f"- repo skills: named in `skills.link_repos`, but with no skill to link in this workspace: {', '.join(without)}")
    others: dict[str, int] = {}
    for repo, _skill in kit_profile.repo_skills(ws):
        if repo not in names:
            others[repo] = others.get(repo, 0) + 1
    if others:
        r.raw("- repo skills: " + ", ".join(f"`{shown(repo)}` ({n})" for repo, n in others.items()) + " — skills of repos "
              "that `skills.link_repos` does not name: a session sees them only once it works in that repo. To link those "
              "of a repo you trust, name it (the command sets the whole list, so take out what you do not want): "
              f"`{kit_profile.name_repos_command(ws, names + list(others))}`")


def agent_tools_wiring(r: Report, ws: Path | None = None) -> None:
    """§ 4's agent rows (#809): the workspace-level `review-runner` and `triage` files setup renders with a `tools:`
    allow-list from the env store (`kit_profile.agent_render_findings`). ERR when a rendered list lacks an MCP id the
    store names; WARN when a file is missing, is the workspace's own, or was rendered from another kit version; a clone
    install is one OK line — nothing is rendered there."""
    ws = root() if ws is None else ws
    try:
        rows = kit_profile.agent_render_findings(ws, KIT)
    except (OSError, ValueError, UnicodeDecodeError, SystemExit) as e:  # kb.py exits on a malformed store
        r.add(WARN, "machine", f"agents: the rendered agent files could not be checked: {e}")
        return
    for level, text in rows:
        r.add({"ok": OK, "warn": WARN, "err": ERR}[level], "machine", text)


def pr_review_config_check(r: Report) -> None:
    """Section 4: the workspace pr-review config — fact keys left in it, unresolved facts, sweep_repos, enum values (ERR)."""
    prc = pr_review_home() / "config.json"
    org = kit_profile.get("github.org") or ""
    if prc.is_file():
        try:
            c = json.loads(prc.read_text(encoding="utf-8"))
            stale = [k for k in PR_REVIEW_FACT_KEYS if pr_review_key(c, k) is not None]
            if stale:
                r.add(WARN, "machine", f"`{rel(prc)}` still carries {', '.join(f'`{k}`' for k in stale)} — "
                      "ignored: the scripts read the login, `github.org`, `github.bots` and `github.owner_teams` through "
                      "`kit_profile.py review-facts`; move a value the store lacks there, then delete the key")
            enum_bad = config_enum_errors(c) if isinstance(c, dict) else []
            for line in enum_bad:
                r.add(ERR, "machine", f"pr-review config: unknown enum value: {line}")
            ph_lines = config_placeholders(c) if isinstance(c, dict) else []
            date_lines = config_date_warnings(c) if isinstance(c, dict) else []
            ph_warn = ph_lines + date_lines
            # live mode approves unattended: a placeholder there (an unlisted repo skips its bot review) is an error
            live = isinstance(c, dict) and pr_review_key(c, "auto_approve.mode") == "live"
            for line in ph_lines:
                r.add(ERR if live else WARN, "machine", f"pr-review config: {line}")
            for line in date_lines:
                r.add(WARN, "machine", f"pr-review config: {line}")
            missing = kit_profile.review_facts_missing(kit_profile.review_facts(), ["login", "owner"])
            for line in missing:
                r.add(WARN, "machine", f"pr-review: {line}")
            bad = [x for x in c.get("sweep_repos", []) if org and not x.startswith(org + "/")]
            if bad:
                r.add(WARN, "machine", f"pr-review config `sweep_repos` outside `{org}/`: {', '.join(bad)}")
            if not stale and not missing and not bad and not enum_bad and not ph_warn:
                r.add(OK, "machine", f"pr-review config holds tuning only; its facts resolve (`owner` = `{org}`)")
        except json.JSONDecodeError:
            r.add(ERR, "machine", f"`{rel(prc)}` is not valid JSON")
    else:
        r.add(WARN, "machine", f"`{rel(prc)}` missing — " + ("copy `pr-review/config.example.json` into that directory (`PR_REVIEW_HOME` is set; setup.sh seeds only the default one)" if os.environ.get("PR_REVIEW_HOME") else "`sh $BATON/setup.sh` seeds it"))


def sec_machine(r: Report) -> str:
    r.h("4 · This machine — wiring")
    envname = kit_profile.name()
    identity_wiring(r)
    seed_wiring(r)
    autocompact_wiring(r)
    env_file_wiring(r)
    sync_wiring(r)
    memory_wiring(r)
    repo_skills_wiring(r)
    agent_tools_wiring(r)
    if not (ENV / "config.json").is_file():
        r.add(ERR, "machine", "no configuration at all — `python3 $BATON/context-db/bin/kb.py init --blank`")
    elif kit_profile.env_config().get("environment"):
        r.add(OK, "machine", f"active environment `{envname}` from the env store")
    else:
        r.add(WARN, "machine", f"the env store names no `environment` — defaulting to `{envname}`; `kb.py config-set environment <name>` fixes it")
    claude_md = root() / "CLAUDE.md"
    env_doc = ctx() / "reference" / "environment.md"
    if not claude_md.is_file():
        r.add(ERR, "machine", "root `CLAUDE.md` missing — `sh $BATON/setup.sh` seeds it")
    else:
        text = claude_md.read_text(encoding="utf-8", errors="replace")
        imp_ws = re.search(r"^@\.claude/WORKSPACE\.md\s*$", text, re.M)
        ws_file = (root() / ".claude" / "WORKSPACE.md").is_file()
        hook = kit_profile.mode_hint("workspace_md", kit_profile.install_mode(KIT)) == "hook"  # #34: from the mode table
        if imp_ws and not ws_file:
            # the import line alone is not wiring: a missing target loads nothing, silently (#3)
            r.add(ERR, "machine", "CLAUDE.md imports `@.claude/WORKSPACE.md` but the file is missing — "
                  + ("remove the line: the plugin's SessionStart hook injects WORKSPACE.md" if hook
                     else "the kit's always-on rules are NOT loaded"))
        elif imp_ws:
            r.add(OK, "machine", "CLAUDE.md imports `@.claude/WORKSPACE.md`")
        elif hook and not ws_file and (ctx() / "reference" / "env").is_dir():
            r.add(OK, "machine", "WORKSPACE.md comes from the plugin's SessionStart hook (`kit_profile.py workspace-rules`) — no import needed")
        else:
            r.add(ERR, "machine", "CLAUDE.md does not import `@.claude/WORKSPACE.md`")
        imp_env = re.search(r"^@\.context/reference/environment\.md\s*$", text, re.M)
        if env_doc.is_file() and imp_env:
            r.add(OK, "machine", "CLAUDE.md imports `@.context/reference/environment.md`")
        elif env_doc.is_file():
            r.add(WARN, "machine", "`.context/reference/environment.md` exists but CLAUDE.md does not import it — its rules are not loaded")
        elif imp_env:
            r.add(ERR, "machine", "CLAUDE.md imports `@.context/reference/environment.md` but the doc is missing — seed it from `$BATON/environment-template/environment.md`")
        else:
            r.add(WARN, "machine", "no `.context/reference/environment.md` — the environment's prose (repos, venues, capabilities) is not written down; seed it from `$BATON/environment-template/environment.md`")
    if LEGACY_PROFILES.exists():  # the one legacy line kept
        r.add(WARN, "machine", "legacy `.claude/profiles/` present → delete it (`rm -rf .claude/profiles`; the layer retired 2026-09-25, nothing reads it)")
    mk = root() / "Makefile"
    mk_inc = mk.is_file() and re.search(r"^include \.claude/workspace\.mk", mk.read_text(errors="replace"), re.M)
    mode = kit_profile.install_mode(KIT)
    uses_mk = kit_profile.mode_hint("makefile", mode)  # #34: only a clone includes workspace.mk
    if mk_inc and not (root() / ".claude" / "workspace.mk").is_file():
        r.add(ERR, "machine", "root Makefile does `include .claude/workspace.mk` but the file is missing — every `make` in the "
              "workspace fails" + ("" if uses_mk else "; remove the line (its targets drive a `.claude/` clone)"))
    elif mk_inc:
        r.add(OK, "machine", "root Makefile includes `.claude/workspace.mk`")
    elif not uses_mk:
        r.add(OK, "machine", f"no `workspace.mk` include — not used on a {'plugin install' if mode == 'plugin' else 'dev checkout'} "
              "(its targets drive a `.claude/` clone)")
    else:
        r.add(WARN, "machine", "root Makefile missing or without `include .claude/workspace.mk` (no `make claude_sync` / `sign*`)")
    if (ctx() / "README.md").is_file():
        r.add(OK, "machine", "`.context/README.md` present")
    else:
        r.add(WARN, "machine", "`.context/README.md` missing — `sh $BATON/setup.sh` seeds it")
    slug = kit_profile.harness_project_slug(str(root()))
    hm = Path.home() / ".claude" / "projects" / slug / "memory"
    if hm.is_symlink() and hm.resolve() == (ctx() / "memory").resolve():
        r.add(OK, "machine", "harness memory dir → `.context/memory` symlink")
    else:
        r.add(WARN, "machine", "harness memory dir is not a symlink to `.context/memory` — `sh $BATON/setup.sh`")
    pr_review_config_check(r)
    edited = pr_review_example_edited()
    if edited:
        r.add(WARN, "machine", f"`pr-review/config.example.json` {', '.join(edited)} no longer look(s) like the "
              "kit's placeholder shape — editing the example changes nothing on this machine; edit "
              f"`{rel(pr_review_home() / 'config.json')}` instead (`docs/conventions.md`)")
    for tool in ("git", "make", "python3", "gh", "jq"):
        if shutil.which(tool):
            r.add(OK, "machine", f"CLI `{tool}` present")
        else:
            lvl = ERR if tool in ("git", "make", "python3") else WARN
            r.add(lvl, "machine", f"CLI `{tool}` missing" + (" — `pr-scan.sh` / `pr-watch.sh` need it" if tool in ("gh", "jq") else ""))
    if shutil.which("gh"):
        # exactly the way every kit script calls gh: a native login first, else github.sandbox_token_prefix when set
        pref = kit_profile.gh_token_prefix()
        rc, out, _ = sh(["gh", "api", "user", "--jq", ".login"], env=kit_profile.gh_env(), timeout=30)
        how = f"`{pref[0]}` placeholder from `github.sandbox_token_prefix`" if pref and not os.environ.get(pref[0]) else "native login"
        if rc == 0 and out and not out.startswith("gh:"):
            r.add(OK, "machine", f"GitHub API reachable via `gh` ({how})")
        else:
            r.add(WARN, "machine", f"GitHub API not reachable via `gh` ({how}) — offline, not logged in (`gh auth login`), "
                  "or a wrong `github.sandbox_token_prefix` (empty on a host whose gh is logged in; the placeholder "
                  "`NAME=value` in a sandbox whose proxy injects the token)")
        in_sandbox = sandbox_detected(kit_profile.get("kit.sandbox_markers") or [])
        if in_sandbox and not kit_profile.configured_token_prefix() and not os.environ.get("GH_TOKEN"):
            r.add(WARN, "machine", "sandbox detected but `github.sandbox_token_prefix` is empty — gh refuses to run without a "
                  "token there: `kb.py config-set github.sandbox_token_prefix <NAME=value>`")
    systems = kit_profile.get("systems") or {}
    enabled = [k for k, v in systems.items() if v]
    r.raw(f"- systems enabled in `{envname}`: {', '.join(enabled) or 'none'}")
    if systems.get("aws_sso"):
        if shutil.which("aws"):
            # profile: the env-store fact `aws.profile kit-health` when set, else bare — bare honours
            # AWS_PROFILE / [default]; a machine with only named SSO profiles sets the fact once
            prof = kb.get("aws", "profile", "kit-health")
            cmd = ["aws", "sts", "get-caller-identity"] + (["--profile", prof] if prof else [])
            rc, _, _ = sh(cmd, timeout=30)
            shown = f"`aws sts get-caller-identity{' --profile ' + prof if prof else ''}`"
            hint = "" if prof or rc == 0 else " (no profile — `/env-init aws.profile kit-health` on a machine with named SSO profiles)"
            r.add(OK if rc == 0 else WARN, "machine", "aws_sso: " + shown + (" OK" if rc == 0 else " failed — `aws-sso-login` skill before stage/prod checks" + hint))
        else:
            r.add(WARN, "machine", "aws_sso enabled but the `aws` CLI is missing")
    if systems.get("signed_commits"):
        # the queue lives in the workspace (#7); the kit's own `sign-queue/` is where a pre-#7 kit left jobs
        sq = ctx() / "state" / "sign-queue"
        pending = len(list(sq.glob("*.sh"))) if sq.is_dir() else 0
        r.add(OK, "machine", f"signed_commits: queue `.context/state/sign-queue/` " + (f"({pending} pending)" if sq.is_dir()
              else "not created yet (the first enqueue creates it)"))
        legacy = [p for p in (KIT / "sign-queue").glob("*.sh*")] if (KIT / "sign-queue").is_dir() else []
        if legacy:
            r.add(WARN, "machine", f"signed_commits: {len(legacy)} job(s) left in the kit's old `sign-queue/` — `make sign_list` moves them")
    if systems.get("lattice"):
        # Lattice has no connector (SSO web form): the self-assessment skill reads the Lattice bot DM
        # through Slack and hands the user a paste-ready block. Wiring = Slack on + the DM id set.
        if not systems.get("slack"):
            r.add(WARN, "machine", "lattice: enabled but `systems.slack` is off — the self-assessment skill reads the Lattice bot DM through Slack")
        elif identity_set("WORKSPACE_SLACK_LATTICE_DM"):
            r.add(OK, "machine", "lattice: paste-block flow — `WORKSPACE_SLACK_LATTICE_DM` set (plugin option or settings.local.json; no connector to probe)")
        else:
            r.add(WARN, "machine", "lattice: `WORKSPACE_SLACK_LATTICE_DM` unset (`/plugin configure ai-baton` or settings.local.json) — the self-assessment skill cannot read the Lattice bot DM")
    mcp = [k for k in kb.MCP_BACKED if systems.get(k)]  # kb.py owns the list, beside kb.SYSTEMS
    if mcp:
        r.raw(f"- MCP-backed systems ({', '.join(mcp)}): not probeable from a shell — the skill's step 3 checks the servers are connected in this session")
    disk_wiring(r)
    scratch_wiring(r)
    zombie_wiring(r)
    return envname


# ── 5. engine ───────────────────────────────────────────────────────────────────────────────
def sec_engine(r: Report, stamping: bool = False) -> None:
    r.h("5 · Engine — smoke")
    # read-only: `make verify` never writes; a stale INDEX.md is a WARN with the fix named, not a silent rewrite of
    # the live DB — `--stamp` regenerates it after the stamp doc is written
    rc, out, err = sh(["make", "-C", str(KIT / "context-db"), "-s", f"CONTEXT={ctx()}", "verify"], timeout=300)
    # verify.py's problem list follows its `FAIL —` header; the ⚠ oversized-doc notes above it are `- ` lines too
    tail = err.split("FAIL —", 1)[1] if "FAIL —" in err else ""
    problems = [ln.strip()[2:] for ln in tail.splitlines() if ln.strip().startswith("- ")]
    if rc == 0:
        r.add(OK, "engine", "`make verify` on the live `.context/`: " + (out.splitlines()[-1] if out else "OK"))
        # verify passes with warnings on stderr (a doc or an index over its budget): one WARN row per `⚠` line,
        # with the `  - <path>: …` lines under it folded in — the row names what to trim
        lines = err.splitlines()
        for i, ln in enumerate(lines):
            if not ln.startswith("⚠ "):
                continue
            items = []
            for nxt in lines[i + 1:]:
                if not nxt.startswith("  - "):
                    break
                items.append(nxt[4:].strip())
            r.add(WARN, "engine", ln[2:].strip() + (" " + "; ".join(items) if items else ""))
    elif problems and all("INDEX.md is stale" in p for p in problems):
        r.add(WARN, "engine", "`.context/INDEX.md` is stale — `make -C $BATON/context-db index`" +
              (" (this run re-indexes after the stamp)" if stamping else " (a `--stamp` run does it; a plain run never writes the DB)"))
    else:
        r.add(ERR, "engine", "`make verify` failed:\n```\n" + both(out, err)[-1500:] + "\n```")
    for label, env in [(f"{kit_profile.name()} (env store)", {})]:
        rc1, doms, _ = sh([sys.executable, str(BIN / "kit_profile.py"), "domains"], env=env)
        rc2, tz, _ = sh([sys.executable, str(BIN / "kit_profile.py"), "tz"], env=env)
        rc3, kind, _ = sh([sys.executable, str(BIN / "kit_profile.py"), "get", "tracker.kind"], env=env)
        rc4, _, _ = sh([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import verify, session_stats",
                        str(BIN)], env=env)
        if rc1 == rc2 == rc3 == rc4 == 0:
            r.add(OK, "engine", f"`{label}` loads: tracker `{kind}`, tz `{tz}`, domains {doms.split() or '[]'}")
        else:
            r.add(ERR, "engine", f"`{label}` does not load cleanly (kit_profile/verify/session_stats import)")
        with tempfile.TemporaryDirectory(prefix="kit-health-") as tmp:
            scratch = Path(tmp)
            first = (doms.split() or ["reference"])[0]
            for d in doms.split():
                (scratch / d).mkdir(parents=True, exist_ok=True)
            failed = []
            for t in ("epic", "reference", "repo", "meeting", "1on1", "oncall", "self-assessment", "pr-review", "log"):
                env2 = dict(env, CONTEXT_ROOT=str(scratch), TYPE=t, DOMAIN=first, SLUG=f"smoke-{t}", TITLE=f"smoke {t}")
                rc, out, err = sh(["sh", str(BIN / "new.sh")], env=env2)
                if rc != 0:
                    failed.append(f"{t}: {(err or out).splitlines()[-1] if (err or out) else rc}")
            if failed:
                r.add(ERR, "engine", f"`{label}`: new.sh failed for " + "; ".join(failed))
            else:
                r.add(OK, "engine", f"`{label}`: new.sh scaffolds all 9 doc types")
                new_doc_takes_a_write(r, first, env)
    rc, out, err = sh([sys.executable, str(BIN / "kb.py"), "list"])
    r.add(OK if rc == 0 else ERR, "engine", "`kb.py list` " + ("reads the env store" if rc == 0 else f"failed: {both(out, err)[-300:]}"))
    ctx_store(r)
    ctx_pin_check(r)
    template_override_check(r)


def new_doc_takes_a_write(r: Report, domain: str, env: dict) -> None:
    """§5: an epic `new.sh` scaffolds into an already adopted scratch store takes a `ctx log` with no migration first
    (#692: a doc behind its type's schema version is refused MIGRATION_PENDING). The store is adopted while still
    empty, since `adopt` itself migrates every doc it finds; no ctx installed is `ctx_store`'s finding, not this one's."""
    with tempfile.TemporaryDirectory(prefix="kit-health-store-") as tmp:
        scratch = Path(tmp)
        (scratch / domain).mkdir(parents=True)
        env2 = dict(env, CONTEXT_ROOT=str(scratch), CTX_NO_WALK="1", CTX_STORE="")
        rc, out, err = sh([sys.executable, str(BIN / "ctx_adapter.py"), "adopt"], env=env2, timeout=300)
        if rc == 1:
            return
        if rc != 0:
            r.add(WARN, "engine", f"new-doc write smoke skipped: `ctx_adapter.py adopt` on a scratch store exited {rc}: "
                                  f"{both(out, err)[-300:]}")
            return
        rc, out, err = sh(["sh", str(BIN / "new.sh")],
                          env=dict(env2, TYPE="epic", DOMAIN=domain, SLUG="smoke-epic", TITLE="smoke epic"))
        if rc != 0:
            r.add(ERR, "engine", f"new.sh failed to scaffold an epic into an adopted store: {both(out, err)[-300:]}")
            return
        rc, out, err = sh([sys.executable, str(BIN / "ctx_adapter.py"), "ctx", "log", f"{domain}/smoke-epic",
                           "kit-health smoke"], env=env2)
        if rc == 0:
            r.add(OK, "engine", "a fresh `make new` epic takes a `ctx log` with no migration")
        else:
            r.add(ERR, "engine", "a fresh `make new` epic refuses a `ctx log` (a missing `schema_version` reads "
                                 f"MIGRATION_PENDING): {(both(out, err).strip().splitlines() or [f'exit {rc}'])[-1][-300:]}")


def ctx_pin_check(r: Report) -> None:
    """The ctx at the adapter's pin must itself answer `ctx --version` with the API `ctx_adapter.py version`'s
    second line names (`ctx_adapter.CTX_API`) — a machine whose cached install predates a pin bump, or whose
    `KIT_CTX` override points at an unrelated build, would otherwise drift from what the hooks (the PreToolUse
    deny, `validate --changed --adopt`) assume without kit-health ever saying so. Read-only: `where` finds the
    pinned executable (never installs it), then `<ctx> --version` is run directly — no adopted store needed.

    Once the api matches, the release and wheel digest `install` recorded for this copy (`ctx_adapter.py pin`, read
    from the record beside the pinned `ctx` — never a second download, so this stays offline too) must equal
    `version`'s first line and its `sha256` line: a copy with no record (fetched before this check, or by hand)
    or with another version or digest (the pin was bumped since this was fetched) warns to reinstall. Skipped
    under `KIT_CTX`: that record describes the pinned cache, not whatever override is actually in use."""
    adapter = "python3 $BATON/context-db/bin/ctx_adapter.py"
    fix = f"`{adapter} install && {adapter} adopt`"
    rc, out, err = sh([sys.executable, str(BIN / "ctx_adapter.py"), "version"])
    lines = out.splitlines()
    want_version = lines[0].strip() if rc == 0 and lines else ""
    want = next((ln.split(" ", 1)[1] for ln in lines if ln.startswith("api ")), "")
    want_sha = next((ln.split(" ", 1)[1].strip() for ln in lines if ln.startswith("sha256 ")), "")
    if rc != 0 or not want:
        r.add(ERR, "engine", f"`{adapter} version` failed: {both(out, err)[-300:]}")
        return
    rc, out, err = sh([sys.executable, str(BIN / "ctx_adapter.py"), "where"])
    if rc != 0:
        r.add(WARN, "engine", f"ctx pin: not installed — {fix}")
        return
    ctx_path = out.strip()
    rc, out, err = sh([ctx_path, "--version"])
    if rc != 0:
        r.add(WARN, "engine", f"ctx pin: `{ctx_path} --version` failed: {both(out, err)[-300:]} — {fix}")
        return
    m = re.search(r"\bapi\s+(\d+)\b", out)
    got = m.group(1) if m else ""
    if got != want:
        # `install` keeps a usable pinned copy and KIT_CTX overrides the pin, so the plain fix would not clear this
        if os.environ.get("KIT_CTX", "").strip():
            how = f"`KIT_CTX` points at it — unset it, or point it at a ctx that reports api {want}"
        else:
            how = f"remove `{Path(ctx_path).parent}` (a stale copy at the pin), then {fix}"
        r.add(WARN, "engine", f"ctx pin: `{ctx_path} --version` reports api {got or 'none'}, the adapter expects "
                              f"api {want} — {how}")
        return
    base = f"ctx pin: `{ctx_path} --version` reports api {want}"
    if os.environ.get("KIT_CTX", "").strip():
        r.add(OK, "engine", base)
        return
    if not want_sha:
        r.add(WARN, "engine", f"{base}; the adapter pins no wheel digest (`CTX_WHEEL_SHA256` is empty), so no "
                              "install can be verified — set it beside `CTX_VERSION` in ctx_adapter.py")
        return
    # `install` returns a usable pinned copy untouched (no new fetch, no new record): removing it comes first
    refetch = f"remove `{Path(ctx_path).parent}` (the copy at the pin), then {fix}"
    rc, out, err = sh([sys.executable, str(BIN / "ctx_adapter.py"), "pin"])
    if rc != 0:
        r.add(WARN, "engine", f"{base}; no wheel digest recorded for this install (fetched before this check) — "
                              f"{refetch}")
        return
    info = dict(ln.split(" ", 1) for ln in out.splitlines() if " " in ln)
    got_version, got_sha = info.get("version", "").strip(), info.get("sha256", "").strip()
    if (got_version, got_sha) != (want_version, want_sha):
        r.add(WARN, "engine", f"{base}; this install is {got_version or '?'} from a wheel with sha256 "
                              f"{got_sha or '?'}, the adapter now pins {want_version} with sha256 {want_sha} — "
                              f"{refetch}")
    else:
        r.add(OK, "engine", f"{base}, {got_version} wheel sha256 {got_sha} verified")


def store_behind_warn(adapter: str) -> str:
    """The one WARN text for a store whose recorded settings/types digest is stale or missing (`adopt --check`
    exit 6) — also added alongside the findings WARN when exit 3's stdout carries a `behind: ` line too (a
    store can be both at once; neither code hides the other, see `ctx_adapter.py`'s own precedence)."""
    return (f"store behind: `.context/`'s settings or types predate the kit's — `{adapter} adopt` "
            f"(records a fresh digest, brings the store's settings/types forward)")


def store_drift_warn(adapter: str, out: str) -> str:
    """The WARN text for a store whose own `ctx-store.json` carries a `resolve` rule other than the one the kit
    derives (`adopt --check` exit 7, or `drift:` lines next to exit 3): `ctx resolve <key>` answers NO_SUCH_DOC
    there. Quotes the adapter's `drift:` lines (their own trailing advice cut) and names the remedy — a plain
    `adopt` is not it when the store's `ctx-store.json` was edited here, since `init --upgrade` keeps that file."""
    drift = [ln.split(" — `", 1)[0] for ln in out.splitlines() if ln.startswith("drift: ")]
    return (f"store resolve rule drifted: `ctx resolve <key>` misses the context doc —\n```\n"
            + "\n".join(drift[:10]) + f"\n```\n`{adapter} adopt` rewrites the rule; when the store's `ctx-store.json` was "
            f"kept (edited here), `{adapter} adopt --replace` takes the derived one")


def ctx_store(r: Report) -> None:
    """Is `.context/` an adopted ctx store? Read-only (`ctx_adapter.py adopt --check`): the hooks validate, audit and
    deny direct writes only on an adopted store, so a store that is not is a finding with the one-time fix."""
    adapter = "python3 $BATON/context-db/bin/ctx_adapter.py"
    rc, out, err = sh([sys.executable, str(BIN / "ctx_adapter.py"), "adopt", "--check"], timeout=300)
    first = (out.splitlines() or [""])[0]
    if rc == 0:
        r.add(OK, "engine", f"ctx-store: `.context/` is an adopted store ({first.split(': ', 1)[-1]})")
    elif rc == 1:
        r.add(WARN, "engine", f"ctx-store is not installed, so writes under `.context/` are neither validated nor audited — "
                              f"`{adapter} install && {adapter} adopt`")
    elif rc == 4:
        r.add(WARN, "engine", f"store not adopted: `.context/` is not a ctx store, so the hooks neither validate nor route "
                              f"writes through ctx — `{adapter} adopt` (`ctx init`; a store file you changed is kept)")
    elif rc == 7:
        r.add(WARN, "engine", store_drift_warn(adapter, out))
        if any(ln.startswith("behind: ") for ln in out.splitlines()):
            r.add(WARN, "engine", store_behind_warn(adapter))  # drift wins the exit code; the store can be behind too
    elif rc == 6:
        r.add(WARN, "engine", store_behind_warn(adapter))
    elif rc == 5:
        kept = [ln[len("differs: "):].split(" — ", 1)[0] for ln in out.splitlines() if ln.startswith("differs: ")]
        named = ", ".join(f"`{f}`" for f in kept) if kept else "a store file"
        r.add(OK, "engine", f"ctx-store: `.context/` is an adopted store; {named} was edited here and kept — "
                            f"`{adapter} adopt --replace` would take the kit's copy instead")
    elif rc == 3:
        found = [ln[len("finding: "):] for ln in out.splitlines() if ln.startswith("finding: ")]
        r.add(WARN, "engine", f"ctx validate: {len(found)} finding(s) in the store — fix each with the ctx tools:\n```\n"
                              + "\n".join(found[:10]) + "\n```")
        if any(ln.startswith("behind: ") for ln in out.splitlines()):
            r.add(WARN, "engine", store_behind_warn(adapter))  # findings (exit 3) must not hide a store that is also behind
        if any(ln.startswith("drift: ") for ln in out.splitlines()):
            r.add(WARN, "engine", store_drift_warn(adapter, out))  # ... nor one whose resolve rule drifted
    else:
        r.add(ERR, "engine", f"`ctx_adapter.py adopt --check` failed: {both(out, err)[-300:]}")


def template_override_check(r: Report) -> None:
    """§5: an environment's `_templates/<type>.md` override (`kit_profile.template`, which `new.sh` prefers
    over the engine template) must not drop a `## ` heading its type declares in `sections` — the engine
    template guarantees every one; a hand-edited override can silently lose one, or carry one twice (the
    store refuses a doc with a repeated heading). No override at all: no line (the common machine ships none);
    one that keeps every declared section once: an OK line."""
    for type_path in sorted(type_template.TYPES_DIR.glob("*.json")):
        kind = type_path.stem
        sections, _log_section = type_template.type_sections(type_path)
        if not sections:
            continue
        override = kit_profile.template(kind)
        if override is None:
            continue
        try:
            text = override.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            r.add(WARN, "engine", f"`{rel(override)}` cannot be read ({e}) — the `{kind}` sections were not checked")
            continue
        missing = type_template.missing_sections(sections, text)
        repeated = type_template.repeated_sections(sections, text)
        if missing:
            r.add(WARN, "engine", f"`{rel(override)}` drops {', '.join(missing)} that `{kind}` requires — "
                  "restore the heading(s), or delete the override to fall back to the engine template")
        if repeated:
            r.add(WARN, "engine", f"`{rel(override)}` has {', '.join(repeated)} more than once — a `{kind}` doc "
                  "made from it fails `ctx validate`: keep one heading, or delete the override to fall back to "
                  "the engine template")
        if not missing and not repeated:
            r.add(OK, "engine", f"`{rel(override)}` keeps every section `{kind}` requires")


# ── 6. stamp ────────────────────────────────────────────────────────────────────────────────
def read_health(envname: str) -> dict[str, str]:
    p = health_path(envname)
    return frontmatter(p) if p.is_file() else {}


def sec_stamp(r: Report, active: str) -> None:
    r.h("6 · Stamp — last green run of this environment")
    h = read_health(active)
    if not h:
        r.add(WARN, "stamp", f"`{active}`: never stamped — this run stamps it when green (`--stamp`)")
        return
    commit = h.get("kit_commit", "")
    rc, behind, _ = sh(["git", "-C", str(KIT), "rev-list", "--count", f"{commit}..HEAD"]) if commit else (1, "", "")
    n = int(behind) if rc == 0 and behind.isdigit() else None
    when = h.get("last_green", "?")
    head = kit_head()
    plugin = kit_profile.plugin_install(KIT) if n is None and commit and head else None
    if plugin is not None and commit != head:
        # a plugin install cannot count commits: a newer install this run re-stamps; GitHub names what changed (#3, #13)
        r.add(OK, "stamp", f"`{active}`: last green at `{commit[:7]}` ({when}), the installed kit is `{head[:7]}` — this run re-stamps it")
        changed = changed_units_remote(plugin["repo"], commit, head)
        unknown = (f"- changed units unknown (a plugin install has no git history, and GitHub's compare API did not answer: "
                   f"offline, or `{commit[:7]}` is not a commit of `{plugin['repo'] or '?'}`)")
    else:
        if plugin is not None:
            n = 0  # same commit = at HEAD
        if n == 0:
            r.add(OK, "stamp", f"`{active}`: green at `{commit[:7]}` = HEAD ({when}, {h.get('warnings', '?')} warnings"
                  f"{', ' + h['install_mode'] if h.get('install_mode') else ''})")
        elif n is None:
            r.add(WARN, "stamp", f"`{active}`: last green at `{commit[:7]}` ({when}) — commit unknown here (fetch origin)")
        else:
            r.add(OK, "stamp", f"`{active}`: last green at `{commit[:7]}` ({when}), HEAD is {n} kit commit(s) newer — this run re-stamps it")
        changed = [] if plugin is not None else (changed_units(commit) if commit else None)
        unknown = f"- changed units unknown (git could not diff `{commit[:7] or '?'}..HEAD`)"
    if changed:
        r.raw("- changed since that stamp (the judgement pass re-reads these): " + ", ".join(f"`{c}`" for c in changed))
    elif changed is None:
        r.raw(unknown + " — the judgement pass re-reads every unit the report flags")
    else:
        r.raw("- no skill, agent or WORKSPACE.md changed since that stamp — nothing to re-read")
    r.raw("- other environments keep their own stamp in their `.context/kit-health/` — run `/kit-health` there after every kit change")


def kit_version() -> str:
    """`v0.3.0` on a release commit, `v0.3.0+2` two commits after it, "" before the first release tag."""
    rc, d, _ = sh(["git", "-C", str(KIT), "describe", "--tags", "--match", "v[0-9]*", "--long"])
    if rc != 0 or not d:
        plugin = kit_profile.plugin_install(KIT)  # a plugin install: the manifest's release version (#3)
        return f"v{plugin['version']}" if plugin and plugin["version"] else ""
    tag, n, _ = d.rsplit("-", 2)
    return tag if n == "0" else f"{tag}+{n}"


def stamp(envname: str, r: Report) -> "tuple[Path, bool]":
    head = kit_head()
    rc = 0 if head else 1
    ver = kit_version()
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    p = health_path(envname)
    p.parent.mkdir(parents=True, exist_ok=True)
    # a valid .context/ doc (title/type/domain/status/updated pass `make verify`) + the stamp fields
    p.write_text(
        "---\n"
        f"title: kit-health stamp — {envname}\n"
        "type: log\n"
        "domain: kit-health\n"
        "status: reference\n"
        "tags: [kit-health, stamp]\n"
        f"updated: {now[:10]}\n"
        f"environment: {envname}\n"
        f"last_green: {now}\n"
        f"kit_commit: {head if rc == 0 else 'unknown'}\n"
        f"kit_version: {ver or 'none'}\n"
        f"install_mode: {kit_profile.install_mode(KIT)}\n"
        f"warnings: {r.counts[WARN]}\n"
        "---\n\n"
        f"# kit-health — `{envname}`\n\n"
        f"Last green run: **{now}** on kit commit `{head[:7] if rc == 0 else '?'}`{f' ({ver})' if ver else ''}, installed as "
        f"`{kit_profile.install_mode(KIT)}`, with {r.counts[WARN]} warning(s) "
        "(written by `skills/kit-health/kit-health.py --stamp`, local to this machine). "
        "The report of that run is the `.context/` log doc the skill writes (`make -C $BATON/context-db new TYPE=log DOMAIN=kit-health …`); this stamp is local, not synced.\n\n"
        "\"The kit works everywhere\" = every environment's stamp is at the current kit HEAD; check each machine's stamp after a kit change.\n",
        encoding="utf-8",
    )
    # the stamp is a .context/ doc: re-index now, or the next run's `make verify index` reads it as stale
    rc, out, err = sh(["make", "-C", str(KIT / "context-db"), "-s", f"CONTEXT={ctx()}", "index"], timeout=300)
    if rc != 0:
        r.raw("\n⚠ `make index` after the stamp failed — run `make -C $BATON/context-db index` by hand:\n```\n" + both(out, err)[-800:] + "\n```")
        # the verdict is already built and --quiet prints only it: stderr + a non-zero exit keep this visible
        print(f"kit-health: `make index` after --stamp failed (rc={rc}) — run `make -C $BATON/context-db index`",
              file=sys.stderr)
    return p, rc == 0


def header_time(now: dt.datetime | None = None) -> str:
    """The report header's timestamp in the user's zone (`kit_profile.zone()`), e.g. `2026-09-26 21:04 EDT`, so the
    header and the log it is pasted into (`<YYYY-MM-DD>-<env>`, the local date) name the same day (#12). The stamp's
    `last_green` stays UTC."""
    z, note = kit_profile.zone()
    t = (now or dt.datetime.now(dt.timezone.utc)).astimezone(z)
    return t.strftime("%Y-%m-%d %H:%M %Z") + note


def guarded(r: Report, section: str, fn, *args, default=None):
    """Run one section; a crash is a RED finding with its cause, and the run goes on to the next section — never a
    traceback that loses the report. Unexpected store content (a null config section, a stray table) lands here."""
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001 — every section failure is reported, none swallowed
        import traceback
        where = traceback.extract_tb(e.__traceback__)[-1]
        r.add(ERR, section, f"section crashed: `{type(e).__name__}: {e}` at `kit-health.py:{where.lineno}` — the checks "
                            f"after that point did not run; fix the cause (often unexpected env-store content) and re-run")
        return default


def write_report(path: str | None, r: Report) -> None:
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text("\n".join(r.lines) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="kit-health: audit the kit on this machine (exit 0 GREEN · 1 AMBER · 2 RED)")
    ap.add_argument("--stale", type=int, default=90, metavar="DAYS",
                    help="a unit whose metadata.reviewed is older than DAYS is a WARN (default 90)")
    ap.add_argument("--stamp", action="store_true", help="write the HEALTH.md stamp for this environment when there are no errors")
    ap.add_argument("--report", help="also write the report to this file")
    ap.add_argument("--quiet", action="store_true", help="print only the summary line")
    ap.add_argument("--sweep-scratch", action="store_true",
                    help="remove the scratch dirs of ended sessions (what section 4 lists), print what went, and exit")
    ap.add_argument("--grace-seconds", type=float, default=GRACE_SECONDS, metavar="S",
                    help=f"with --sweep-scratch: leave a dir alone when anything in it changed within S seconds (default {GRACE_SECONDS})")
    ap.add_argument("--archive-logs", action="store_true",
                    help="step 5: set every older `kit-health/<date>-<env>` log of this environment to status archived "
                         "(through the ctx adapter), keep the newest --keep-logs and today's, print what changed, and exit")
    ap.add_argument("--keep-logs", type=int, default=1, metavar="N",
                    help="with --archive-logs: leave the N newest unarchived logs alone (default 1; today's log always stays)")
    ap.add_argument("--ci", action="store_true", help="CI mode: leak scan + env-store config only, against the checkout and the blank "
                                                       "store CI builds; nothing under .context/ is written; exit 2 on an error or a leak hit, else 0")
    ap.add_argument("--lint-config", action="store_true",
                    help="lint the pr-review config's enums (auto_approve.mode, auto_comment.mode, approve_on_clean, on_stop, walk.auto_dive): "
                         "and the retry window approve_pending_hours: one line per bad value and exit 2, else exit 0 "
                         "(no config at all: a 'no config' line, exit 0)")
    a = ap.parse_args()
    if a.lint_config:
        prc = pr_review_home() / "config.json"
        if not prc.is_file():
            print(f"no pr-review config at {rel(prc)} — nothing to lint")
            return 0
        try:
            found = config_enum_errors(json.loads(prc.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError) as e:
            print(f"kit-health: cannot read {rel(prc)} ({type(e).__name__})", file=sys.stderr)
            return 2
        for line in found:
            print(f"unknown enum value: {line}")
        print("pr-review config enums: " + ("RED" if found else "ok"))
        return 2 if found else 0
    if a.sweep_scratch:
        try:
            gone, failed = sweep_scratch(grace=a.grace_seconds)
        except kit_profile.ScratchError as e:
            print(f"kit-health: cannot resolve this session's own scratch dir ({e}) — not sweeping", file=sys.stderr)
            return 2
        except OSError as e:
            print(f"kit-health: scratch sweep stopped ({type(e).__name__}: {e}) — not sweeping", file=sys.stderr)
            return 2
        print(f"removed {len(gone)} ended session scratch dir(s), {human_size(sum(n for _d, n in gone))}" if gone
              else "no ended session scratch dirs to remove")
        # orphaned review bundles of other sessions (owner process gone, or untouched for 24 h): #781
        try:
            orphans = kit_profile.sweep_orphan_pr_review(skip=own_scratch())
        except (kit_profile.ScratchError, OSError) as e:
            print(f"kit-health: orphan pr-review sweep stopped ({type(e).__name__}: {e})", file=sys.stderr)
            orphans = []
        if orphans:
            print(f"removed {len(orphans)} orphan pr-review bundle tree(s), {human_size(sum(n for _t, n, _w in orphans))}")
        for name, path in failed:
            print(f"could not remove `{name}` (stuck at {path})", file=sys.stderr)
        return 1 if failed else 0
    if a.archive_logs:
        if a.keep_logs < 1:
            print("kit-health: --keep-logs must be at least 1", file=sys.stderr)
            return 2
        archived, kept, failed = archive_old_logs(kit_profile.name(), a.keep_logs)
        print(f"archived {len(archived)} older log(s), kept {len(kept)}" + (": " + ", ".join(archived) if archived else ""))
        for key, why in failed:  # a failed write is reported, never fatal: the log stays active and the next run retries
            print(f"could not archive `{key}`: {why}", file=sys.stderr)
        return 0
    r = Report()
    try:
        return run(a, r)
    finally:
        write_report(a.report, r)  # a crash outside every section still leaves the findings gathered so far


def run(a, r: Report) -> int:
    r.raw(f"# kit-health · {header_time()}" + (" · CI mode" if a.ci else ""))
    if a.ci:
        guarded(r, "leaks", sec_leaks, r)
        guarded(r, "config", sec_config, r)
        r.h("Summary")
        verdict = "RED" if r.counts[ERR] or r.leak_hits else "GREEN"
        summary = f"**{verdict}** (CI) — {r.counts[ERR]} errors · {r.leak_hits} leak hit(s) · {r.counts[WARN]} warnings · {r.counts[OK]} checks passed"
        r.raw(summary)
        print(summary if a.quiet else "\n".join(r.lines) + "\n")
        return 2 if (r.counts[ERR] or r.leak_hits) else 0
    guarded(r, "kit", sec_kit, r, a.stale)
    guarded(r, "leaks", sec_leaks, r)
    guarded(r, "config", sec_config, r)
    active = guarded(r, "machine", sec_machine, r, default="unknown")
    guarded(r, "engine", sec_engine, r, a.stamp)
    guarded(r, "stamp", sec_stamp, r, active)
    r.h("Summary")
    verdict = "RED" if r.counts[ERR] else ("AMBER" if r.counts[WARN] else "GREEN")
    summary = f"**{verdict}** — {r.counts[ERR]} errors · {r.counts[WARN]} warnings · {r.counts[OK]} checks passed · environment `{active}`"
    r.raw(summary)
    if r.findings:
        r.raw("\nFindings to walk (Fix / Ticket / Accept):")
        for i, (lvl, sec, text) in enumerate(r.findings, 1):
            r.raw(f"{i}. [{lvl}] ({sec}) {text.splitlines()[0]}")
    index_ok = True
    if a.stamp and may_stamp(r):
        p, index_ok = stamp(active, r)
        r.raw(f"\nStamped `{rel(p)}`.")
    elif a.stamp:
        r.raw("\nNot stamped — " + ("errors present." if r.counts[ERR] else
              f"{r.leak_hits} un-accepted leak hit(s): fix each, or accept it in `skills/kit-health/allow.txt` with a `# reason`."))
    print(summary if a.quiet else "\n".join(r.lines) + "\n")
    # the verdict is the exit code (0 GREEN · 1 AMBER · 2 RED); a stamp whose re-index failed is AMBER at worst
    return 2 if r.counts[ERR] else (1 if r.counts[WARN] or not index_ok else 0)


if __name__ == "__main__":
    raise SystemExit(main())
