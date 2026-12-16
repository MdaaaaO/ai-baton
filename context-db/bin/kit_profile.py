#!/usr/bin/env python3
"""Config loader — the one place the engine and scripts learn which environment they run in.

One layer: the **env fact store** (`.context/reference/env/`, managed by `kb.py`, local to the
machine, never part of the kit). `config.json` holds the structural switches scripts branch on
(`environment` name, tracker.kind, github.org / review_bot, systems.*, domains, labels, diagrams, …);
the `<system>.md` tables hold the facts (channel ids, field ids, transitions, people). The tables
are projected onto the legacy dotted keys (`slack.channels`, `slack.repo_channels`,
`tracker.site/project/board_sprint_prefix/sprint_field/unplanned_field/transitions`,
`github.display_names`) so every `kit_profile.py get …` caller keeps working. Doc-template
overrides live in `<env store>/_templates/<type>.md`; the environment's prose is the context doc
`.context/reference/environment.md`, imported by the root CLAUDE.md.

The environment name is the store's `environment`, else `local`.

Usage from Python:      import kit_profile; cfg = kit_profile.load(); cfg["tracker"]["kind"]
Usage from shell:       python3 kit_profile.py                # environment name
                        python3 kit_profile.py env            # the env fact store directory
                        python3 kit_profile.py context        # the .context/ root
                        python3 kit_profile.py source         # env | none
                        python3 kit_profile.py list            # the environments this machine knows (exactly one, kept for callers that iterate)
                        python3 kit_profile.py get tracker.kind   # a dotted key (JSON for non-scalars); a deprecated
                                                                   #   alias (DEPRECATED_ALIASES) answers with the
                                                                   #   systems.* value it now means, and warns once on stderr
                        python3 kit_profile.py get --nonempty tracker.close_reasons.done  # exit 1 on unset OR "" / [] / {}, not just unset
                        python3 kit_profile.py public-text-check <file> --repo <owner/repo> [--public|--private]
                                                               # scan a body file about to be posted for THIS environment's
                                                               #   own private values (leak_shapes.py's shapes + configured
                                                               #   values) — applies only when <owner/repo> is public (a
                                                               #   `gh api` lookup, skippable with --public/--private) and
                                                               #   is not one of this environment's own tracker.repos;
                                                               #   an `<org>/<repo>` path naming THIS environment's own
                                                               #   org is a hit only when `<repo>` is not itself a public
                                                               #   repo of that org (one more `gh api` lookup per such
                                                               #   repo, which --public/--private do not skip;
                                                               #   unreachable keeps the hit; an `@<org>/<team>` handle
                                                               #   always stays one); exit 1 prints one `<line>: <what>
                                                               #   <redacted>` per hit, never the value itself; exit 3 =
                                                               #   the env store could not be loaded — treat like a hit,
                                                               #   never like exit 0
                        python3 kit_profile.py domains        # extra .context domains, one per line
                        python3 kit_profile.py template epic  # the store's template override, or ""
                        python3 kit_profile.py tz              # owner's display zone name: WORKSPACE_TZ, else tz_default, else UTC
                        python3 kit_profile.py zone           # the zone timestamps render in (UTC when WORKSPACE_TZ is unknown)
                        python3 kit_profile.py identity-env   # `export WORKSPACE_*=…` for identity set via plugin userConfig
                        python3 kit_profile.py identity-source <WORKSPACE_* var>  # option | env | `` (unset) — where the value comes from, never the value
                        python3 kit_profile.py session-env    # identity-env + CLAUDE_PROJECT_DIR — the plugin's SessionStart hook (#3)
                        python3 kit_profile.py session-env --update <file>  # replace <file>'s begin/end block in place, atomically; other lines
                                                               #   untouched; also prints the "resolved profile" block to stdout — tracker
                                                               #   kind/key_regex/url_template, github.review_bot, the true systems.* flags, the
                                                               #   footer line (or a note that it appears after session-register) — for the
                                                               #   SessionStart context, never into <file>; byte-budgeted and value-safe
                                                               #   (kit_profile.py get's own values; a secret-shaped one prints <redacted>)
                        python3 kit_profile.py workspace-rules  # WORKSPACE.md for the SessionStart hook to inject, or nothing (#3)
                        python3 kit_profile.py link-repo-skills  # the plugin's SessionStart hook: for each repo named in skills.link_repos (none by
                                                               #   default) link <workspace>/<repo>/.claude/skills/<skill> into <workspace>/.claude/skills
                                                               #   (depth 1, SKILL.md present, never a folder that holds a .claude-plugin); remove the
                                                               #   links into any other repo: one stdout line says how many and the command that names
                                                               #   the repo; a skill not linked is one stderr line; silent when nothing changes, exit 0
                        python3 kit_profile.py install-mode [--to-record]  # clone | plugin | dev-checkout (#34); --to-record: what setup.sh records
                        python3 kit_profile.py mode-hint kit_ref  # how a workspace shell names the kit in this mode (also workspace_md, makefile)
                        python3 kit_profile.py plugin         # {"repo","commit","version"} of a plugin install; exit 1 otherwise
                        python3 kit_profile.py gh-env         # `export NAME=value` for github.sandbox_token_prefix, or nothing
                        python3 kit_profile.py review-facts [--repo o/r] [--need login,owner]  # the pr-review scripts' GitHub facts as JSON
                                                               #   {login, owner, bots, owner_teams, review_bot}: the login
                                                               #   from identity, the rest from github.* in the store; exit 1
                                                               #   + one stderr line per --need fact that is empty; --repo: review_bot
                                                               #   is that repo's (as review-bot): its exit 1 / 2 cases exit the same, no JSON
                        python3 kit_profile.py review-bot <owner/repo>  # the review bot's login for that repo: its entry in
                                                               #   github.review_bots (a login, or "" = off there), else github.review_bot;
                                                               #   prints it (empty line = no bot); exit 1 when neither key is in
                                                               #   the store, 2 on a bad repo or a non-string entry
                        python3 kit_profile.py render-agents --root <workspace> [--mode <install mode>]  # write <workspace>/.claude/agents/
                                                               #   {review-runner,triage}.md: the kit's agent file with a `tools:` allow-list
                                                               #   from the env store (AGENT_TOOLS; inherits when unsure); a file it did not
                                                               #   write is left alone, a hand-edited rendered one kept as <name>.md.bak;
                                                               #   --mode clone (setup.sh's recorded mode; else a probe): one line, nothing
                                                               #   written (#809); exit 2 on bad usage or a failed write. `session-env
                                                               #   --update` re-renders a rendered file whose kit file or env inputs changed
                        python3 kit_profile.py scratch [--stable] [sub]  # scratch dir, created: per session (0700, $XDG_RUNTIME_DIR/ai-baton-kit/ or <tmp>/ai-baton-kit-<uid>/; KIT_SCRATCH overrides; exit 2 on a symlinked/foreign root), or --stable per user (survives logout)
                        python3 kit_profile.py scratch --sweep-orphan-pr-review  # remove pr-review/ subtrees of dead owners (a gone pid-<n>; or no live recorded pid, no live registry row, and no file modified for 24 h); exit 2 on a bad scratch root
                        python3 kit_profile.py scratch --sweep-pr-review  # wind-down: remove this session's own pr-review/ scratch subtree only (next.md, session-name stay); exit 2 on a symlinked/escaping one
                        python3 kit_profile.py dir            # deprecated: always "" (kept for old callers)
Exit: 0 ok · 1 the thing asked about is absent (`get` of an unset key — or, with `--nonempty`, one set to
`""` / `[]` / `{}` — `plugin` on a clone) · 2 usage or I/O error.
Below Python 3.9 this file exits with one line (`ai-baton needs Python 3.9+ (found …)`) before any other import.
Stdlib only; never prints anything from settings.local.json (`identity-env` re-exports plugin options only).
"""
from __future__ import annotations
import copy
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import sys
import time

MIN_PYTHON = (3, 9)  # zoneinfo (stdlib, imported below), Path.is_relative_to, str.removeprefix — the kit-wide floor


def python_floor_error(version_info=None) -> str | None:
    """None when `version_info` (default: this interpreter's `sys.version_info`) meets the kit's floor, else
    the one-line message a machine below it should stop with, before an import below fails with a stack trace
    instead. `version_info` takes any 2+-tuple starting (major, minor), so a test can pass a plain tuple."""
    major_minor = tuple((version_info if version_info is not None else sys.version_info)[:2])
    if major_minor >= MIN_PYTHON:
        return None
    found = ".".join(str(p) for p in (version_info if version_info is not None else sys.version_info)[:3])
    return f"ai-baton needs Python {'.'.join(str(p) for p in MIN_PYTHON)}+ (found {found})"


_PYTHON_FLOOR_ERROR = python_floor_error()
if _PYTHON_FLOOR_ERROR:
    sys.exit(_PYTHON_FLOOR_ERROR)

from datetime import datetime, timezone  # noqa: E402
from functools import lru_cache  # noqa: E402
from pathlib import Path  # noqa: E402
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError  # noqa: E402

KIT = Path(__file__).resolve().parents[2]
KIT_AS_CALLED = Path(os.path.abspath(__file__)).parents[2]  # symlinks kept: a `.claude` link to a checkout is a clone
DEFAULT_NAME = "local"

# The only values `tracker.kind` may hold — the one enum every doc and `kit_verify` cites, so the four never drift
# apart again. No code path implements a `linear` adapter yet, so it is not offered here; add it (and the value)
# together with the adapter.
TRACKER_KINDS = ("jira", "github", "none")

# The `.context/` domains the engine itself owns, in every environment — the one list `verify.py` (and kit-health's
# leak scan, through it) reads; the environment adds its own under the store's `domains` key (`domains()`). Besides
# the folders WORKSPACE.md names: `on-call` (`new.sh TYPE=oncall` writes there), `kit-health` (kit-health.py's
# HEALTH stamp) and `onboarding` (the master checklist the content README describes).
CORE_DOMAINS = ("reference", "repos", "meetings", "1on1", "self-assessment", "pr-reviews", "onboarding", "archive",
                "kit-health", "on-call")

# How the kit is installed (#34) and what follows from it — the one table every mode-dependent hint reads.
#   clone        — the workspace's `.claude/` (a git checkout, or a copy without git that sync.sh skips)
#   plugin       — a Claude Code plugin install: no git checkout, `.claude-plugin/plugin.json` (the plugin cache)
#   dev-checkout — any other kit copy: a git checkout not named `.claude` (a `.worktrees/kit_<topic>` worktree, a
#                  `claude --plugin-dir` checkout) — its own branch, so it updates with git, never `make claude_sync`
# kit_ref: how a hint names the kit for a shell in the workspace root (None = the kit's own absolute path — a plugin
# install and a dev checkout sit outside the workspace); workspace_md: `import` = the root CLAUDE.md imports
# `@.claude/WORKSPACE.md`, `hook` = the plugin's SessionStart hook injects it; makefile: the root Makefile does
# `include .claude/workspace.mk`; update: the command that brings the kit to the latest release ({kit} {plugin} {market}).
MODES: dict[str, dict] = {
    "clone": {"kit_ref": ".claude", "workspace_md": "import", "makefile": True,
              "update": "`make claude_sync` (or `sh $BATON/sync.sh`)"},
    "plugin": {"kit_ref": None, "workspace_md": "hook", "makefile": False,
               "update": "`claude plugin marketplace update {market} && claude plugin update {plugin}@{market}`, restart Claude Code"},
    "dev-checkout": {"kit_ref": None, "workspace_md": "hook", "makefile": False,
                     "update": "`git -C {kit} pull --ff-only` on its branch (a development checkout; `make claude_sync` "
                               "drives only the workspace's `.claude/` clone)"},
}


def install_mode(kit: Path | None = None) -> str:
    """`clone` | `plugin` | `dev-checkout` — the one rule (#34), used by setup.sh (`kit_profile.py install-mode`) and
    every Python caller: a git checkout is a clone when it is the workspace's `.claude/`, else a dev checkout; without
    git, `.claude/` is still a clone (a copy sync.sh skips), a dir with the plugin manifest is a plugin install, and
    anything else is a dev checkout."""
    kit = kit or KIT
    # the name the workspace uses, not a symlink's target — only for this very kit (a caller or test may point KIT
    # or `kit` at another copy, whose own name decides)
    name = KIT_AS_CALLED.name if KIT_AS_CALLED.resolve() == kit.resolve() else kit.name
    if (kit / ".git").exists():  # a directory, or a worktree's `.git` file
        return "clone" if name == ".claude" else "dev-checkout"
    if name == ".claude":
        return "clone"
    return "plugin" if (kit / ".claude-plugin" / "plugin.json").is_file() else "dev-checkout"


def mode_hint(key: str, mode: str | None = None, kit: Path | None = None, **fmt: str) -> str:
    """One entry of `MODES` for `mode` (default: this kit's), formatted: `kit_ref` resolves None to the kit's path,
    `update` fills `{kit}` and the caller's `{plugin}` / `{market}`."""
    kit = kit or KIT
    mode = mode or install_mode(kit)
    v = MODES[mode][key]
    if key == "kit_ref":
        return v or str(kit)
    return v.format(kit=kit, **fmt) if isinstance(v, str) else v


def mode_to_record(recorded: str, detected: str, root: Path) -> str:
    """The install mode the env store should hold: the detected one — except a dev checkout run inside a workspace
    whose recorded mode is `clone` and whose `.claude/` clone is still there (a kit worktree beside the installed
    kit), which keeps `clone`."""
    if detected == "dev-checkout" and recorded == "clone" and (root / ".claude" / ".git").exists():
        return "clone"
    return detected


def recorded_install_mode() -> str:
    """`kit.install_mode` as setup.sh recorded it in the env store, "" when not recorded (or no store)."""
    kit = env_config().get("kit")
    return str(kit.get("install_mode") or "").strip() if isinstance(kit, dict) else ""


