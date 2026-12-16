#!/bin/sh
# shellcheck shell=dash  # run as `sh` everywhere (README, workspace.mk); dash has `local`
# sync-check.sh — is the .claude kit, and the env/content stores it drives, in step?
# Non-fatal, a few lines on stderr. Run by `make -C .claude/context-db session-register` (and
# `sync-check`), so every session sees at registration whether the previous session's background
# sync silently failed, whether local commits on main can never leave this machine (main is
# PR-only), or whether origin has moved on (a release tag is waiting; on `kit.channel main`, a PR
# merged) — and, beyond git, whether the env store or content store has fallen behind the kit's own
# capability flags or settings/types, or the content store's resolve rule drifted from the derived one.
# Exit 0 always; the WARN lines are the signal —
# silence means "in step". So every state that is NOT "in step" says so: not a git checkout (outside a plugin install,
# which kit-health reports itself), no origin/main to compare with, or a git call that failed.
#
#   sh .claude/sync-check.sh            # prints nothing when everything is in step
OFFLINE_WARN_DAYS=3      # an offline laptop is normal; warn once no fetch has reached origin for this long
PENDING_STALE_SECS=300   # a sync's fetch is bounded at 60 s (sync.sh); `pending` older than this = the run was killed

HERE="$(cd "$(dirname "$0")" && pwd)"
SYNC="make -C '$(dirname "$HERE")' claude_sync"  # with its folder: whoever reads the hint may stand anywhere
warn() { printf 'WARN kit sync: %s\n' "$*" >&2; }
is_epoch() { case "$1" in ''|*[!0-9]*) return 1 ;; esac; }

state=""
if [ -f "$HERE/.sync-status" ]; then
  # `<utc-ts> <state> <detail>` — states in sync.sh's header; `ok` and a fresh `pending` are silent
  read -r ts state detail <"$HERE/.sync-status"
  now=$(date -u +%s)
  first=${detail%% *}
  case "$state" in
    error) warn "last sync at $ts failed — $detail; run \`$SYNC\` and read its tail" ;;
    pending)
      if is_epoch "$first" && [ $((now - first)) -ge "$PENDING_STALE_SECS" ]; then
        warn "the sync started at $ts never finished (killed mid-fetch, e.g. the terminal closed) — nothing is known about origin since; run \`$SYNC\`"
      fi ;;
    offline)
      if is_epoch "$first" && [ $((now - first)) -ge $((OFFLINE_WARN_DAYS * 86400)) ]; then
        since=${detail#* since }
        warn "origin unreachable for $(((now - first) / 86400)) day(s), since ${since%% *} — offline, or a DNS/proxy problem? run \`$SYNC\` once online and read its tail"
      fi ;;
  esac
fi

# check_kit — the kit's main is never pushed from here: warn on local commits, on being behind
# (the release channel: the highest release tag origin/main contains is not in HEAD yet — commits
# nobody released are not "behind"; `kit.channel main`, or no release tag yet: origin/main itself),
# on a non-main checkout, a missing pre-push guard, and uncommitted changes.
check_kit() {
  local dir=$1 label=kit
  cd "$dir" || { warn "$label: cannot enter $dir — sync state unknown"; return 0; }
  # a worktree or submodule has a .git FILE, so ask git, not the filesystem
  if [ "$(git rev-parse --is-inside-work-tree 2>/dev/null)" != true ]; then
    mode=$(python3 "$dir/context-db/bin/kit_profile.py" install-mode 2>/dev/null)
    # a plugin install has no checkout by design, and `.claude` without git is the copy sync.sh itself
    # skips (docs/packaging.md) — both are kit-health's to report, not this script's; anything else
    # (a broken/foreign directory) is a state worth flagging here
    case "$mode" in
      plugin|clone) ;;
      *) warn "$label: $dir is not a git checkout (install mode '${mode:-unknown}') — sync state unknown; re-clone or re-run setup.sh" ;;
    esac
    return 0
  fi
  if ! git remote get-url origin >/dev/null 2>&1; then
    warn "$label: no \`origin\` remote — nothing to compare with; \`git remote add origin <kit repo>\` and \`$SYNC\`"
  elif ! git rev-parse --verify -q origin/main >/dev/null; then
    warn "$label: no origin/main ref (never fetched?) — \`$SYNC\` fetches it"
  elif ! ahead=$(git rev-list --count origin/main..HEAD 2>&1); then
    warn "$label: could not compare HEAD with origin/main (git: $ahead) — sync state unknown"
  elif ! behind=$(git rev-list --count HEAD..origin/main 2>&1); then
    warn "$label: could not compare HEAD with origin/main (git: $behind) — sync state unknown"
  else
    [ "$ahead" -gt 0 ] && warn "$label: $ahead local commit(s) on main that will never be pushed — main is PR-only: \`git branch <topic> && git reset --hard origin/main\`, open a PR from <topic>"
    # the same channel and tag choice as sync.sh
    tag=""
    if [ "$(git config --get kit.channel 2>/dev/null || true)" != main ]; then
      tag="$(git for-each-ref --merged origin/main --sort=-version:refname --format='%(refname:short)' 'refs/tags/v[0-9]*' 2>/dev/null | head -n 1)"
    fi
    if [ -n "$tag" ]; then
      if ! git merge-base --is-ancestor "refs/tags/$tag" HEAD 2>/dev/null; then
        # a tag --accept already rejected has no .sync-preview and is not "waiting". While
        # .sync-status still says `error …` the rejection was reported above; once a later run
        # replaced that line (offline, pending) nothing else names it, so it is said here
        rejtag=""
        [ -f "$dir/.sync-rejected" ] && rejtag="$(cut -d' ' -f1 "$dir/.sync-rejected" 2>/dev/null)"
        if [ "$rejtag" != "$tag" ]; then
          warn "$label: release $tag is waiting (what it changes: .sync-preview) — \`$SYNC\` applies it"
        elif [ "$state" != error ]; then
          warn "$label: release $tag failed verification and is not applied (reason: .sync-rejected) — \`$SYNC\` verifies it again"
        fi
      fi
    elif [ "$behind" -gt 0 ]; then
      warn "$label: origin/main is $behind commit(s) ahead (a PR merged) — \`$SYNC\` fast-forwards"
    fi
  fi
  branch="$(git symbolic-ref -q --short HEAD 2>/dev/null || echo DETACHED)"
  [ "$branch" != main ] && warn "$label: checked out on '$branch' — .claude/ must stay on main; branch work lives in a worktree under .worktrees/"
  [ "$(git config --get core.hooksPath 2>/dev/null)" = "$dir/hooks" ] || warn "$label: pre-push guard not installed — \`$SYNC\` installs it (core.hooksPath)"
  if ! git diff --quiet || ! git diff --cached --quiet || [ -n "$(git ls-files --others --exclude-standard)" ]; then
    warn "$label: uncommitted changes in .claude/ — main is PR-only, nothing commits them: move them to a branch worktree and open a PR"
  fi
}