def context_root(ignore_env: bool = False) -> Path:
    """The engine's ONE content-root resolver: every script (kb, session, gen_index, gen_sessions, verify, new.sh via
    `kit_profile.py context`, the Makefile's CONTEXT) asks this function and keeps no copy of its own, except `ctx_adapter._fast_pre_tool_use`, which repeats the cheap cases
    (`CONTEXT_ROOT`, the sibling `.context/`, `CLAUDE_PROJECT_DIR`) to skip the heavy imports; `test_lease` checks the
    two agree. The order is
    documented once, in docs/layout.md's "Content root" paragraph.
    `CONTEXT_ROOT`, else the `.context/` beside the kit — also found from a kit worktree
    (`<root>/.worktrees/<name>/`), where the sibling is two levels up. On the plugin path the kit sits in
    Claude Code's plugin cache: `CLAUDE_PROJECT_DIR` (hooks get it, and the SessionStart hook re-exports it), else
    the nearest env store above the current directory — the Bash tool starts in the project dir but is not handed
    `CLAUDE_PROJECT_DIR` (#3). The walk-up is the last resort and a plugin install's only: it runs when neither
    variable is set, requires a real env store (`config.json`, not just a `.context/` dir), stops below `$HOME`, and
    the nearest store wins — as git picks the nearest repo. A clone never walks up (its store is beside the kit).
    `ignore_env=True` skips `CONTEXT_ROOT`: the workspace's live store, whatever a caller pointed this process at."""
    env = "" if ignore_env else os.environ.get("CONTEXT_ROOT", "").strip()
    if env:
        return Path(env)
    for base in (KIT.parent, KIT.parent.parent):
        if (base / ".context").is_dir():
            return base / ".context"
    proj = os.environ.get("CLAUDE_PROJECT_DIR", "").strip()
    if proj and (Path(proj) / ".context").is_dir():
        return Path(proj) / ".context"
    if install_mode(KIT) != "plugin":
        return KIT.parent / ".context"  # a checkout: its store is beside it or named by a variable, never guessed
    home = Path.home().resolve()
    try:
        cwd = Path.cwd().resolve()
    except OSError:  # the current directory was deleted under us
        return KIT.parent / ".context"
    for base in (cwd, *cwd.parents):
        if base == home:  # never `~/.context` (#68: the home dir is not a workspace root)
            break
        try:
            if (base / ".context" / "reference" / "env" / "config.json").is_file():
                return base / ".context"
        except OSError:  # an ancestor we may not stat (EACCES): not a workspace, keep walking
            continue
    return KIT.parent / ".context"


def is_live_store() -> bool:
    """True when the store this process writes (`context_root()`) is the workspace's live one: `CONTEXT_ROOT` unset, or
    naming the directory the resolver finds without it. A fixture, a README walkthrough or a test points `CONTEXT_ROOT`
    elsewhere — what it writes must not reach per-session state (the scratch `session-name`) of the real session."""
    if not os.environ.get("CONTEXT_ROOT", "").strip():
        return True
    try:
        return context_root().resolve() == context_root(ignore_env=True).resolve()
    except OSError:
        return False


ENV_DIR = context_root() / "reference" / "env"
TEMPLATES_DIR = ENV_DIR / "_templates"  # `_`-prefixed: the index/verify walkers skip it

SLUG_RE = re.compile("/")  # the one slug rule: every path separator becomes `-` (below)


def harness_project_slug(path: str) -> str:
    """The harness's per-project directory name for a workspace path (`~/.claude/projects/<slug>`) —
    the one Python definition of the rule. `setup.sh` (`SLUG=$(printf '%s' "$PROJECTS" | sed 's#/#-#g')`)
    and `context-db/tests/setup_sh_scenarios.sh` keep their own shell copies (setup.sh must run before an
    env store — and so before Python — is guaranteed usable); a test asserts all three still agree."""
    return SLUG_RE.sub("-", path)


def section(cfg: dict, name: str) -> dict:
    """`cfg[name]` as an object: a missing, null or non-object section becomes `{}` (in this in-memory copy), so a reader
    never trips over a `null` that `config-set` or a hand edit left in config.json."""
    v = cfg.get(name)
    if not isinstance(v, dict):
        v = cfg[name] = {}
    return v

@lru_cache(maxsize=None)
def _env_config() -> dict:
    """config.json as written (cached, shared: never hand this object out — `env_config()` copies it)."""
    p = ENV_DIR / "config.json"
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise SystemExit(f"{p}: invalid JSON — {e}; fix it (or move it aside and `python3 $BATON/context-db/bin/kb.py init --blank`)")
    except OSError as e:
        raise SystemExit(f"{p}: cannot read — {e}")


def env_config() -> dict:
    """config.json as written, `{}` when there is no store — a private copy per call, so a caller that edits it never
    changes what the next reader in the process sees. Invalid JSON is a one-line error naming the file, never a
    traceback in every importer."""
    return copy.deepcopy(_env_config())


env_config.cache_clear = _env_config.cache_clear  # type: ignore[attr-defined]  # the tests' reset hook, as before


@lru_cache(maxsize=None)
def _warn_no_store() -> None:
    """One stderr line per process when a script runs without an env store (the state env-init starts from)."""
    print(f"kit_profile: no env store at {ENV_DIR} — kit defaults apply (zone UTC, no ticket regex, no tracker tools); "
          "`python3 $BATON/context-db/bin/kb.py init --blank` creates one", file=sys.stderr)


def name() -> str:
    cfg = env_config()
    return str(cfg.get("environment") or "").strip() or DEFAULT_NAME


def available() -> list[str]:
    """The environments this machine knows: exactly one (kept for callers that iterate)."""
    return [name()] if env_config() else []


def directory() -> Path | None:
    """Deprecated — there is no prose/config directory in the kit any more; always None."""
    return None


def source() -> str:
    return "env" if env_config() else "none"


def _project_tables(cfg: dict) -> None:
    """Project the env tables onto the legacy dotted keys (in place). `kb.all_facts()` already isolates a
    single unreadable doc (bad encoding, a permission error) to that one system, with a warning on stderr —
    so an exception reaching here is something else entirely (a missing/unreadable env directory, a bug).
    It is still reported (one stderr line, naming the error) rather than swallowed: a caller silently
    getting `None` back for `slack.channels` etc. must be able to tell "not set" from "store unreadable"."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import kb  # noqa: E402  (kb imports kit_profile for the root only)
        warn: list[str] = []
        facts = kb.all_facts(warn)
        for w in warn:
            print(f"kit_profile: {w}", file=sys.stderr)
    except Exception as e:  # a malformed table must not take every script down
        print(f"kit_profile: env store fact tables unreadable ({e}) — dotted-key aliases "
              "(slack.channels, tracker.transitions, …) are empty this run", file=sys.stderr)
        return
    # every kind is read through its canonical name, so rows a session filed under a renamed heading
    # (`## channels` for `channel`) are visible until `kb.py migrate` moves them
    def rows(system: str, kind: str) -> dict:
        return kb.kind_rows(facts.get(system, {}), system, kind)
    def num(v: str):
        # the legacy keys held ints (transition ids); a digit string projects to int only when that round-trips —
        # `007` or `0123` is an id with meaningful zeros and stays a string
        return int(v) if v.isdigit() and str(int(v)) == v else v

    def vals(rows_: dict) -> dict:
        return {n: num(r["value"]) for n, r in rows_.items() if r["value"]}
    if rows("slack", "channel"):
        section(cfg, "slack")["channels"] = {**(section(cfg, "slack").get("channels") or {}), **vals(rows("slack", "channel"))}
    if rows("slack", "review-venue"):
        section(cfg, "slack")["repo_channels"] = {**(section(cfg, "slack").get("repo_channels") or {}), **vals(rows("slack", "review-venue"))}
    for k, v in vals(rows("tracker", "setting")).items():
        section(cfg, "tracker")[k] = v
    fields = vals(rows("tracker", "field"))
    for nm, key in (("sprint", "sprint_field"), ("unplanned", "unplanned_field")):
        if nm in fields:
            section(cfg, "tracker")[key] = fields[nm]
    if rows("tracker", "transition"):
        section(cfg, "tracker")["transitions"] = {**(section(cfg, "tracker").get("transitions") or {}), **vals(rows("tracker", "transition"))}
    if rows("github", "person"):
        section(cfg, "github")["display_names"] = {**(section(cfg, "github").get("display_names") or {}), **vals(rows("github", "person"))}


def load(strict: bool = True) -> dict:
    """The merged config: env/config.json with the fact tables projected onto the legacy keys. With no store: `strict`
    (the default — a script that needs the configuration) raises a one-line SystemExit; `strict=False` (what
    `get()`, `tz()`, `zone()` use, so the session scripts and the heartbeat run before env-init) returns `{}`
    after ONE stderr warning per process. Each call returns a private copy of the cached merge: a caller may edit it."""
    return copy.deepcopy(_load(strict))


@lru_cache(maxsize=None)
def _load(strict: bool = True) -> dict:
    """The cached merge behind `load()`, built once from a deep copy of config.json — the projection and the alias
    block below edit this copy, never the parsed file. Read-only for `get()`; everyone else goes through `load()`."""
    cfg = {k: v for k, v in copy.deepcopy(_env_config()).items() if not k.startswith("_")}
    if not cfg:
        if strict:
            raise SystemExit(f"no configuration: no env store at {ENV_DIR} — run "
                             f"`python3 $BATON/context-db/bin/kb.py init --blank`")
        _warn_no_store()
        return {}
    _project_tables(cfg)
    # a store not yet migrated (`kb.py migrate`) still answers under the renamed flag
    sysf = cfg.get("systems") or {}
    for old, new in (("snowflake", "datalake"),):
        if old in sysf and new not in sysf:
            sysf[new] = sysf[old]
    cfg["environment"] = name()
    cfg["_dir"] = ""
    cfg["_env"] = str(ENV_DIR)
    return cfg


load.cache_clear = _load.cache_clear  # type: ignore[attr-defined]  # the tests' reset hook, as before


def domains() -> list[str]:
    out: list[str] = []
    for dom in env_config().get("domains") or []:
        if dom and dom not in out:
            out.append(dom)
    return out


def get(path: str, default=None):
    """Dotted lookup: get('tracker.key_regex'). Without an env store every key is `default` (one warning)."""
    cur: object = _load(strict=False)  # walk the cached merge; an object or list is copied on the way out
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return copy.deepcopy(cur) if isinstance(cur, (dict, list)) else cur


# One flag per capability (a skill and the engine must never read two switches that may disagree): a machine's
# `systems.*` is the single source, `kb.py`'s schema and blank store no longer carry these two. `get` still
# answers them for one release — the value comes from the `systems.*` flag it now means, with a one-line stderr
# warning (never stdout, so a caller piping the value sees nothing extra) — so an old caller (a stray skill body,
# a hand-typed command) is not a hard break. kb.py, kit_verify.py and kit-health.py read the same map so the
# alias, the template check and the machine warning never drift apart.
DEPRECATED_ALIASES: dict[str, str] = {
    "slack.enabled": "systems.slack",
    "github.signed_commits": "systems.signed_commits",
}


def is_empty(value: object) -> bool:
    """True for `None` and every falsy container/string a config value can legitimately hold (`""`, `[]`,
    `{}`) — but not `0` or `False`, which are meaningful values, not "unset". The one predicate behind
    `get --nonempty`, so a guard that only checked `is None` (a template placeholder left as `""`, or a
    close-reason key present but blanked out) stops silently passing a blank value downstream."""
    return value is None or (isinstance(value, (str, list, dict)) and len(value) == 0)


# Identity: the user's own values, never the environment's. Two sources, one reader. On the plugin path
# Claude Code collects them through `plugin.json` `userConfig` and hands them to hooks as
# `CLAUDE_PLUGIN_OPTION_<KEY>`; on the clone path they are the `WORKSPACE_*` env of the ignored
# `.claude/settings.local.json`. `identity()` prefers the plugin option, so a value typed into `/plugin configure ai-baton` wins
# over a stale file, and every script keeps reading `WORKSPACE_*` through it.
IDENTITY_KEYS: dict[str, str] = {  # WORKSPACE_* variable → userConfig key
    "WORKSPACE_USER": "user_name",
    "WORKSPACE_GITHUB_LOGIN": "github_login",
    "WORKSPACE_TZ": "tz",
    "WORKSPACE_SLACK_SELF_DM": "slack_self_dm",
    "WORKSPACE_SLACK_LATTICE_DM": "slack_lattice_dm",
}
OPTION_PREFIX = "CLAUDE_PLUGIN_OPTION_"


def option_var(var: str) -> str:
    """The env variable Claude Code sets for the plugin option that carries `var` (`WORKSPACE_TZ` → `CLAUDE_PLUGIN_OPTION_TZ`)."""
    return OPTION_PREFIX + IDENTITY_KEYS[var].upper()


def identity(var: str, environ: dict | None = None) -> str:
    """The identity value for a `WORKSPACE_*` variable: the plugin option first, then the variable itself
    (settings.local.json env, or a shell export), else "". Unknown variables read the environment only."""
    env = os.environ if environ is None else environ
    if var in IDENTITY_KEYS:
        v = str(env.get(option_var(var), "")).strip()
        if v:
            return v
    return str(env.get(var, "")).strip()


def identity_env(environ: dict | None = None) -> dict[str, str]:
    """`{WORKSPACE_*: value}` for every identity variable whose plugin option is set — what a hook exports so
    scripts and skill bodies that read `$WORKSPACE_*` see the `/plugin configure ai-baton` values on the plugin path. A variable
    already set in the environment (settings.local.json) is included only when the option is set: the file
    keeps working unchanged, and the option wins."""
    env = os.environ if environ is None else environ
    return {var: str(env.get(option_var(var), "")).strip() for var in IDENTITY_KEYS if str(env.get(option_var(var), "")).strip()}


def identity_source(var: str, environ: dict | None = None) -> str:
    """Where `identity(var)` comes from: `option` | `env` | `` (unset). Never the value."""
    env = os.environ if environ is None else environ
    if var in IDENTITY_KEYS and str(env.get(option_var(var), "")).strip():
        return "option"
    return "env" if str(env.get(var, "")).strip() else ""


# The pr-review family's GitHub facts (#48): one reader, so `pr-scan.sh`, `fetch-context.sh`, `submit-review.sh`,
# `reply-threads.sh` and `trivial-check.py` never keep a copy in `.context/state/pr-review/config.json` (that file
# holds tuning only). The login is identity (the plugin option, else `WORKSPACE_GITHUB_LOGIN`); the rest is the env
# store. `REVIEW_FACT_SOURCES` names where each one is set — the text a missing fact's error line carries.
REVIEW_FACT_SOURCES: dict[str, str] = {
    "login": "WORKSPACE_GITHUB_LOGIN (`/plugin configure ai-baton` github_login, or settings.local.json env)",
    "owner": "github.org in the env store (`kb.py config-set github.org <org>`)",
    "bots": "github.bots in the env store",
    "owner_teams": "github.owner_teams in the env store",
    "review_bot": "github.review_bot in the env store",
}


class ReviewBotAbsent(ValueError):
    """Neither `github.review_bots[<repo>]` nor `github.review_bot` is in the store (the `review-bot` exit 1 case)."""


def review_facts(environ: dict | None = None, repo: str | None = None) -> dict:
    """`{login, owner, bots, owner_teams, review_bot}` for the pr-review scripts. `bots` is `github.bots` plus the
    review bot (a bot's review is never a human's), de-duplicated in order; an unset key is `""` / `[]`. With `repo`
    (`owner/name`) `review_bot` is that repo's (`review_bot_for`: `""` = off there); a bad entry raises ValueError and no value anywhere
    raises ReviewBotAbsent — never an empty bot. `bots` also holds every login of `github.review_bots`: a bot's review is
    never a human's, in whichever repo it posts."""
    def strs(v: object) -> list[str]:
        return [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list) else []
    if repo is None:
        bot = str(get("github.review_bot") or "").strip()
    else:
        found = review_bot_for(repo)
        if found is None:
            raise ReviewBotAbsent("neither github.review_bots nor github.review_bot is in the env store")
        bot = found
    per_repo = get("github.review_bots")
    every = [v.strip() for v in per_repo.values() if isinstance(v, str) and v.strip()] if isinstance(per_repo, dict) else []
    bots: list[str] = []
    for b in strs(get("github.bots")) + ([bot] if bot else []) + every:
        if b not in bots:
            bots.append(b)
    return {"login": identity("WORKSPACE_GITHUB_LOGIN", environ), "owner": str(get("github.org") or "").strip(),
            "bots": bots, "owner_teams": strs(get("github.owner_teams")), "review_bot": bot}


def review_bot_for(repo: str) -> str | None:
    """The review bot's login for `repo` (`owner/name`): its entry in `github.review_bots` (a login, or "" = the bot is
    off there), else the machine-wide `github.review_bot`. `None` when the repo has no entry and `github.review_bot`
    itself is absent from the store. The repo compares case-insensitively; a non-string entry or machine value, or two
    keys that differ only by case, raise ValueError."""
    entries = get("github.review_bots")
    if isinstance(entries, dict):
        want = repo.strip().lower()
        spelled = [str(k).strip().lower() for k in entries]
        dup = sorted({k for k in spelled if spelled.count(k) > 1})
        if dup:
            raise ValueError(f"github.review_bots has keys that differ only by case ({', '.join(dup)}): keep one")
        for k, v in entries.items():
            if str(k).strip().lower() == want:
                if not isinstance(v, str):
                    raise ValueError(f"github.review_bots[{k}] must be a login string or \"\" (off), not {type(v).__name__}")
                if v and not v.strip():
                    raise ValueError(f"github.review_bots[{k}] is blank: use \"\" for off, or the login")
                return v.strip()
    elif entries is not None:
        raise ValueError(f"github.review_bots must be an object of <owner/repo> → login, not {type(entries).__name__}")
    machine = get("github.review_bot")
    if machine is not None and not isinstance(machine, str):
        raise ValueError(f"github.review_bot must be a login string or \"\", not {type(machine).__name__}")
    return None if machine is None else machine.strip()


def review_facts_missing(facts: dict, need: list[str]) -> list[str]:
    """One `<fact> is not set — <where it is set>` line per needed fact that is empty in `facts`."""
    return [f"{k} is not set — {REVIEW_FACT_SOURCES[k]}" for k in need if is_empty(facts.get(k))]


def tz() -> str:
    """Owner's display zone: WORKSPACE_TZ (plugin option, else settings.local.json), else the configured default, else UTC."""
    return identity("WORKSPACE_TZ") or str(get("tz_default", "UTC"))


@lru_cache(maxsize=None)
def zone() -> tuple[ZoneInfo, str]:
    """`tz()` as a ZoneInfo, guarded: `(ZoneInfo(tz()), "")` for a known zone; for an unknown one
    `(ZoneInfo("UTC"), " (UTC — WORKSPACE_TZ '<name>' unknown)")` plus ONE stderr line per process
    (cached), so a typo in settings.local.json never kills every importer — callers render in UTC and
    append the note where they show a timestamp."""
    name = tz()
    try:
        return ZoneInfo(name), ""
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):  # OSError: a directory-shaped name (`Europe`) on older tzdata
        print(f"kit_profile: WORKSPACE_TZ {name!r} is not a known zone, rendering in UTC", file=sys.stderr)
        return ZoneInfo("UTC"), f" (UTC — WORKSPACE_TZ {name!r} unknown)"


LOCAL_TIME_FMT = "%Y-%m-%d %I:%M %p %Z"  # how every displayed timestamp reads: `2026-09-23 02:21 PM EDT`