check_kit "$HERE"
# env store behind the kit's capability flags: kit-verify fails and re-gated skills read as off until migrated
rc=0; python3 "$HERE/context-db/bin/kb.py" migrate --check >/dev/null 2>&1 || rc=$?
[ "$rc" -ne 0 ] && [ "$rc" -ne 3 ] && warn "\`kb.py migrate --check\` failed (exit $rc) — no or unreadable env store? \`python3 \$BATON/context-db/bin/kb.py init --blank\` creates one"
[ "$rc" -eq 3 ] && warn "env store predates the kit's capability flags — \`python3 \$BATON/context-db/bin/kb.py migrate\` (keeps values, lists what it changed)"
# content store behind the kit's settings/types (exit 6), or its `resolve` rule drifted from the derived one
# (exit 7): a cheap record comparison only, no whole-store `ctx validate`. Drift wins the exit code over behind,
# so a store that is both answers 7 — its stdout still carries a `behind:` line (printed first), read here so
# neither finding hides the other
rc=0; adopt_out=$(python3 "$HERE/context-db/bin/ctx_adapter.py" adopt --check --no-validate 2>/dev/null) || rc=$?
store_behind=""
[ "$rc" -eq 6 ] && store_behind=1
[ "$rc" -eq 7 ] && printf '%s\n' "$adopt_out" | grep -q '^behind: ' && store_behind=1
[ -n "$store_behind" ] && warn "content store predates the kit's settings/types — \`python3 \$BATON/context-db/bin/ctx_adapter.py adopt\` (records a fresh digest, brings the store's settings/types forward)"
[ "$rc" -eq 7 ] && warn "content store's resolve rule drifted from the derived one — \`ctx resolve <key>\` misses the context doc: \`python3 \$BATON/context-db/bin/ctx_adapter.py adopt\` rewrites it (\`adopt --replace\` when the store's ctx-store.json was edited here); \`adopt --check\` names each setting"
exit 0