def local_str(iso_utc: str, zone_info: ZoneInfo | None = None) -> str:
    """'2026-09-23T18:21:00Z' -> '2026-09-23 02:21 PM EDT' in `zone_info` (default `zone()`); the input unchanged
    when it is not that UTC shape. The one renderer the session scripts share."""
    try:
        t = datetime.strptime(iso_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return iso_utc
    return t.astimezone(zone_info or zone()[0]).strftime(LOCAL_TIME_FMT)


def template(kind: str) -> Path | None:
    """The env store's override for a doc template (`<env>/_templates/<kind>.md`), if it ships one."""
    t = TEMPLATES_DIR / f"{kind}.md"
    return t if t.is_file() else None


def _owning_pid() -> str | None:
    """The pid of the Claude process that owns this shell: `CLAUDE_PID` when the harness exports it, else the
    first ancestor whose comm is `claude`, `node` or a bare version string (the desktop app names its binary
    that way) — the same idea as `session-register/heartbeat.sh`'s owner walk, which today honours neither
    `CLAUDE_PID` nor a version-string comm (#47). None when nothing matches (not Linux,
    or a shell not started by Claude)."""
    if os.environ.get("CLAUDE_PID"):
        return os.environ["CLAUDE_PID"]
    pid = os.getpid()
    for _ in range(64):
        try:
            comm = Path(f"/proc/{pid}/comm").read_text().strip()
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return None
        if comm in ("claude", "node") or re.fullmatch(r"\d+\.\d+\.\d+[\w.-]*", comm):
            return str(pid)
        ppid = int(stat.rsplit(")", 1)[1].split()[1])   # field 4, after the parenthesised comm
        if ppid <= 1:
            return None
        pid = ppid
    return None


def scratch(sub: str | None = None, stable: bool = False) -> Path:
    """A scratch directory that exists on every machine (created on every call — never cached).

    Sandboxes export `CLAUDE_JOB_DIR` (per job); a host does not, so a path written as `<job dir>/tmp/x` collapsed
    into `/tmp/x` there and sessions overwrote each other's hand-off prompts and reports.

    Per-session (default): `<CLAUDE_JOB_DIR>/tmp` → `$KIT_SCRATCH` (explicit override) →
    `$XDG_RUNTIME_DIR/ai-baton-kit/<key>`, else `<$TMPDIR or /tmp>/ai-baton-kit-<uid>/<key>` where the key is `CLAUDE_CODE_SESSION_ID`, else `pid-<owning claude pid>`
    (`CLAUDE_PID` when the harness exports it, otherwise found by walking the process ancestry — shared by every
    Bash call and fork of one session), else `uid-<uid>` (per user: two sessions of one user then share it,
    which is still never a collision between machines or users — callers that need continuity across that
    case pass a path explicitly). The immediate ppid is NOT used: `$(python3 … scratch)` runs under a fresh
    shell each time, so it would be per invocation.

    Stable (`stable=True`, CLI `scratch --stable <sub>`): a per-user location that outlives the session and
    the login — `<CLAUDE_JOB_DIR>/tmp/<sub>` in a sandbox, else `${XDG_CACHE_HOME:-~/.cache}/ai-baton-kit/<sub>` —
    for tooling that keeps run history or a `latest` pointer across sweeps (pr-scan).
    `sub` appends one component.

    The per-user root under a runtime or temp dir (`ai-baton-kit[-<uid>]`) is created `0700` and must be a real
    directory owned by the caller — a symlink or another user's directory raises `ScratchError` (CLI: exit 2), since
    on a shared host another user could pre-create it and read or redirect review bundles and PR bodies (#138).
    `CLAUDE_JOB_DIR` and `KIT_SCRATCH` are the caller's own choice and are not checked."""
    job = os.environ.get("CLAUDE_JOB_DIR")
    if stable:
        base = Path(job) / "tmp" if job else Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ai-baton-kit"
    elif job:
        base = Path(job) / "tmp"
    elif os.environ.get("KIT_SCRATCH"):
        base = Path(os.environ["KIT_SCRATCH"])
    else:
        root = session_scratch_root()
        private_dir(root)
        owner = None if os.environ.get("CLAUDE_CODE_SESSION_ID") else _owning_pid()
        key = os.environ.get("CLAUDE_CODE_SESSION_ID") or (f"pid-{owner}" if owner else f"uid-{os.getuid()}")
        base = root / re.sub(r"[^\w.-]", "_", key)
        base.mkdir(mode=0o700, exist_ok=True)  # `parents=True` below would give it the umask's mode
    if sub:
        base = base / sub
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sub and re.split(r"[\\/]", sub)[0] == "pr-review" and job is None and "KIT_SCRATCH" not in os.environ and not stable:
        # which workspace's registry owns this session: the orphan sweep looks the owner up there. It sits inside the
        # `pr-review/` subtree it protects, so it goes with the bundle and the session dir holds no extra file.
        top = base
        while top.name != "pr-review" and top != top.parent:
            top = top.parent
        rec = top / "context-root"
        if top.name == "pr-review" and is_live_store():   # a fixture or walkthrough store is never recorded
            owner = _owning_pid()
            want = str(context_root().resolve()) + "\n" + (f"{owner}\n" if owner else "")
            try:
                if not rec.exists() or rec.read_text(encoding="utf-8") != want:
                    rec.write_text(want, encoding="utf-8")
            except OSError:
                pass
    return base


def session_scratch_root() -> Path | None:
    """The per-user directory that holds one scratch dir per session (`<runtime dir>/ai-baton-kit` or
    `<temp>/ai-baton-kit-<uid>`); not created. None when `CLAUDE_JOB_DIR` or `KIT_SCRATCH` fixes the scratch dir
    outright — there is no shared root then, so nothing to list or sweep."""
    if os.environ.get("CLAUDE_JOB_DIR") or os.environ.get("KIT_SCRATCH"):
        return None
    xdg = os.environ.get("XDG_RUNTIME_DIR")  # per user and 0700 already
    if xdg:
        return Path(xdg) / "ai-baton-kit"
    return Path(os.environ.get("TMPDIR") or "/tmp") / f"ai-baton-kit-{os.getuid()}"  # shared temp root: one dir per uid


def tree_bytes(path: Path) -> int:
    """Total bytes of the files under `path` (symlinks not followed)."""
    total = 0
    for dirpath, _dirs, files in os.walk(path, followlinks=False):
        for f in files:
            try:
                total += os.lstat(os.path.join(dirpath, f)).st_size
            except OSError:
                pass
    return total


def sweep_pr_review() -> tuple[Path, int]:
    """Remove this session's own `pr-review/` scratch subtree (the per-PR snapshots `pr-review` writes) and nothing
    else — `next.md`, `session-name` and the other files in the session's scratch dir stay. Returns (the subtree,
    the bytes freed); 0 when there was none. Refuses (`ScratchError`) a `pr-review` that is a symlink or not a
    directory, or whose real path is not directly inside the session's scratch dir, so a planted link can never
    point the removal elsewhere. Refuses when the session's scratch key is the shared `uid-<uid>` fallback. Only ever looks at `scratch()` — another
    session's dir is never touched."""
    base = scratch()
    if session_scratch_root() is not None and base.name == f"uid-{os.getuid()}":
        raise ScratchError("this session's scratch key is the per-user fallback (no session id, no owning process), "
                           "shared with other sessions of this user — not removing its pr-review scratch")
    target = base / "pr-review"
    if not os.path.lexists(target):
        return target, 0
    st = os.lstat(target)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise ScratchError(f"{target} is a symlink or not a directory — not removing it")
    if target.resolve().parent != base.resolve():
        raise ScratchError(f"{target} resolves outside the session's scratch dir — not removing it")
    freed = tree_bytes(target)
    shutil.rmtree(target)
    return target, freed


def _pid_alive(pid: int) -> bool:
    """True when a process with this pid exists (a pid we may not signal still exists)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True   # unsure: never read it as gone
    return True


def _newest_mtime(path: Path) -> float:
    """The newest modification time of `path` and of every file and directory under it (symlinks not followed). A
    file's mtime counts, not only a directory's: rewriting `triage.json` in place moves the file and not its dir."""
    newest = 0.0
    for dirpath, dirs, files in os.walk(path, followlinks=False):
        for n in [*dirs, *files]:
            try:
                newest = max(newest, os.lstat(os.path.join(dirpath, n)).st_mtime)
            except OSError:
                continue
    try:
        newest = max(newest, os.lstat(path).st_mtime)
    except OSError:
        pass
    return newest


def _scratch_owner_row_live(d: Path) -> bool:
    """True when the session whose scratch dir is `d` may still be running. `scratch()` records in the bundle tree
    (`pr-review/context-root`) the live store of the session's workspace (the scratch root is shared by every workspace
    of the user) and the owning claude pid. Order: that pid is alive -> keep; else the recorded store has a registry row
    that is not ended -> keep; anything unreadable (record, store, row) -> keep. The row is found by the dir's `session-name` file, else by a row
    whose `session_id` (made filename-safe the way `scratch()` keys its dir) is the dir's name. Anything that cannot
    be read keeps the bundle (True). False (the age rule then decides) when the dir records no store (made before
    this file existed, or only ever written under a fixture store), or the store was read and holds no live row."""
    try:
        lines = (d / "pr-review" / "context-root").read_text(encoding="utf-8").split("\n")
    except FileNotFoundError:
        return False
    except (OSError, UnicodeDecodeError):
        return True
    rec = lines[0].strip()
    if len(lines) > 1 and lines[1].strip().isdigit() and _pid_alive(int(lines[1].strip())):
        return True   # the claude process that owns the session still runs, registered or not
    if not rec:
        return False
    store = Path(rec)
    sess = store / "sessions"
    if not store.is_dir():
        return True
    try:
        name = (d / "session-name").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        name = ""
    except (OSError, UnicodeDecodeError):
        return True
    if re.fullmatch(r"[A-Za-z0-9][\w.-]{0,63}", name):
        return _session_row_live(name, store)
    try:
        rows = sorted(sess.glob("*.md"))
    except OSError:
        return True
    for f in rows:
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return True   # a row we cannot read may be this session's
        fm = re.match(r"---\r?\n(.*?)\r?\n---", text, re.S)
        sid = re.search(r"^session_id:[ \t]*[\"']?([^\"'\r\n]+)", fm.group(1), re.M) if fm else None
        if sid and re.sub(r"[^\w.-]", "_", sid.group(1).strip()) == d.name:
            return _row_text_live(text)
    return False


def sweep_orphan_pr_review(root: Path | None = None, max_age_hours: float = 24, now: float | None = None,
                           skip: Path | None = None, owner_live=None) -> list[tuple[Path, int, str]]:
    """Remove the `pr-review/` subtree of a session scratch dir under the per-user root whose owner is gone. Only the
    `pr-review` subtree goes — `next.md`, `session-name` and the rest of the session dir stay. A live owner always
    keeps its bundle, whatever its age: a `pid-<n>` dir whose process runs, and a session-id dir whose recorded
    claude pid runs, else whose registry row is not ended in the store its dir recorded (`owner_live(dir) -> bool`,
    default `_scratch_owner_row_live`; an unreadable record, store or row keeps the bundle; a dir with no recorded store — made before `scratch()` wrote
    `pr-review/context-root` — has no owner to find and falls to the age rule). The rest goes when the owner is a
    `pid-<n>` process that is gone, or when nothing — no file or directory under `pr-review/`, by modification
    time — changed in `max_age_hours` (default 24). The shared `uid-<uid>` dir has no owner to test: age only.
    A symlinked root, session dir or subtree and the `skip` dir (this session's own) are never touched. Returns
    (subtree, bytes freed, why) per removal; [] when `root` is None (a fixed scratch dir: nothing shared to sweep)
    or missing."""
    root = session_scratch_root() if root is None else root
    if root is None or not root.is_dir() or root.is_symlink():
        return []
    owner_live = _scratch_owner_row_live if owner_live is None else owner_live
    now = time.time() if now is None else now
    done: list[tuple[Path, int, str]] = []
    for d in sorted(root.iterdir()):
        try:
            if d.is_symlink() or not d.is_dir() or (skip is not None and d.resolve() == skip.resolve()):
                continue
            target = d / "pr-review"
            if target.is_symlink() or not target.is_dir():
                continue
            m = re.fullmatch(r"pid-(\d+)", d.name)
            if m:
                if _pid_alive(int(m.group(1))):
                    continue
                why = f"owner process {m.group(1)} is gone"
            else:
                if d.name != f"uid-{os.getuid()}" and owner_live(d):
                    continue
                if now - _newest_mtime(target) <= max_age_hours * 3600:
                    continue
                why = f"older than {max_age_hours:g} hours"
            freed = tree_bytes(target)
            shutil.rmtree(target)
            done.append((target, freed, why))
        except OSError:
            continue   # a dir that vanished or will not go: the next sweep tries again
    return done


class ScratchError(RuntimeError):
    """The scratch root is not a private directory of this user."""


def private_dir(path: Path) -> Path:
    """`path` as a `0700` directory owned by this user: created when missing; an existing one must be a real
    directory (not a symlink) owned by the caller, and loses any group/other permission bits."""
    try:
        path.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise ScratchError(f"scratch root {path} is a symlink or not a directory — remove it or set KIT_SCRATCH")
    if st.st_uid != os.getuid():
        raise ScratchError(f"scratch root {path} belongs to uid {st.st_uid}, not {os.getuid()} — set KIT_SCRATCH")
    if st.st_mode & 0o077:
        os.chmod(path, 0o700)
    return path


@lru_cache(maxsize=1)
def gh_logged_in() -> bool:
    """True when `gh` holds a usable github.com token of its own — `gh auth token` succeeds with every token
    variable removed (keyring or hosts.yml; the token itself is discarded, never printed). A hosts.yml copied
    into a sandbox without its keyring does not count, so a sandbox keeps its placeholder."""
    env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN")}
    try:
        import subprocess
        r = subprocess.run(["gh", "auth", "token", "--hostname", "github.com"], env=env,
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and bool(r.stdout.strip())


def configured_token_prefix() -> tuple[str, str] | None:
    """`github.sandbox_token_prefix` as configured, split into (NAME, value); None when empty or no store."""
    if not env_config():
        return None
    pref = str(get("github.sandbox_token_prefix", "") or "").strip()
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.+)$", pref)
    return (m.group(1), m.group(2)) if m else None


def gh_token_prefix() -> tuple[str, str] | None:
    """The configured prefix, unless `gh` is logged in natively here. A sandbox whose proxy injects the real
    token sets a placeholder (`gh` refuses to run without one); a host sharing that store keeps its real
    login, since a placeholder there would override it. A native login beats the configured prefix."""
    p = configured_token_prefix()
    return None if p is None or gh_logged_in() else p


def gh_env(base: dict | None = None) -> dict:
    """A copy of `base` (default os.environ) with the token prefix applied unless that variable is set."""
    env = dict(os.environ if base is None else base)
    p = gh_token_prefix()
    if p and not env.get(p[0]):
        env[p[0]] = p[1]
    return env


def plugin_install(kit: Path | None = None, environ: dict | None = None) -> dict[str, str] | None:
    """`{repo, commit, version, updated}` when the kit is a Claude Code plugin install (no git checkout: the plugin
    cache), None on a clone. `repo` = `owner/repo` from plugin.json `repository`; `commit` and `updated` = the
    `gitCommitSha` and `lastUpdated` (ISO, else `installedAt`) Claude Code recorded for this install path in
    `installed_plugins.json` ("" when not recorded); `version` = plugin.json's. Lets kit-health name the installed kit
    where git cannot (#3) and notice a hand edit in the cache (#11)."""
    kit = kit or KIT
    env = os.environ if environ is None else environ
    if install_mode(kit) != "plugin":
        return None
    try:
        manifest = json.loads((kit / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    m = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", str(manifest.get("repository") or ""))
    out = {"repo": m.group(1) if m else "", "commit": "", "version": str(manifest.get("version") or ""), "updated": ""}
    # <config>/plugins/cache/<marketplace>/<plugin>/<version> — the registry sits in <config>/plugins/
    registries = [kit.parents[3] / "installed_plugins.json"] if len(kit.parents) > 3 and kit.parents[2].name == "cache" else []
    config = env.get("CLAUDE_CONFIG_DIR", "").strip()
    registries.append((Path(config) if config else Path.home() / ".claude") / "plugins" / "installed_plugins.json")
    for reg in registries:
        try:
            plugins = json.loads(reg.read_text(encoding="utf-8")).get("plugins") or {}
        except (OSError, ValueError, AttributeError):
            continue
        for entries in plugins.values():
            for e in entries if isinstance(entries, list) else []:
                if isinstance(e, dict) and e.get("installPath") and Path(e["installPath"]).resolve() == kit.resolve():
                    out["commit"] = str(e.get("gitCommitSha") or "")
                    out["updated"] = str(e.get("lastUpdated") or e.get("installedAt") or "")
                    return out
    return out


def session_env(environ: dict | None = None) -> dict[str, str]:
    """What the plugin's SessionStart hook exports into `$CLAUDE_ENV_FILE` so every later Bash command sees it: the
    identity options (`identity_env`) plus `CLAUDE_PROJECT_DIR`, which hooks get and the Bash tool does not — without
    it the engine cannot find the workspace's `.context/` from a plugin install — and `BATON`, the kit root that skill
    bodies call the engine through (`$BATON/context-db/bin/…`) (#3)."""
    env = os.environ if environ is None else environ
    out = identity_env(env)
    proj = str(env.get("CLAUDE_PROJECT_DIR", "")).strip()
    if proj:
        out["CLAUDE_PROJECT_DIR"] = proj
    root = str(env.get("CLAUDE_PLUGIN_ROOT", "")).strip()
    if root:  # `$BATON/…` in skill bodies = the kit on both paths; a clone sets BATON=.claude in settings.json (#3)
        out["BATON"] = root
    return out


SESSION_ENV_BEGIN = "# ai-baton session-env begin"
SESSION_ENV_END = "# ai-baton session-env end"
# the block names the file it sits in: Claude Code hands `CLAUDE_ENV_FILE` to hooks and not to the Bash tool, so a
# later Bash command (kit-health's stale-env-file check) finds the file through this variable
SESSION_ENV_FILE_VAR = "BATON_ENV_FILE"
# non-greedy across the block, one trailing newline eaten with it when present; DOTALL so `.` crosses lines,
# MULTILINE so `^`/`$` anchor each line rather than the whole file — a file the block does not appear in is
# returned unchanged
_SESSION_ENV_BLOCK_RE = re.compile(
    r"^" + re.escape(SESSION_ENV_BEGIN) + r"$.*?^" + re.escape(SESSION_ENV_END) + r"$\n?",
    re.MULTILINE | re.DOTALL,
)


def session_env_block(environ: dict | None = None, env_file: str = "") -> str:
    """The `# ai-baton session-env begin/end` block `update_session_env_file` writes into $CLAUDE_ENV_FILE:
    one `export VAR=value` per line (see `session_env`), always ending in a newline. With `env_file`, the
    block's last export is that path as `SESSION_ENV_FILE_VAR`."""
    pairs = dict(session_env(environ))
    if env_file:
        pairs[SESSION_ENV_FILE_VAR] = env_file
    lines = [f"export {var}={shlex.quote(value)}" for var, value in pairs.items()]
    return "\n".join([SESSION_ENV_BEGIN, *lines, SESSION_ENV_END]) + "\n"


def update_session_env_file(path: str, environ: dict | None = None) -> None:
    """Replace `path`'s `# ai-baton session-env begin/end` block in place — the plugin's SessionStart hook,
    run every session start, so a persisted $CLAUDE_ENV_FILE keeps picking up a changed
    `CLAUDE_PROJECT_DIR`/`BATON`/identity option instead of the first session's values freezing in place.
    A missing file counts as empty (a brand new $CLAUDE_ENV_FILE); any other read error (permission denied,
    a directory at `path`, undecodable bytes, …) is raised, not swallowed, and nothing is written. The old
    block is dropped wherever it sits, the kept text is given a trailing newline if it lacks one (so the
    fresh block never glues onto another writer's last line), and the fresh block is appended; it also
    exports `path` itself (absolute) as `SESSION_ENV_FILE_VAR`. The write
    itself is `fsutil.atomic_write` (temp file + `os.replace`, same directory, keeps the file's mode) so a
    reader never sees a torn file and a failure here also leaves `path` untouched. `fsutil` is
    imported here, not at module load: most callers of this file never touch `--update`, and a
    lone copy of `kit_profile.py` (a test double, a partial cache) should not need `fsutil.py`
    beside it just to be imported."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # same dir; a no-op if already there
    from fsutil import atomic_write  # noqa: E402
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    kept = _SESSION_ENV_BLOCK_RE.sub("", text)
    if kept and not kept.endswith("\n"):
        kept += "\n"
    atomic_write(path, kept + session_env_block(environ, env_file=os.path.abspath(path)))


def _workspace_env_root(environ: dict | None = None) -> Path | None:
    """The nearest ancestor of `CLAUDE_PROJECT_DIR` (itself included) holding an env store — a directory at
    `<ancestor>/.context/reference/env` — stopping below `$HOME` (never `~/.context`, #68); `None` when
    `CLAUDE_PROJECT_DIR` is unset or no such ancestor exists. The ONE presence test for "is this session inside a
    kit workspace" — `workspace_rules()` and `resolved_profile_block()` both call it, so a session outside a kit
    workspace never gets one of the two SessionStart blocks without the other."""
    env = os.environ if environ is None else environ
    proj = str(env.get("CLAUDE_PROJECT_DIR", "")).strip()
    if not proj:
        return None
    start, home = Path(proj).resolve(), Path.home().resolve()
    for base in (start, *start.parents):
        if base == home:  # never `~/.context` (#68)
            break
        if (base / ".context" / "reference" / "env").is_dir():
            return base
    return None


def workspace_rules(environ: dict | None = None, kit: Path | None = None) -> str:
    """The kit's always-on body (`WORKSPACE.md`) for the plugin's SessionStart hook to print into the session's
    context — a plugin cannot ship a CLAUDE.md, and on a plugin install the seeded `@.claude/WORKSPACE.md` import has
    no file to load (#3). "" unless `CLAUDE_PROJECT_DIR` is, or sits below, a kit workspace (a dir holding an env store
    — the plugin is installed per user, so other projects get nothing; a repo inside the workspace gets it, as a clone's
    parent CLAUDE.md reaches it) that does not import its own copy (a `.claude/` clone)."""
    kit = kit or KIT
    root = _workspace_env_root(environ)
    if root is None or (root / ".claude" / "WORKSPACE.md").is_file():
        return ""
    return (kit / "WORKSPACE.md").read_text(encoding="utf-8")  # unreadable in a kit workspace = broken: raise, the hook says so


# ── repo-level skills at the workspace root ───────────────────────────────────────────────────────────────────────
# A link in `<root>/.claude/skills` gives a repo's skill the trust of the workspace root, and cloning a repo is no such
# decision: the session start links the skills of the repos the user named in the env store, and of no other.
LINK_REPOS = "skills.link_repos"
# Characters of the line about removed links. It shares one hook output with the resolved profile (RESOLVED_PROFILE_BUDGET)
# and WORKSPACE.md (its cap is in kit_verify.py), and Claude Code replaces an output of more than 10,000 characters by a
# preview: too many repos in this line would cost the session its always-on rules.
REMOVED_LINKS_BUDGET = 700
_PLAIN_NAME = re.compile(r"[A-Za-z0-9_.+-]+")
# A folder one level below the workspace root: no slash, no leading dot (so not `.`, `..` or a dot-directory beside the
# repos), and no control character or lone surrogate (the command that names a repo is one line, the store is UTF-8).
_REPO_NAME = re.compile(r"[^./\x00-\x1f\x7f\ud800-\udfff][^/\x00-\x1f\x7f\ud800-\udfff]*")


def _cut(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


def shown_name(name: str) -> str:
    """A folder name for a message: as it is when plain, else its JSON spelling (one ASCII line), both cut. A repo
    chooses the names of its skill folders, so none reaches the log, a report or the session's context raw."""
    return _cut(name if _PLAIN_NAME.fullmatch(name) else json.dumps(name))


def _is_repo_name(value: object) -> bool:
    return isinstance(value, str) and _REPO_NAME.fullmatch(value) is not None


def link_repos_value(skills: object) -> tuple[list[str], str]:
    """`(names, problem)` of the env store's `skills` section: the repos its `link_repos` names, and one line naming
    what is malformed there and therefore ignored ("" when nothing is). Absent or null names no repo. The one reading
    of the setting: the session start, `kb.py config-set`, kit-verify and kit-health all ask here."""
    if skills is None:
        return [], ""
    if not isinstance(skills, dict):
        return [], f"skills is not an object with a link_repos list: {_cut(json.dumps(skills))}"
    entries = skills.get("link_repos")
    if entries is None:
        return [], ""
    if not isinstance(entries, list):
        return [], f"{LINK_REPOS} is not a list of folder names: {_cut(json.dumps(entries))}"
    names: list[str] = []
    bad: list[str] = []
    for entry in entries:
        if not _is_repo_name(entry):
            bad.append(_cut(json.dumps(entry)))
        elif entry not in names:
            names.append(entry)
    problem = f"{LINK_REPOS} holds {', '.join(bad)}: not the name of a folder in the workspace root (no slash, no leading dot)"
    return names, problem if bad else ""


def _store_of(root: Path) -> Path:
    """The content root whose env store speaks for the workspace `root`: `CONTEXT_ROOT` where it is set, else
    `<root>/.context`. Not `context_root()`: in a session started in a repo that has a `.context/` of its own it is the
    repo's, and the links at `root` must not follow that one."""
    env = os.environ.get("CONTEXT_ROOT", "").strip()
    return Path(env) if env else root / ".context"


def named_repos(root: Path) -> tuple[list[str], str]:
    """`link_repos_value` of the workspace `root`'s env store. No store names no repo; one that cannot be read names
    none either, and `problem` says why - never an exception, a session start goes on."""
    p = _store_of(root) / "reference" / "env" / "config.json"
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], ""
    except (OSError, ValueError) as e:  # ValueError: invalid JSON, or bytes that are not UTF-8
        return [], f"{p} cannot be read ({e})"
    return link_repos_value(cfg.get("skills")) if isinstance(cfg, dict) else ([], f"{p} is not a JSON object")


def name_repos_command(root: Path, repos: list[str], anywhere: bool = False) -> str:
    """The shell command that makes `repos` the whole `skills.link_repos` list of the workspace `root` (`config-set`
    replaces a list, so a caller passes the repos named already too). As the docs write it, for a session: `$BATON`, and
    `CONTEXT_ROOT` only where `kb.py` would find another store by itself. `anywhere`: the kit's path and the store
    spelled out, so that a copy into any terminal writes the same store (`kb.py` outside a workspace would start a new
    one beside the kit)."""
    store = _store_of(root)
    kb_py = shlex.quote(str(KIT / "context-db" / "bin" / "kb.py")) if anywhere else "$BATON/context-db/bin/kb.py"
    pin = anywhere or os.path.realpath(context_root()) != os.path.realpath(store)
    value = shlex.quote(json.dumps([r for r in repos if _is_repo_name(r)]))
    return (f"CONTEXT_ROOT={shlex.quote(os.path.abspath(store))} " if pin else "") + f"python3 {kb_py} config-set {LINK_REPOS} {value}"


def holds_plugin(skill: Path) -> bool:
    """True when the skill folder holds a `.claude-plugin` of any kind: Claude Code loads such a folder as a plugin and not
    as a skill, and naming a repo for its skills is no consent to that."""
    return os.path.lexists(skill / ".claude-plugin")


def repo_skills(root: Path, names: list[str] | None = None) -> list[tuple[str, Path]]:
    """`(repo, dir)` of every `<root>/<repo>/.claude/skills/<name>/` holding a `SKILL.md`, sorted by repo then name: of
    the repos in `names`, or of every repo when it is None (kit-health's look at what is not linked).
    Depth 1 only: a repo's own `.claude/worktrees/` (and any other nesting) is never looked at, and neither is a
    dot-directory beside the repos (`.worktrees`, `.context`). The dir is the path as the workspace spells it, not a
    resolved one, so a link made from it survives a moved checkout that keeps its place under `root`."""
    found: list[tuple[str, Path]] = []
    if names is None:
        try:
            names = [p.name for p in root.iterdir() if not p.name.startswith(".") and p.is_dir()]
        except OSError:
            return found
    for repo in sorted(names):
        try:
            dirs = sorted(p for p in (root / repo / ".claude" / "skills").iterdir()
                          if not p.name.startswith(".") and os.path.isfile(p / "SKILL.md"))
        except (OSError, ValueError):  # ValueError: a name this file system cannot spell
            continue
        found.extend((repo, p) for p in dirs)
    return found


def repo_skills_applicable(root: Path) -> bool:
    """False on a clone install: there `<root>/.claude` is the kit's own checkout, so `.claude/skills` is the kit's
    tracked skill dir and a link dropped into it would dirty the checkout. A plugin install keeps `<root>/.claude/skills`
    for the workspace's own use."""
    return not (root / ".claude" / "WORKSPACE.md").is_file()


def _repo_skill(link: Path, root: Path) -> Path | None:
    """The skill dir `<root>/<repo>/.claude/skills/<name>` that `link` points at; None when it is not a symlink or
    points anywhere else (a dot-directory is no repo). The root part of the target is compared as a folder, not as
    text: a link made while the workspace was reached by another spelling (a symlink it moved behind, a second mount,
    another case on a disk that ignores case) still loads, so it must still be known."""
    try:
        raw = os.readlink(link)
        t = Path(os.path.normpath(os.path.join(link.parent, raw)))  # a relative target is read from the link's own dir
        repo = t.parent.parent.parent
        if (t.parent.name != "skills" or t.parent.parent.name != ".claude" or repo.name[:1] in ("", ".")
                or not os.path.samefile(repo.parent, root)):
            return None
    except OSError:  # no symlink, or its target's root is gone
        return None
    return root / repo.name / ".claude" / "skills" / t.name


def repo_skill_links(root: Path, names: list[str]) -> list[tuple[Path, str, str]]:
    """`(link, repo, fault)` for each symlink in `<root>/.claude/skills` that points at a repo's skill dir: the only
    entries there a session start may remove. `fault` says why the link may not stay, "" when it may: `unnamed` (the
    repo is not in `names`), `stale` (no `SKILL.md` any more), `plugin` (`holds_plugin`)."""
    root = root.resolve()  # the hook and kit-health reach one workspace by different spellings; links carry the resolved one
    try:
        entries = sorted((root / ".claude" / "skills").iterdir())
    except OSError:
        return []
    out: list[tuple[Path, str, str]] = []
    for link in entries:
        skill = _repo_skill(link, root)
        if skill is None:
            continue
        repo = skill.parents[2].name
        if repo not in names:
            fault = "unnamed"
        elif not os.path.isfile(skill / "SKILL.md"):
            fault = "stale"
        else:
            fault = "plugin" if holds_plugin(skill) else ""
        out.append((link, repo, fault))
    return out


def link_repo_skills(root: Path) -> tuple[str, list[str]]:
    """The session start's step: link each skill of the repos `skills.link_repos` names (`repo_skills`) into
    `<root>/.claude/skills/<name>` and remove the links that may not stay (`repo_skill_links`). Claude Code loads a
    repo's `.claude/skills` only after the session reads or edits a file in that repo, so a session started at the
    workspace root, or one that drives a repo through its tools alone, would otherwise never see the skill.

    Returns `(said, notes)`: `said` is the one line for the session, "" unless this run removed links into a repo that
    is not named; `notes` go to the hook's log, one line each: a malformed setting, a skill not linked and why.

    Never touches a real skill dir or a link that points anywhere but into a repo's `.claude/skills`, and never links a
    skill dir that holds a `.claude-plugin`. A taken name is skipped (the first repo in sorted order wins a clash
    between repos). Silent and a no-op when the links are what the setting says; `<root>/.claude/skills` is created
    only when there is something to link."""
    root = root.resolve()
    if not repo_skills_applicable(root):
        return "", []
    names, problem = named_repos(root)
    notes = [f"repo skills: ignored in the env store: {problem}"] if problem else []
    removed: dict[str, int] = {}
    for link, repo, fault in repo_skill_links(root, names):
        if not fault:
            continue
        loaded = os.path.isdir(link)  # a dangling link loaded nothing: it goes without a word
        try:
            link.unlink()
        except FileNotFoundError:  # another session start removed it first, and says so
            continue
        except OSError as e:
            notes.append(f"repo skills: cannot remove the link {shown_name(link.name)}: {e}")
            continue
        if fault == "unnamed" and loaded:
            removed[repo] = removed.get(repo, 0) + 1
    dst = root / ".claude" / "skills"
    for repo, skill in repo_skills(root, names):
        what = f"{shown_name(skill.name)} in {shown_name(repo)}"
        link = dst / skill.name
        if holds_plugin(skill):
            notes.append(f"repo skills: {what} is never linked - it holds a .claude-plugin directory")
        elif os.path.lexists(link):
            if _repo_skill(link, root) != skill:
                notes.append(f"repo skills: {what} not linked - the name is taken in .claude/skills")
        else:
            try:
                dst.mkdir(parents=True, exist_ok=True)
                link.symlink_to(skill)
            except OSError as e:
                if _repo_skill(link, root) != skill:  # else another session start linked it first
                    notes.append(f"repo skills: cannot link {what}: {e}")
    return _removed_links_line(root, names, removed, problem) if removed else "", notes


def _removed_links_line(root: Path, names: list[str], removed: dict[str, int], problem: str) -> str:
    """What the session is told once, after `link_repo_skills` removed links into the repos of `removed`: how many, into
    which repos, why, and the command that names them. At most REMOVED_LINKS_BUDGET characters: past it the repos and the
    command are left to kit-health, which prints both."""
    links, repos = sum(removed.values()), sorted(removed)
    why = (f"a cloned repo's skills are now linked into .claude/skills only when the user names the repo in {LINK_REPOS}"
           + (f" (ignored as it is: {_cut(problem, 200)})" if problem else ""))
    line = (f"ai-baton: removed {links} skill link(s) into {', '.join(map(shown_name, repos))}: {why}. Tell the user; on "
            "their word, run this with only the repos they trust in the list: "
            + name_repos_command(root, names + repos, anywhere=True))
    return line if len(line) <= REMOVED_LINKS_BUDGET else (
        f"ai-baton: removed {links} skill link(s) into {len(repos)} repos: {why}. Tell the user; /kit-health lists the repos "
        "and prints the command that names them")


def unlinked_repo_skills(root: Path, names: list[str]) -> list[tuple[str, str, str]]:
    """`(name, repo, why)` for each skill of the repos in `names` that has no link at `<root>/.claude/skills/<name>`:
    `plugin` (it holds a `.claude-plugin`: never linked), `taken` (a real dir or a link elsewhere has the name) or
    `missing` (no session start has run since the skill appeared or the repo was named)."""
    root = root.resolve()
    out: list[tuple[str, str, str]] = []
    for repo, skill in repo_skills(root, names):
        link = root / ".claude" / "skills" / skill.name
        if _repo_skill(link, root) != skill:
            why = "plugin" if holds_plugin(skill) else "taken" if os.path.lexists(link) else "missing"
            out.append((skill.name, repo, why))
    return out


def unnamed_skill_repos(root: Path, names: list[str]) -> dict[str, int]:
    """`{repo: skills}` for each repo under `root` that `names` lacks: how many of its skills naming it would link."""
    out: dict[str, int] = {}
    for repo, skill in repo_skills(root.resolve()):
        if repo not in names and _is_repo_name(repo) and not holds_plugin(skill):
            out[repo] = out.get(repo, 0) + 1
    return out


# ── workspace-level agent files with a `tools:` allow-list (#809) ─────────────────────────────────────────────────
# A plugin install's agents inherit every session tool and its schema, because MCP ids carry the connector's name per
# install and the kit's own file cannot list them. `render-agents` writes `<root>/.claude/agents/<name>.md`: the kit's
# file with its `disallowedTools` line replaced by a `tools:` allow-list. A bare `subagent_type: "<name>"` resolves to
# that file; the plugin's own stays reachable as `ai-baton:<name>`.
# The rule: a rendered list is shorter than what the agent inherits only where the kit shows the agent does not need
# the missing tool; where it cannot, the render inherits. `base` is the built-in tools the agent's body and every
# spawner ask for (the audit is pinned in tests/test_agent_tools_render.py; nothing in the kit file's
# `disallowedTools` is ever granted). `systems` maps an MCP-backed `systems.*` flag to the env-store keys that name
# EVERY tool the agent reads there. Any other MCP-backed flag that is on (`kb.MCP_BACKED`) means a connector no key
# fully names (the runner's BI search, triage's chat reads), so the agent inherits — as it does when a needed key is
# unset or holds a name without its `mcp__<server>__` prefix.
AGENT_TOOLS: dict[str, dict] = {
    "review-runner": {"base": ("Bash", "Read", "Write", "Grep", "Glob", "Agent"),
                      "systems": {"jira": ("tracker.mcp_tools.search",)}},
    "triage": {"base": ("Bash", "Read", "Grep", "Glob", "WebFetch"),
               "systems": {"jira": ("tracker.mcp_tools.search",)}},
}
# The harness's project agents directory, relative to the workspace root: the one place Claude Code loads a
# workspace-level agent file from, so it names the harness's location, never the kit's (tests/test_plugin_install.py
# accepts this one definition line and no other literal `.claude/agents/` in the engine).
HARNESS_AGENTS_DIR = ".claude/agents/"
RENDER_MARK = "rendered"  # `metadata.rendered`: "<agent> <version> sha256:<kit file> env:<inputs> out:<written text>"
RENDER_FORMAT = 1  # bump when render_agent's output shape changes: the `env:` hash covers it, so a session start re-renders
MCP_ID = re.compile(r"mcp__[A-Za-z0-9_-]+__[A-Za-z0-9_.-]+")


def _h12(data: bytes | str) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()[:12]


def agent_render_applicable(root: Path, mode: str | None = None) -> bool:
    """False on a clone install: `<root>/.claude/agents/` is the kit's own committed dir there, so a render would leave
    the checkout modified. One order everywhere (setup, session start, kit-health): the mode setup.sh passes (`install-
    mode --to-record`, which says `clone` for a dev checkout beside a `.claude/` clone too), else the recorded
    `kit.install_mode`, and only when neither is known the `<root>/.claude/WORKSPACE.md` probe of
    `repo_skills_applicable` (a clone always has that file; a plugin workspace may keep an old copy of it)."""
    mode = mode or str(get("kit.install_mode") or "").strip()
    if mode:
        return mode != "clone"
    return repo_skills_applicable(root)


def _env_hash(agent: str, inputs: dict) -> str:
    """The `env:` hash: the env values the list is built from, the agent's `AGENT_TOOLS` entry and `RENDER_FORMAT` — so
    a changed store, a changed table or a changed render shape (a plugin update of this script alone) re-renders."""
    spec = {k: list(v) if isinstance(v, tuple) else v for k, v in AGENT_TOOLS[agent].items()}
    return _h12(json.dumps({"inputs": inputs, "spec": spec, "format": RENDER_FORMAT}, sort_keys=True, default=list))


def agent_tools(agent: str) -> tuple[list[str] | None, list[str], str, dict]:
    """`(tools, store_ids, why, inputs)` for `agent`: the allow-list to render, or None (inherit) with the reason;
    `store_ids` are the MCP ids the env store names for it (what `kit-health` requires a rendered list to hold);
    `inputs` every env value the answer was built from (its hash is recorded in the rendered file)."""
    spec = AGENT_TOOLS[agent]
    import kb  # noqa: E402 — kb imports this module, so not at the top
    systems = get("systems") or {}
    if not isinstance(systems, dict):
        systems = {}
    inputs: dict[str, object] = {f"systems.{f}": bool(systems.get(f)) for f in kb.MCP_BACKED}
    ids: list[str] = []
    why = ""
    for flag in kb.MCP_BACKED:
        if not systems.get(flag):
            continue
        keys = spec["systems"].get(flag)
        if keys is None:
            why = why or f"systems.{flag} is on and no env-store key names every tool {agent} reads there"
            continue
        for k in keys:
            v = get(k)
            v = v.strip() if isinstance(v, str) else ""
            inputs[k] = v
            if not v:
                why = why or f"{k} is unset"
            elif not MCP_ID.fullmatch(v):
                why = why or f"{k} holds `{v[:40]}`, not a full `mcp__<server>__<tool>` id"
            elif v not in ids:
                ids.append(v)
    if why:
        return None, ids, why, inputs
    return list(spec["base"]) + ids, ids, "", inputs


def _split_frontmatter(text: str) -> tuple[list[str], list[str]] | None:
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i], lines[i:]
    return None


def _fm_value(fm: list[str], key: str, nested: bool = False) -> str | None:
    pat = re.compile(rf"^{'  ' if nested else ''}{re.escape(key)}:\s*(.*)$")
    for ln in fm:
        m = pat.match(ln)
        if m:
            return m.group(1).strip().strip('"').strip("'")
    return None


def _without_mark(text: str) -> str:
    return "\n".join(ln for ln in text.split("\n") if not ln.startswith(f"  {RENDER_MARK}: "))


def _kit_agent(agent: str, kit: Path) -> tuple[bytes, list[str], list[str], str]:
    src = kit / "agents" / f"{agent}.md"
    raw = src.read_bytes()
    parts = _split_frontmatter(raw.decode("utf-8"))
    if parts is None:
        raise ValueError(f"{src}: no frontmatter")
    return raw, parts[0], parts[1], _fm_value(parts[0], "version", nested=True) or "?"


def render_agent(agent: str, kit: Path | None = None) -> tuple[str, list[str] | None, str]:
    """`(text, tools, why)`: the workspace-level file for `agent` — the kit's file with every other frontmatter key and
    its whole body, a `metadata.rendered` line, and `tools:` in place of `disallowedTools` (kept when it inherits)."""
    raw, fm, rest, version = _kit_agent(agent, kit or KIT)
    tools, _ids, why, inputs = agent_tools(agent)
    out: list[str] = ["---", f"# Rendered by kit_profile.py render-agents from the kit's agents/{agent}.md and the env "
                      "store; a session start re-renders it when either changes, so an edit here is replaced."]
    placed = marked = False
    for ln in fm:
        if ln.startswith("disallowedTools:") and tools is not None:
            out.append("tools: " + ", ".join(tools))
            placed = True
            continue
        out.append(ln)
        if ln.rstrip() == "metadata:":
            out.append("\0MARK")
            marked = True
    if tools is not None and not placed:
        out.append("tools: " + ", ".join(tools))
    if not marked:
        out += ["metadata:", "\0MARK"]
    body = "\n".join(out + rest)
    mark = (f'  {RENDER_MARK}: "{agent} {version} sha256:{_h12(raw)} env:{_env_hash(agent, inputs)} '
            f'out:{_h12(body.replace(chr(0) + "MARK" + chr(10), ""))}"')
    return body.replace("\0MARK", mark), tools, why


def _rendered_file(path: Path) -> dict | None:
    """The parts of a workspace agent file `render_agent` wrote: {agent, version, sha, env, out, edited, text, tools};
    None when the file is not one (no `metadata.rendered` line) or unreadable. `edited`: its text no longer hashes to
    the `out:` it was written with (a hand edit)."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    parts = _split_frontmatter(text)
    if parts is None:
        return None
    mark = _fm_value(parts[0], RENDER_MARK, nested=True)
    if not mark:
        return None
    bits = mark.split()
    tag = {b.split(":", 1)[0]: b.split(":", 1)[1] for b in bits[2:] if ":" in b}
    tools = _fm_value(parts[0], "tools")
    return {"agent": bits[0] if bits else "", "version": bits[1] if len(bits) > 1 else "",
            "sha": tag.get("sha256", ""), "env": tag.get("env", ""), "out": tag.get("out", ""),
            "edited": tag.get("out", "") != _h12(_without_mark(text)), "text": text,
            "tools": None if tools is None else [t.strip() for t in tools.split(",") if t.strip()]}


def _keep_bak(dst: Path, text: str) -> Path | None:
    """Keep `text` (the edited file as it was read) beside `dst`, never over another copy: `<name>.md.bak` created
    exclusively; an existing one with the same text is enough (None); one with other text keeps its place and this copy
    takes `<name>.md.<UTC stamp>.bak` (a counter on a second clash in the same second)."""
    names = [dst.name + ".bak", f"{dst.name}.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.bak"]
    names += [f"{names[1][:-4]}-{i}.bak" for i in range(1, 10)]
    for name in names:
        bak = dst.with_name(name)
        try:
            with open(bak, "x", encoding="utf-8") as f:
                f.write(text)
            return bak
        except FileExistsError:
            try:
                if bak.read_text(encoding="utf-8") == text:
                    return None
            except (OSError, UnicodeDecodeError):
                pass
    raise OSError(f"no free .bak name beside {dst}")


def render_agents(root: Path, kit: Path | None = None, mode: str | None = None, only_stale: bool = False) -> list[str]:
    """Write `<root>/.claude/agents/<agent>.md` for every agent in `AGENT_TOOLS`; one line per agent. A file there that
    `render_agent` did not write (no `metadata.rendered` line) is the workspace's own and is left alone; a rendered
    file edited by hand is kept (`_keep_bak`) before it is replaced; the write itself is atomic (`fsutil.atomic_write`:
    a temp file in the same directory, then a rename). A clone install gets one line and nothing written. `only_stale`
    (the session-start path): touch only a rendered file whose recorded kit-file or env hash (`_env_hash`) differs from
    the current one, or whose text was edited by hand — no write, no line otherwise. Raises OSError on a failed write."""
    kit = kit or KIT
    if not agent_render_applicable(root, mode):
        return [] if only_stale else ["agents: a clone install — the committed agents/ files load as they are; nothing is rendered"]
    from fsutil import atomic_write  # noqa: E402
    msgs: list[str] = []
    for agent in AGENT_TOOLS:
        dst = root / HARNESS_AGENTS_DIR / f"{agent}.md"
        got = _rendered_file(dst) if dst.exists() else None
        if dst.exists() and got is None:
            if not only_stale:
                msgs.append(f"agents: {dst} is the workspace's own (not rendered by the kit) — left alone")
            continue
        if only_stale:
            if got is None:
                continue
            raw = _kit_agent(agent, kit)[0]
            if (got["sha"] == _h12(raw) and got["env"] == _env_hash(agent, agent_tools(agent)[3])
                    and not got["edited"]):
                continue
        text, tools, why = render_agent(agent, kit)
        if got is not None and got["text"] == text:
            state = "unchanged"
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if got is not None and got["edited"]:
                bak = _keep_bak(dst, got["text"])  # the text that was judged edited, never a re-read
                msgs.append(f"agents: replaced a changed file, the old text is {bak or dst.with_name(dst.name + '.bak')}")
            atomic_write(dst, text)
            state = "re-rendered" if only_stale else "rendered"
        how = f"tools: {', '.join(tools)}" if tools is not None else f"inherits every session tool ({why})"
        msgs.append(f"agents: {dst} {state} — {how}")
    return msgs


def refresh_agents(environ: dict | None = None) -> list[str]:
    """The SessionStart path (`session-env --update`): re-render a workspace's rendered agent files whose kit file or
    env inputs changed since the last render (a plugin update, an env-init that turned a system on). Never raises:
    any failure is one line for the hook log, and the session starts normally."""
    try:
        ws = _workspace_env_root(environ)
        return render_agents(ws, only_stale=True) if ws is not None else []
    except (Exception, SystemExit) as e:  # noqa: BLE001 — a hook never fails a session start
        return [f"agents: the session-start re-render failed: {e}"]


def agent_render_findings(root: Path, kit: Path | None = None) -> list[tuple[str, str]]:
    """kit-health § 4's rows for the workspace-level agent files, as `(level, text)` with level `ok` | `warn` | `err`:
    `err` when a rendered `tools:` list lacks an MCP id the env store names (or restricts an agent the store now leaves
    to inherit), `warn` when a file is missing, is the workspace's own, or was rendered from another kit version or
    another text of the kit's file. A clone install is one `ok` line: nothing is rendered there."""
    kit = kit or KIT
    if not agent_render_applicable(root):
        return [("ok", "agents: a clone install — the committed `agents/` files load; nothing is rendered (#809)")]
    fix = "start a new session (it re-renders), or run `python3 $BATON/context-db/bin/kit_profile.py render-agents --root <workspace root>`"
    out: list[tuple[str, str]] = []
    for agent in AGENT_TOOLS:
        rel = f"`{HARNESS_AGENTS_DIR}{agent}.md`"
        dst = root / HARNESS_AGENTS_DIR / f"{agent}.md"
        if not dst.exists():
            out.append(("warn", f"agents: {rel} not rendered — `{agent}` inherits every session tool; run "
                        "`python3 $BATON/context-db/bin/kit_profile.py render-agents --root <workspace root>`"))
            continue
        got = _rendered_file(dst)
        if got is None:
            out.append(("warn", f"agents: {rel} is the workspace's own, not rendered by the kit — it shadows the kit's "
                        f"`{agent}`; remove it, then run `python3 $BATON/context-db/bin/kit_profile.py render-agents "
                        "--root <workspace root>`"))
            continue
        raw, _fm, _rest, version = _kit_agent(agent, kit)
        want, ids, why, _inputs = agent_tools(agent)
        bad = False
        if got["tools"] is not None:
            lacking = [i for i in ids if i not in got["tools"]]
            if lacking:
                out.append(("err", f"agents: {rel}'s `tools:` lacks {', '.join(f'`{i}`' for i in lacking)} that the env "
                            f"store names — `{agent}` cannot call it; {fix}"))
                bad = True
            elif want is None:
                out.append(("err", f"agents: {rel} restricts `{agent}` to a `tools:` list, but {why} — it must inherit; {fix}"))
                bad = True
            elif got["tools"] != want:
                out.append(("warn", f"agents: {rel}'s `tools:` differs from the render ({', '.join(want)}); {fix}"))
                bad = True
        elif want is not None:
            out.append(("warn", f"agents: {rel} inherits every session tool, but the env store now names its tools; {fix}"))
            bad = True
        if got["version"] != version:
            out.append(("warn", f"agents: {rel} was rendered from kit version {got['version'] or '?'} of `{agent}`, the "
                        f"kit's is {version}; {fix}"))
            bad = True
        elif got["sha"] != _h12(raw):
            out.append(("warn", f"agents: {rel} was rendered from another text of the kit's `{agent}` (same version); {fix}"))
            bad = True
        if not bad:
            out.append(("ok", f"agents: {rel} matches the kit and the env store — "
                        + (f"{len(got['tools'] or [])} tools" if got["tools"] is not None else f"inherits ({why})")))
    return out


FOOTER = "session `{}`"  # the bare self-identifier — no AI attribution anywhere (owner decision, 2026-09-28)


_STALE_WARNED: set = set()


def _row_text_live(text: str) -> bool:
    """False only when a session row's frontmatter `status` is `ended`."""
    m = re.match(r"---\r?\n(.*?)\r?\n---", text, re.S)
    st = re.search(r"^status:[ \t]*[\"']?([^\"'\s#]*)", m.group(1), re.M) if m else None
    return not (st and st.group(1) == "ended")


def _session_row_live(name: str, root: Path | None = None) -> bool:
    """False only when the store (`root`, default the workspace's) was read and has no `sessions/<name>.md`, or its
    frontmatter `status` is `ended`. True when the row is active — and when the store cannot be read (a transient
    error must not make the footer disappear)."""
    root = context_root() if root is None else root
    try:
        text = (root / "sessions" / f"{name}.md").read_text(encoding="utf-8")
    except FileNotFoundError:
        return not root.is_dir()  # no store at all = unreadable, not "no row"
    except (OSError, UnicodeDecodeError):
        return True
    return _row_text_live(text)


def session_name() -> str:
    """The registry name of the running session (`session-register` writes it to the session's scratch dir), or "".
    Cross-checked against the store: a recorded name whose `sessions/<name>.md` is missing or `ended` is stale (a
    walkthrough or fixture once wrote it) and reads as "" with one stderr line — a wrong name never reaches a PR
    body silently. An unreadable store keeps the recorded name."""
    try:
        p = scratch() / "session-name"
        n = p.read_text(encoding="utf-8").strip() if p.is_file() else ""
    except (OSError, ScratchError):
        return ""
    if n and not _session_row_live(n):
        if n in _STALE_WARNED:  # `footer` and the resolved-profile block both ask: one line per process
            return ""
        _STALE_WARNED.add(n)
        print(f"kit_profile: ignoring the recorded session name {n!r} ({p}): no active sessions/{n}.md in "
              f"{context_root()} — stale scratch file, footer left bare", file=sys.stderr)
        return ""
    return n


def footer() -> str:
    """The self-identifier a session ends its own PRs and PR comments with: `` session `<name>` ``. Never a
    "Generated with" / `Co-Authored-By` attribution line — dropped on purpose (owner decision, 2026-09-28): it reads
    as noise, and the session name already points back to the registry row. "" when no session is registered (a
    bare "Generated with" fallback is exactly what goes away — nothing to append)."""
    n = session_name()
    return FOOTER.format(n) if n else ""


RESOLVED_PROFILE_HEADER = "resolved profile (kit_profile.py get):"
RESOLVED_PROFILE_BUDGET = 600  # bytes — the SessionStart context is not the place for an env-store dump
RESOLVED_PROFILE_MARKER = "\n…(truncated — kit_profile.py get <key> for the rest)"


def _profile_value(key: str) -> str:
    """One `kit_profile.py get <key>` value for the resolved-profile block: `<unset>` for a missing or empty key —
    never a traceback, so a session with no env store (or one missing this key) still starts — and `<redacted>`
    for a value shaped like a secret (`leak_shapes.SECRET_SHAPES`: a GitHub/Slack/GitLab token, an AWS access
    key, a private key header), so a mis-filed config value never reaches a session's own context. The raw value
    otherwise — this function never shows anything `get()` does not already print."""
    v = get(key)
    s = "" if v is None else str(v)
    if not s:
        return "<unset>"
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # same dir; a no-op if already there
    import leak_shapes  # noqa: E402
    for rx, _what in leak_shapes.SECRET_SHAPES:
        if re.search(rx, s):
            return "<redacted>"
    return s


def resolved_profile_lines() -> list[str]:
    """The SessionStart hook's "resolved profile" block — the stable facts a session reads most (tracker
    kind/key_regex/url_template, `github.review_bot`, the `systems.*` flags that are true) plus the footer line,
    or, before any session name is registered for this run, a one-line note that the footer appears after
    `session-register`. Every value is `_profile_value`'s: value-safe and traceback-free even with no env store."""
    flags = get("systems") or {}
    on = sorted(k for k, v in flags.items() if v)
    lines = [
        RESOLVED_PROFILE_HEADER,
        f"  tracker: kind={_profile_value('tracker.kind')} key_regex={_profile_value('tracker.key_regex')} "
        f"url_template={_profile_value('tracker.url_template')}",
        f"  github.review_bot={_profile_value('github.review_bot')}",
        f"  systems on: {', '.join(on) if on else '<none>'}",
    ]
    lines.append(f"  footer: {footer()}" if session_name() else
                 "  footer: none yet — `session-register` records the name; then `kit_profile.py footer` (this block shows it from the next session start)")
    return lines


def resolved_profile_block(environ: dict | None = None) -> str:
    """`resolved_profile_lines()` joined into the text the SessionStart hook prints to stdout (the same channel as
    the WORKSPACE.md injection — never into `$CLAUDE_ENV_FILE`), always ending in a newline and never over
    `RESOLVED_PROFILE_BUDGET` bytes: under budget, unchanged; over it, cut to the budget minus the truncation
    marker, with the marker appended, so a line is trimmed rather than silently dropped whole. "" outside a kit
    workspace — gated on the SAME presence test `workspace_rules()` uses (`_workspace_env_root`), so a session in
    an unrelated project never gets a stray block full of `<unset>` placeholders; a store that exists but lacks a
    key still shows `<unset>` per key, unchanged. Never raises: any failure computing it (a malformed config.json —
    e.g. `systems` holding a string instead of a mapping — or anything else) is caught whole, one line to stderr
    (`kit_profile: resolved profile skipped: <ExcType>: <msg>`), "" returned instead — the SessionStart hook's
    env-file write and exit code must never depend on this block (hooks.json's `||` fallback would otherwise blame
    a successful write on the profile block's own crash)."""
    if _workspace_env_root(environ) is None:
        return ""
    try:
        text = "\n".join(resolved_profile_lines())
        data = text.encode("utf-8")
        if len(data) <= RESOLVED_PROFILE_BUDGET:
            return text + "\n"
        marker = RESOLVED_PROFILE_MARKER.encode("utf-8")
        keep = max(RESOLVED_PROFILE_BUDGET - len(marker) - 1, 0)  # -1: the trailing newline every return carries
        return data[:keep].decode("utf-8", errors="ignore") + RESOLVED_PROFILE_MARKER + "\n"
    except Exception as e:
        print(f"kit_profile: resolved profile skipped: {type(e).__name__}: {e}", file=sys.stderr)
        return ""


REPO_SLUG_RE = re.compile(r"^([A-Za-z0-9][\w.-]*)/([A-Za-z0-9][\w.-]*)$")


def repo_is_public(owner: str, repo: str) -> bool | None:
    """`gh api repos/<owner>/<repo> --jq .private`, inverted — None when `gh` cannot answer (not installed,
    offline, the repo is unknown to this token, a timeout): the caller then assumes public rather than silently
    skipping the scan (a scan that runs when it didn't strictly need to costs a moment; one that never runs
    because a lookup glitched is exactly the leak this tool exists to catch)."""
    import subprocess
    try:
        r = subprocess.run(["gh", "api", f"repos/{owner}/{repo}", "--jq", ".private"],
                           env=gh_env(), capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    out = r.stdout.strip().lower()
    return {"true": False, "false": True}.get(out) if r.returncode == 0 else None


def public_text_hits(text: str, cfg: dict, owner: str) -> tuple[list[tuple[int, str, str]], list[str]]:
    """(hits, loader errors) for `text`, about to be posted to a repo owned by `owner`: the generic leak shapes
    plus this environment's own `tracker.key_regex` (`leak_shapes.shapes`, case-insensitive — a session-name
    lane can lower-case a tracker key, e.g. `key-123-topic`), this environment's own configured values
    (`leak_shapes.configured_values` — org, `tracker.repos` full slug AND bare name, Slack channels/domain,
    `tz_default`, `leaks.markers`, `.context/` domains — the SAME set `kit-health`'s leak scan uses, so the two
    never disagree on what counts as this environment's own value), and a cross-org `<org>/<repo>#<n>`
    reference (`leak_shapes.cross_org_shapes`). Deliberately narrower than kit-health's own scan in two ways:
    no kit-dependency exclusion (this is not the kit's own tree, nothing here is "the kit naming itself") and
    no identity values (mentioning yourself in your own issue/PR is normal, not a leak).

    When `owner` is this environment's own `github.org`, an `<org>/<repo>` hit — the org-path shape, or a
    `tracker.repos` full slug of that org — is dropped when `<repo>` is itself a public repo of `org`: an
    ordinary cross-repo reference within one's own public work, same as the full-URL form already is
    (`cross_org_shapes` already carries the different-org case). Every other finding, including a
    private/internal repo of `org`, an `@<org>/<team>` handle, a bare repo name and any hit when `owner` is a
    different org, is untouched (`_resolve_same_owner_org_hits`)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import leak_shapes  # noqa: E402  — same dir
    errors: list[str] = []
    tracker = cfg.get("tracker") or {}
    pats = leak_shapes.shapes(tracker.get("kind"), tracker.get("key_regex"), ignore_case=True)
    try:
        import kb  # noqa: E402  — same dir
        facts = kb.all_facts()
    except (OSError, ValueError, KeyError, SystemExit) as e:
        facts = {}
        errors.append(f"env-store tables could not be read ({e}) — the value scan is shapes-only until that is fixed")
    vpats, verrors = leak_shapes.configured_values(cfg, facts)
    pats += vpats + leak_shapes.cross_org_shapes(owner)
    hits = leak_shapes.scan(text, pats)
    org = str((cfg.get("github") or {}).get("org") or "")
    if org and owner.lower() == org.lower():
        hits = _resolve_same_owner_org_hits(hits, org, text)
    return hits, errors + verrors


def _resolve_same_owner_org_hits(hits: list[tuple[int, str, str]], org: str,
                                 text: str) -> list[tuple[int, str, str]]:
    """`hits` (from a scan of `text`) with every `<org>/<repo>` entry — `leak_shapes.ORG_PATH_WHAT`, or a
    `leak_shapes.TRACKER_REPO_WHAT` slug owned by `org` — resolved against `org`'s own public repos: the hit is
    dropped when `repo_is_public(org, repo)` is True, kept unchanged when False (a private or internal repo of
    `org` is still a leak), and kept with a note appended to `what` when the lookup cannot answer (`None` — no
    `gh`, no network, a timeout, a non-zero exit or output `repo_is_public` cannot parse) — a failed lookup
    must read as "still a hit", never silently as "clean". A match its line also carries as `@<org>/<name>` is
    a team handle, not a repo path: kept, no lookup (a public repo that happens to share the team's name must
    not clear it). One lookup per distinct `repo`, cached here for the single call this is used from."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import leak_shapes  # noqa: E402  — same dir
    lines = text.split("\n")  # `leak_shapes.scan` numbers the lines of this same split, from 1
    prefix = org.lower() + "/"
    cache: dict[str, bool | None] = {}
    out: list[tuple[int, str, str]] = []
    for n, what, matched in hits:
        is_path = what == leak_shapes.ORG_PATH_WHAT and "/" in matched
        is_slug = what == leak_shapes.TRACKER_REPO_WHAT and matched.lower().startswith(prefix)
        if (is_path or is_slug) and "@" + matched not in lines[n - 1]:
            repo = matched.split("/", 1)[1].rstrip(".-")  # the path shape takes a sentence's closing period along
            repo = repo[:-len(".git")] if repo.endswith(".git") else repo
            if repo not in cache:
                cache[repo] = repo_is_public(org, repo)
            public = cache[repo]
            if public is True:
                continue
            if public is None:
                what = f"{what} (repo visibility lookup failed — kept)"
        out.append((n, what, matched))
    return out


def public_text_check(path: str, repo: str, *, public: bool | None = None) -> int:
    """`kit_profile.py public-text-check <file> --repo <owner/repo>`'s engine — exit 0 (not applicable, or
    scanned clean), 1 (hits — one line per hit on stdout, `<line>: <what> <redacted>`, never the value itself —
    `leak_shapes.redact()`), 2 (usage: a bad `--repo` slug or an unreadable `<file>`), 3 (the env store could not
    be loaded, or its tables were malformed — the value half of the scan did not run, so a clean result would be
    a false negative; callers must treat exit 3 as "do not post", the same as a hit, never as exit 0). Applies
    only when `repo` is public (skips the `gh api` lookup for `repo` itself when `public` is already known —
    True/False, the CLI's `--public`/`--private`) and is not one of this environment's OWN `tracker.repos` —
    this environment's own facts in its own repos are not a leak, they are the repo doing its job. `public`
    does not cover the text: where `repo`'s owner is this environment's `github.org`, each distinct
    `<org>/<repo>` the text names still costs one `gh api` lookup (`_resolve_same_owner_org_hits`), so only a
    text that names none is checked without the network."""
    m = REPO_SLUG_RE.match(repo)
    if not m:
        print(f"kit_profile: public-text-check: {repo!r} is not an <owner>/<repo> slug", file=sys.stderr)
        return 2
    owner, name = m.group(1), m.group(2)
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        print(f"kit_profile: public-text-check: cannot read {path}: {e}", file=sys.stderr)
        return 2
    cfg = load(strict=False)
    own_repos = {str(r).strip().lower() for r in (cfg.get("tracker") or {}).get("repos") or []}
    if f"{owner}/{name}".lower() in own_repos:
        print(f"public-text-check: {owner}/{name} is one of this environment's own tracker.repos — not scanned")
        return 0
    is_public = public if public is not None else repo_is_public(owner, name)
    if is_public is None:
        print(f"public-text-check: could not tell whether {owner}/{name} is public (gh unavailable or unreachable) "
              f"— scanning anyway", file=sys.stderr)
        is_public = True
    if not is_public:
        print(f"public-text-check: {owner}/{name} is not public — not scanned")
        return 0
    hits, errors = public_text_hits(text, cfg, owner)
    if errors:
        # a loader/value-set error must never fall through to exit 0 "clean" — that reads as a negative result
        # when the value half of the scan silently never ran (kit-health's own docstring forbids exactly this:
        # a swallowed error must never look like a scan that came back clean).
        print("public-text-check: could not load the env store's values — not checked", file=sys.stderr)
        for e in errors:
            print(f"public-text-check: {e}", file=sys.stderr)
        return 3
    if not hits:
        print(f"public-text-check: {path}: clean")
        return 0
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import leak_shapes  # noqa: E402  — same dir
    for n, what, matched in hits:
        print(f"{n}: {what} {leak_shapes.redact(what, matched)}")
    return 1


NEEDS_ARG = {"review-bot": "<owner/repo>", "template": "<type>", "identity-source": "<WORKSPACE_* variable>", "get": "<dotted.config.key>"}


def main(argv: list[str]) -> int:
    """Exit codes (docs/engine-cli.md): 0 ok · 1 the thing asked about is absent (`get`, `plugin`) · 2 usage / I/O error."""
    cmd = argv[1] if len(argv) > 1 else "name"
    if cmd in NEEDS_ARG and len(argv) < 3:
        print(f"kit_profile: `{cmd}` needs {NEEDS_ARG[cmd]} — kit_profile.py {cmd} {NEEDS_ARG[cmd]}", file=sys.stderr)
        return 2
    if cmd == "name":
        print(name())
    elif cmd == "dir":
        print("")
    elif cmd == "env":
        print(ENV_DIR)
    elif cmd == "context":
        print(context_root())
    elif cmd == "source":
        print(source())
    elif cmd == "list":
        print("\n".join(available()))
    elif cmd == "domains":
        print("\n".join(domains()))
    elif cmd == "tz":
        print(tz())
    elif cmd == "zone":
        print(zone()[0].key)  # the zone actually rendered — UTC when WORKSPACE_TZ is unknown
    elif cmd == "template":
        t = template(argv[2])
        print(t or "")
    elif cmd == "scratch" and "--sweep-orphan-pr-review" in argv[2:]:
        try:
            own = scratch()
            gone = sweep_orphan_pr_review(skip=own)
        except (ScratchError, OSError) as e:
            print(f"kit_profile: {e}", file=sys.stderr)
            return 2
        for t, freed, why in gone:
            print(f"removed {t} ({freed} bytes): {why}")
        if not gone:
            print("no orphan pr-review scratch to remove")
    elif cmd == "scratch" and "--sweep-pr-review" in argv[2:]:
        try:
            gone, freed = sweep_pr_review()
        except (ScratchError, OSError) as e:
            print(f"kit_profile: {e}", file=sys.stderr)
            return 2
        print(f"removed {gone} ({freed} bytes)" if freed else "no pr-review scratch to remove")
    elif cmd == "scratch":
        rest = [a for a in argv[2:] if a != "--stable"]
        try:
            print(scratch(rest[0] if rest else None, stable="--stable" in argv[2:]))
        except ScratchError as e:
            print(f"kit_profile: {e}", file=sys.stderr)
            return 2
    elif cmd == "session-name":
        # the registry name this session registered under (session-register records it), exit 1 when none
        n = session_name()
        if not n:
            return 1
        print(n)
    elif cmd == "footer":
        # the last line of every PR body and PR comment a session posts on its OWN PRs (pr-open, pr-watch)
        print(footer())
    elif cmd == "identity-env":
        # for a SessionStart hook / shell callers: eval "$(python3 kit_profile.py identity-env)" — prints an export line per
        # identity value set through plugin userConfig, nothing otherwise (settings.local.json is never echoed)
        for var, value in identity_env().items():
            print(f"export {var}={shlex.quote(value)}")
    elif cmd == "session-env":
        rest = argv[2:]
        if rest and rest[0] == "--update":
            if len(rest) < 2:
                print("kit_profile: `session-env --update` needs <file> — kit_profile.py session-env --update <file>", file=sys.stderr)
                return 2
            target = rest[1]
            try:
                update_session_env_file(target)
            except OSError as e:
                print(f"kit_profile: session-env --update {target} failed: {e}", file=sys.stderr)
                return 2
            # the "resolved profile" block goes to stdout — the SessionStart context — never into <file>
            sys.stdout.write(resolved_profile_block())
            # a plugin workspace's rendered agent files follow a kit update or a changed env store (#809); the lines
            # go to stderr, which the hook appends to its log, and never change the exit
            for line in refresh_agents():
                print(f"kit_profile: {line}", file=sys.stderr)
                if "replaced a changed file" in line:  # the user's own text moved: say so in the session too
                    print(f"ai-baton: {line}")
        else:
            # the plugin's SessionStart hook: identity-env plus CLAUDE_PROJECT_DIR (#3)
            for var, value in session_env().items():
                print(f"export {var}={shlex.quote(value)}")
    elif cmd == "workspace-rules":
        # the plugin's SessionStart hook: WORKSPACE.md on stdout (→ the session's context) for a plugin-path workspace (#3)
        sys.stdout.write(workspace_rules())
    elif cmd == "link-repo-skills":
        # the plugin's SessionStart hook: the skills of the repos the user named, visible from a session started at the
        # workspace root. stdout is the session's context: one line, only when links were removed. The notes are stderr.
        try:
            ws = _workspace_env_root()
            said, notes = link_repo_skills(ws) if ws is not None else ("", [])
        except (Exception, SystemExit) as e:  # noqa: BLE001 — a hook never fails a session start
            said, notes = "", [f"repo skills: the session-start step failed: {type(e).__name__}: {e}"]
        for line in notes:
            print(line, file=sys.stderr)
        if said:
            print(said)
    elif cmd == "install-mode":
        # clone | plugin | dev-checkout (#34); --to-record: the mode setup.sh writes to `kit.install_mode`
        detected = install_mode()
        if "--to-record" in argv[2:]:
            print(mode_to_record(recorded_install_mode(), detected, context_root().parent))
        else:
            print(detected)
    elif cmd == "mode-hint":
        # one MODES entry for this kit's mode: kit_ref (how a workspace shell names the kit) | workspace_md | makefile
        v = mode_hint(argv[2]) if len(argv) > 2 and argv[2] in ("kit_ref", "workspace_md", "makefile") else None
        if v is None:
            print("mode-hint: kit_ref | workspace_md | makefile", file=sys.stderr)
            return 2
        print(str(v).lower() if isinstance(v, bool) else v)
    elif cmd == "plugin":
        # `repo commit version` of a plugin install, nothing (exit 1) on a clone
        p = plugin_install()
        if p is None:
            return 1
        print(json.dumps(p))
    elif cmd == "identity-source":
        # `option` | `env` | `` for one WORKSPACE_* variable — the source, never the value
        print(identity_source(argv[2]))
    elif cmd == "gh-env":
        # for shell callers: eval "$(python3 kit_profile.py gh-env)" — prints nothing when there is no prefix
        p = gh_token_prefix()
        if p and not os.environ.get(p[0]):
            print(f"export {p[0]}={shlex.quote(p[1])}")
    elif cmd == "review-facts":
        # the pr-review scripts' GitHub facts as one JSON line; `--need a,b` exits 1 (one stderr line per fact,
        # naming where it is set) when a listed fact is empty — the JSON is still printed for the rest
        rest = argv[2:]
        repo = None   # `--repo <owner/repo>`: review_bot is that repo's, resolved as `review-bot` does
        if rest[:1] == ["--repo"] and len(rest) >= 2 and re.fullmatch(r"[\w.-]+/[\w.-]+", rest[1]):
            repo, rest = rest[1], rest[2:]
        need: list[str] = []
        if rest[:1] == ["--need"] and len(rest) == 2:
            need = [k for k in rest[1].split(",") if k]
        elif rest:
            need = ["?"]
        unknown = [k for k in need if k not in REVIEW_FACT_SOURCES]
        if unknown:
            print(f"kit_profile: `review-facts` takes [--need {','.join(REVIEW_FACT_SOURCES)}] — not a fact: "
                  f"{', '.join(unknown)}", file=sys.stderr)
            return 2
        try:
            facts = review_facts(repo=repo)
        except ReviewBotAbsent as e:   # the same case `review-bot` answers with exit 1
            print(f"kit_profile: review-facts: {e}", file=sys.stderr)
            return 1
        except ValueError as e:
            print(f"kit_profile: review-facts: {e}", file=sys.stderr)
            return 2
        print(json.dumps(facts))
        missing = review_facts_missing(facts, need)
        for line in missing:
            print(f"kit_profile: review-facts: {line}", file=sys.stderr)
        return 1 if missing else 0
    elif cmd == "review-bot":
        # one resolver for the review bot of a repo (pr-watch scripts, pr-event-brief, pr-open): exit 1 = no value anywhere
        if len(argv) != 3 or not re.fullmatch(r"[\w.-]+/[\w.-]+", argv[2]):
            print("kit_profile: `review-bot` needs one <owner/repo> — kit_profile.py review-bot <owner/repo>", file=sys.stderr)
            return 2
        try:
            bot = review_bot_for(argv[2])
        except ValueError as e:
            print(f"kit_profile: review-bot: {e}", file=sys.stderr)
            return 2
        if bot is None:
            print("kit_profile: review-bot: neither github.review_bots nor github.review_bot is in the env store", file=sys.stderr)
            return 1
        print(bot)
    elif cmd == "render-agents":
        # setup.sh (#809): the review agents' workspace-level files with a `tools:` allow-list from the env store
        rest = argv[2:]
        opts: dict[str, str] = {}
        while len(rest) >= 2 and rest[0] in ("--root", "--mode") and rest[0] not in opts and rest[1]:
            opts[rest[0]], rest = rest[1], rest[2:]
        if rest or "--root" not in opts or opts.get("--mode", "plugin") not in MODES:
            print("kit_profile: `render-agents` needs --root <workspace> [--mode clone|plugin|dev-checkout] — "
                  "kit_profile.py render-agents --root <workspace> [--mode <install mode>]", file=sys.stderr)
            return 2
        root = Path(opts["--root"])
        if not root.is_dir():
            print(f"kit_profile: render-agents: {root} is not a directory", file=sys.stderr)
            return 2
        try:
            print("\n".join(render_agents(root, mode=opts.get("--mode"))))
        except (OSError, ValueError, UnicodeDecodeError) as e:
            print(f"kit_profile: render-agents: {e}", file=sys.stderr)
            return 2
    elif cmd == "get":
        rest = argv[2:]
        nonempty = "--nonempty" in rest
        rest = [a for a in rest if a != "--nonempty"]
        if not rest:
            print(f"kit_profile: `get` needs {NEEDS_ARG['get']} — kit_profile.py get [--nonempty] {NEEDS_ARG['get']}", file=sys.stderr)
            return 2
        key = rest[0]
        alias = DEPRECATED_ALIASES.get(key)
        if alias:
            print(f"kit_profile: {key} is deprecated — read {alias}", file=sys.stderr)
            key = alias
        v = get(key)
        if v is None or (nonempty and is_empty(v)):
            return 1
        print(v if isinstance(v, (str, int, float)) and not isinstance(v, bool) else json.dumps(v))
    elif cmd == "public-text-check":
        rest = argv[2:]
        usage = ("kit_profile: `public-text-check` needs <file> --repo <owner/repo> [--public|--private] — "
                 "kit_profile.py public-text-check <file> --repo <owner/repo> [--public|--private]")
        file_path, repo, force_public, force_private, i, bad = None, None, False, False, 0, False
        while i < len(rest):
            tok = rest[i]
            if tok == "--repo" and i + 1 < len(rest):
                repo, i = rest[i + 1], i + 2
            elif tok == "--public":
                force_public, i = True, i + 1
            elif tok == "--private":
                force_private, i = True, i + 1
            elif file_path is None and not tok.startswith("--"):
                file_path, i = tok, i + 1
            else:
                bad, i = True, len(rest)
        if bad or file_path is None or not repo or (force_public and force_private):
            print(usage, file=sys.stderr)
            return 2
        public = True if force_public else (False if force_private else None)
        return public_text_check(file_path, repo, public=public)
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


def cli(argv: list[str]) -> int:
    """main() with the exit-code contract applied: a `SystemExit("<message>")` from the library (an unreadable or invalid
    store) is one stderr line and exit 2, not Python's default exit 1 for a message."""
    try:
        return main(argv)
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    raise SystemExit(cli(sys.argv))
