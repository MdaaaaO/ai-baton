#!/bin/sh
# shellcheck shell=dash  # run as `sh` everywhere (README, workspace.mk); dash has `local`
# sync.sh — keep the .claude kit in step with origin, PR-only: the kit is PULLED (fast-forward),
# never committed or pushed from here. Kit changes travel branch → PR → merge on GitHub;
# a versioned pre-push hook (hooks/pre-push, installed via core.hooksPath by this script and
# setup.sh) refuses any push to the kit's `main`. Nothing else is synced: an environment's facts
# live in the local env store (.context/reference/env/, never in git), its prose in
# .context/reference/environment.md. Idempotent, lock-guarded; exits 0 except 3 when another run holds
# the lock, or 1 when --accept's manifest verification ran and failed (see below — it is also run from
# a SessionEnd hook, which ignores the exit; --accept itself never comes from that hook).
#
# Channel: by default the kit follows the highest `v[0-9]*` release tag that `origin/main` contains
# (it tracks `main` directly before the first release tag exists). `git config kit.channel main`
# opts a checkout back into the old behaviour — always fast-forward straight to `origin/main`. On the
# release channel a tag newer than HEAD is never applied by a bare run: it only writes the ignored
# .sync-preview (the commits, the changed skills/agents/hooks, and the other files a clone runs
# unattended) and the status `held <tag>`, so a SessionEnd run never applies an update unattended.
# The one optional argument, --accept, applies the held tag — passed by `make claude_sync`, never by
# the SessionEnd hook.
#
# Before --accept fast-forwards to a release tag, it verifies the tag's attested manifest
# (`docs/contributing.md` § Releases, `context-db/bin/release_manifest.py`): download the tag's
# `manifest.txt` release asset, `gh attestation verify` it against `.github/workflows/release.yml`
# (owner/repo parsed from the checkout's own `origin` URL, never hardcoded), and check the
# manifest's `commit <sha>` line against the tag's own commit. `kit.channel main` never verifies —
# it has no tag to check. Three outcomes:
#   the check ran and passed    → applies as before, status `ok …`
#   the check ran and FAILED    → applies nothing: `gh attestation verify` rejected the manifest
#                                  (any failure of that call other than "no answer from GitHub" —
#                                  see below — rejects, an HTTP 404 included), or the manifest names
#                                  a different commit than the tag; status `error <reason>`, the
#                                  reason also on stderr, and (unlike every other FAIL cause) this
#                                  one exits 1 instead of 0 — `--accept` only ever runs in the
#                                  foreground, so the failure must be loud. The tag and reason are
#                                  also remembered in the ignored `.sync-rejected` (one line: `<tag>
#                                  <reason>`), so the next unattended run reports the same rejection
#                                  as `error` again instead of `held <tag>`; re-running `--accept` on
#                                  that tag verifies from scratch (a fixed release goes through), and
#                                  the file is removed once a release applies or a later tag is held
#   the check CANNOT run        → applies anyway: no `gh` on PATH or one too old for `gh
#                                  attestation`, `gh` not authenticated, an origin off github.com (an
#                                  ssh host alias such as `github.com-work` counts — it is left
#                                  unparsed, never guessed at), a `manifest.txt` that could not be
#                                  downloaded for any reason at all (no asset, network, timeout,
#                                  anything else — a release cut before the manifest existed never
#                                  has one), or the verify call itself got no answer from GitHub
#                                  (network, timeout, a rate limit, a server error, bad credentials —
#                                  gh's own rejection of the manifest is never read as this, even
#                                  when its wording overlaps); status `ok …` with the standalone word
#                                  `unverified` in the detail — the word and the reason live in
#                                  `.sync-status` and in `make claude_sync`'s output for this run only;
#                                  `sync-check.sh` does not warn on it. The durable mark is
#                                  `.sync-unverified` (below) — `kit-health` § 1 reads that, not
#                                  `.sync-status`, so the warning survives past this one run
#
#   sh .claude/sync.sh [--accept]       (from the workspace root, or via `make claude_sync`)
#
# Outcome is recorded in .sync-status (ignored; one line: `<utc-ts> <state> <detail>`) so a later
# session can see what a background sync did — the SessionEnd hook swallows all output.
# `sync-check.sh` (run by `make -C .claude/context-db session-register`) reads it. States:
#   pending <epoch> …           written just before the fetch; still there later = the run was killed
#   ok <what>                   fetched; fast-forwarded, already in step, or already past the held tag
#                                (" unverified (<reason>)" appended when --accept applied a release
#                                tag whose manifest attestation could not be checked)
#   held <tag>                  a newer release tag is waiting in .sync-preview; `make claude_sync`
#                                applies it (unless .sync-rejected still names this exact tag — then
#                                the run reports `error` instead, below, rather than holding again
#                                what --accept already refused)
#   offline <epoch> since <ts>  the fetch could not resolve/reach origin; <epoch> = first run of the streak
#   error <reason>              needs the user: off main, dirty, ahead, fetch failed or timed out, ff
#                                failed, an accepted release tag failed manifest verification, or a
#                                previously rejected tag is still waiting (.sync-rejected)
# A run that finds the lock busy logs `skipped`, exits 3 and leaves .sync-status alone (the holder writes it).
# The sync reports `error` — and pulls nothing — when .claude/ is not on main, has uncommitted
# changes, or carries local commits on main: each of those is work that must move to a branch + PR.
#
# .sync-rejected (ignored; one line: `<tag> <reason>`) remembers a release tag `--accept` rejected,
# so a later unattended run (no --accept) reports `error` for that tag instead of writing `held
# <tag>` over the rejection — see the verify_release outcomes above. Removed once a release applies
# (verified or unverified) or the held tag moves past the one it names.
#
# .sync-unverified (ignored; one line: `<commit-sha> <reason>`, the same "unverified (<reason>)" text
# `.sync-status` carries for that one run) is the durable mark of an applied-but-unverified release: it
# stays, unlike `.sync-status`, past the run that wrote it, so `kit-health` § 1 keeps warning until a
# later --accept verifies the release or `main` moves to another commit. Written when --accept
# applies a release the manifest check could not run on (a later --accept whose check runs and
# rejects that commit rewrites it as `<commit-sha> rejected (<reason>)`); removed once `main` no
# longer points at the commit it names (a later fast-forward, verified or not, or anything else
# that moves the branch — checked once at the end of every run) or once a later --accept on that
# same, still-current commit gets a verified answer (sync_release below). The branch is compared,
# not HEAD: a run made while the checkout is detached or on another branch refuses to sync and
# must not drop the mark of the release `main` still points at.
set -u
FETCH_TIMEOUT="${SYNC_FETCH_TIMEOUT:-60}"  # seconds; Claude Code does not enforce an async hook's `timeout` (docs/sync.md)
LOCK_WAIT="${SYNC_LOCK_WAIT:-30}"          # seconds to wait for another sync.sh's flock
LOG_KEEP=200                               # sync.log is trimmed to its last LOG_KEEP lines

ACCEPT=""
for _arg in "$@"; do [ "$_arg" = "--accept" ] && ACCEPT=1; done

HERE="$(cd "$(dirname "$0")" && pwd)"
LOG="$HERE/sync.log"
STATUS="$HERE/.sync-status"
PREVIEW="$HERE/.sync-preview"
REJECTED="$HERE/.sync-rejected"
UNVERIFIED="$HERE/.sync-unverified"
FAIL=""; PULLED=""; OFFLINE=""; HELD=""; ERRF=""; VERIFY_SUFFIX=""; VERIFY_FAIL=""
VERIFY_ERRF=""; VERIFY_DIR=""; REJECT_REASON=""

log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >>"$LOG"; }
status() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >"$STATUS"; }
# " (v0.3.0)" on a release commit, " (v0.3.0+2)" two commits after it, "" before the first release tag
kit_version() {
  d="$(git describe --tags --match 'v[0-9]*' --long 2>/dev/null)" || return 0
  n="${d%-g*}"; n="${n##*-}"; t="${d%-*-g*}"
  [ "$n" = 0 ] && printf ' (%s)' "$t" || printf ' (%s+%s)' "$t" "$n"
}

# with_timeout <secs> <cmd…> — GNU `timeout` (Linux), `gtimeout` (macOS coreutils), else a shell
# watchdog that polls once a second and TERMs the command. Exit 124 when the time ran out.
with_timeout() {
  local secs=$1 pid wd rc; shift
  if command -v timeout >/dev/null 2>&1; then timeout "$secs" "$@"; return; fi
  if command -v gtimeout >/dev/null 2>&1; then gtimeout "$secs" "$@"; return; fi
  "$@" & pid=$!
  ( n=0; while [ "$n" -lt "$secs" ]; do sleep 1; kill -0 "$pid" 2>/dev/null || exit 0; n=$((n + 1)); done
    kill -TERM "$pid" 2>/dev/null ) >/dev/null 2>&1 9>&- &
  wd=$!
  wait "$pid"; rc=$?
  kill "$wd" 2>/dev/null; wait "$wd" 2>/dev/null
  [ "$rc" -eq 143 ] && rc=124
  return "$rc"
}

# fetch_offline <stderr-file> — did the fetch fail because origin could not be resolved or reached?
fetch_offline() {
  grep -Eqi 'could not resolve (host|hostname)|temporary failure in name resolution|name or service not known|nodename nor servname|failed to connect|couldn.t connect to server|network is unreachable|no route to host|connection (refused|timed out)|operation timed out' "$1"
}

# fetch_tail <stderr-file> — the last 3 non-blank lines of a failed fetch, trimmed and joined with " | " on
# one line (capped), so the log line and `.sync-status` say why without opening the stderr block.
fetch_tail() {
  sed 's/^[[:space:]]*//;s/[[:space:]]*$//' "$1" | tr -s ' \t' '  ' | awk 'NF { a[++n] = $0 }
    END { s = (n > 3 ? n - 2 : 1); for (i = s; i <= n; i++) printf "%s%s", (i > s ? " | " : ""), a[i] }' | cut -c1-300
}

# sq <string> — the string in single quotes (an embedded ' becomes '\''), so a printed command pastes safely.
sq() {
  printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

# fetch_remedy <stderr-file> — one line naming the fix when git rejected a ref update; empty otherwise.
# A release tag that moved on origin is rejected (`would clobber existing tag`) and stays rejected on
# every later run: the fetch never forces tags, since a moved release tag is what the manifest check
# is there to catch. Deleting the local tag lets the next run fetch origin's copy.
fetch_remedy() {
  local tags qtags="" t here
  tags="$(grep 'would clobber existing tag' "$1" | sed -n 's/^[[:space:]]*!\{0,1\}[[:space:]]*\[rejected\][[:space:]]*\([^[:space:]]*\).*/\1/p' | tr '\n' ' ' | sed 's/ $//')"
  here="$(sq "$HERE")"
  if [ -n "$tags" ]; then
    # shellcheck disable=SC2086  # word-split on purpose: tag names hold no whitespace (the sed stops at it)
    for t in $tags; do qtags="${qtags:+$qtags }$(sq "$t")"; done
    printf 'tag %s moved on origin and git will not overwrite it; check it is a legitimate retag, then git -C %s tag -d %s (the next sync fetches origin'"'"'s copy)' "$tags" "$here" "$qtags"
  elif grep -q '\[rejected\]' "$1"; then
    printf 'git rejected a ref update; run git -C %s fetch --tags origin by hand to see which' "$here"
  fi
}

# gh_unreachable <stderr-file> — did a `gh` call fail without an answer to its question: the network
# (`gh` words these its own way, Go's net errors, so fetch_offline's git wording alone would miss
# them), a rate limit, a server error, or credentials github refused? A 404 is an answer.
gh_unreachable() {
  fetch_offline "$1" || grep -Eqi 'no such host|dial tcp|i/o timeout|tls handshake timeout|error connecting to|rate limit|bad credentials|HTTP (401|403|429|5[0-9][0-9])' "$1"
}

# release_tag — the highest `v[0-9]*` tag reachable from origin/main (the pattern kit_version()
# already matches), or empty before the first release tag.
release_tag() {
  git for-each-ref --merged origin/main --sort=-version:refname --format='%(refname:short)' \
    'refs/tags/v[0-9]*' 2>/dev/null | head -n 1
}

# ff_to <ref> <label> — fast-forward HEAD to <ref>; <label> (e.g. " (v1.2.3)") is appended to the
# log's sha line and to PULLED, or kit_version() is used when <label> is empty (the main channel).
ff_to() {
  local ref=$1 label=$2 before; before="$(git rev-parse --short HEAD 2>/dev/null)"
  if git merge -q --ff-only "$ref" >>"$LOG" 2>&1; then
    PULLED="kit@$(git rev-parse --short HEAD)$label"
    [ "kit@$before$label" = "$PULLED" ] || log "kit: main at $(git rev-parse --short HEAD)${label:-$(kit_version)} (was $before)"
    return 0
  fi
  log "kit: ERROR fast-forward to $ref failed"; FAIL="kit fast-forward to $ref failed (see sync.log)"; return 1
}

# write_preview <tag> <from> <to> — the ignored .sync-preview a held run writes instead of applying:
# the commits between HEAD and the tag, the changed skills/agents/hooks, and the other files a clone
# runs unattended (git hooks, settings.json, setup.sh, this script, sync-check.sh, the kit's bin/, context-db/Makefile, the engine's own context-db/bin/).
write_preview() {
  local tag=$1 from=$2 to=$3
  {
    printf 'release %s held — `make claude_sync` applies it (or `sh sync.sh --accept`)\n\n' "$tag"
    printf 'commits:\n'
    git log --oneline "$from..$to" 2>/dev/null
    printf '\nchanged skills/agents/hooks:\n'
    git diff --name-only "$from" "$to" -- skills/ agents/ hooks/ 2>/dev/null
    printf '\nother files that run unattended:\n'
    git diff --name-only "$from" "$to" -- settings.json setup.sh sync.sh sync-check.sh bin/ context-db/Makefile context-db/bin/ 2>/dev/null
  } >"$PREVIEW"
  log "kit: held $tag — wrote $(basename "$PREVIEW")"
}

# origin_owner_repo — "<owner>/<repo>" parsed from the checkout's own configured `remote.origin.url`
# (ssh, https, or ssh:// form, including an explicit port on the ssh:// form, e.g.
# `ssh://git@github.com:22/o/r` or `ssh://git@ssh.github.com:443/o/r`; a trailing ".git" is
# stripped); empty when there is no origin, or it is not a github.com (or ssh.github.com) remote.
# The host must be exactly `github.com` or `ssh.github.com`, in the host position: after an optional
# `<scheme>://` and an optional `<user>@`, nothing else — `notgithub.com/o/r` does not match just
# because the substring is there, and neither does another host with `github.com` in its path
# (`https://host.example/github.com/o/r`). An ssh host alias such as `git@github.com-work:o/r` (an SSH config
# `Host` entry some people point at github.com, with `-work` not part of any real github.com
# hostname) stays unparsed on purpose — it is never guessed at, so it reads as "not github.com" and
# verify_release leaves it unverified rather than trusting a hostname that is not actually
# github.com's. Never hardcode a slug: this is the one place that reads it. The literal config
# value (`git config --get`), not `git remote get-url` — the latter expands any
# `url.<base>.insteadOf` rewrite, which would hand back whatever the rewrite target is, not the
# github.com slug the rest of this function depends on.
origin_owner_repo() {
  local url
  url="$(git config --get remote.origin.url 2>/dev/null)" || return 0
  printf '%s\n' "$url" \
    | sed -E -n 's#^([A-Za-z][A-Za-z0-9+.-]*://)?([^@/]+@)?(github\.com|ssh\.github\.com)(:[0-9]+)?[:/]+([^/]+/[^/]+)/?$#\5#p' \
    | sed -E 's#\.git$##'
}

# verify_release <tag> <commit> — before an accepted release tag is applied, check it against its
# attested manifest the way docs/contributing.md § Releases documents: download the tag's
# `manifest.txt` release asset, `gh attestation verify` it against release.yml, then check the
# manifest's own `commit <sha>` line against <commit> (release_manifest.py's tree-hash check needs a
# checkout already at that commit, which this is about to become — not yet, so it is not run here).
# Sets $VERIFY_SUFFIX and returns 0 when the update may still be applied: "" when fully verified, or
# "unverified (<reason>)" when the check could not run at all — no `gh` on PATH, `gh` not
# authenticated or too old to know `gh attestation`, a manifest.txt that could not be downloaded for
# any reason at all (no asset, network, timeout, anything else — a release cut before the manifest
# existed never has one), or the verify call itself got no answer (network, timeout, a rate limit, a
# server error, bad credentials). Sets $FAIL and $REJECT_REASON (the same failure, without the
# "nothing applied" wrapper, for the caller to remember in .sync-rejected) and returns 1 only when
# the check RAN and FAILED: `gh attestation verify` rejected the manifest — any failure of that call
# that is not "no answer" counts, an HTTP 404 included — or the manifest names a different commit
# than the tag; either way nothing is applied.
verify_release() {
  local tag=$1 commit=$2 owner_repo manifest line rc
  VERIFY_SUFFIX=""
  if ! command -v gh >/dev/null 2>&1; then
    VERIFY_SUFFIX="unverified (no gh on PATH)"; return 0
  fi
  # the origin first: a checkout whose origin is no github.com remote never calls `gh` at all
  owner_repo="$(origin_owner_repo)"
  if [ -z "$owner_repo" ]; then
    VERIFY_SUFFIX="unverified (could not derive owner/repo from origin)"; return 0
  fi
  # a gh from before `gh attestation` existed cannot run the check; its help is local, no network
  if ! gh attestation verify --help >/dev/null 2>&1; then
    VERIFY_SUFFIX="unverified (this gh has no attestation command — update gh)"; return 0
  fi
  # mktemp only — no guessable fallback name; cleanup() removes these two (global names) on exit too
  VERIFY_ERRF="$(mktemp 2>/dev/null)" || { VERIFY_SUFFIX="unverified (mktemp failed)"; return 0; }
  if ! with_timeout "$FETCH_TIMEOUT" gh auth status --hostname github.com >"$VERIFY_ERRF" 2>&1; then
    rm -f "$VERIFY_ERRF"; VERIFY_ERRF=""
    VERIFY_SUFFIX="unverified (gh not authenticated or unreachable)"; return 0
  fi
  VERIFY_DIR="$(mktemp -d 2>/dev/null)" || {
    rm -f "$VERIFY_ERRF"; VERIFY_ERRF=""
    VERIFY_SUFFIX="unverified (mktemp failed)"; return 0
  }
  rc=0
  with_timeout "$FETCH_TIMEOUT" gh release download "$tag" --repo "$owner_repo" \
    --pattern manifest.txt --dir "$VERIFY_DIR" >"$VERIFY_ERRF" 2>&1 || rc=$?
  if [ "$rc" -eq 124 ]; then
    log "kit: manifest download for $tag timed out after ${FETCH_TIMEOUT}s"
    VERIFY_SUFFIX="unverified (manifest download timed out)"
    rm -rf "$VERIFY_DIR"; VERIFY_DIR=""; rm -f "$VERIFY_ERRF"; VERIFY_ERRF=""; return 0
  elif [ "$rc" -ne 0 ]; then
    # whatever the reason — no asset, a network blip, a timeout somewhere upstream, anything else —
    # a manifest that cannot be downloaded only ever means "unverified", never a rejection
    if grep -Eqi 'no asset|not found|404' "$VERIFY_ERRF"; then
      VERIFY_SUFFIX="unverified (release $tag has no manifest.txt asset)"
    elif fetch_offline "$VERIFY_ERRF"; then
      VERIFY_SUFFIX="unverified (offline — could not reach github)"
    else
      VERIFY_SUFFIX="unverified (manifest download failed: $(head -n1 "$VERIFY_ERRF"))"
    fi
    log "kit: manifest download for $tag failed (exit $rc): $(head -n1 "$VERIFY_ERRF")"
    rm -rf "$VERIFY_DIR"; VERIFY_DIR=""; rm -f "$VERIFY_ERRF"; VERIFY_ERRF=""; return 0
  fi
  manifest="$VERIFY_DIR/manifest.txt"
  if [ ! -f "$manifest" ]; then
    VERIFY_SUFFIX="unverified (release $tag has no manifest.txt asset)"
    rm -rf "$VERIFY_DIR"; VERIFY_DIR=""; rm -f "$VERIFY_ERRF"; VERIFY_ERRF=""; return 0
  fi
  rc=0
  with_timeout "$FETCH_TIMEOUT" gh attestation verify "$manifest" --repo "$owner_repo" \
    --signer-workflow "$owner_repo/.github/workflows/release.yml" >"$VERIFY_ERRF" 2>&1 || rc=$?
  # a verify that never got an answer (timed out, github went away after the download, a rate limit
  # or a server error) is "could not run", not a verdict — but a real verdict always wins first: gh
  # prints "Sigstore verification failed" / "Policy verification failed" on a genuine rejection, and
  # that must never be read as "no answer" just because the same output also carries network-ish
  # wording. Only gh's own rejection of the manifest fails the check: that wording, or any other
  # failure once "no answer" is ruled out — an HTTP 404 included.
  if [ "$rc" -eq 124 ] || { [ "$rc" -ne 0 ] && ! grep -Eqi 'verification failed' "$VERIFY_ERRF" \
       && gh_unreachable "$VERIFY_ERRF"; }; then
    log "kit: attestation verify for $tag got no answer (exit $rc): $(head -n1 "$VERIFY_ERRF")"
    VERIFY_SUFFIX="unverified (attestation verify got no answer from github)"
    rm -rf "$VERIFY_DIR"; VERIFY_DIR=""; rm -f "$VERIFY_ERRF"; VERIFY_ERRF=""; return 0
  elif [ "$rc" -ne 0 ]; then
    log "kit: ERROR attestation verify failed for $tag: $(head -n1 "$VERIFY_ERRF")"
    FAIL="kit: release $tag failed manifest attestation verify ($(head -n1 "$VERIFY_ERRF")) — nothing applied"
    REJECT_REASON="attestation verify rejected it: $(head -n1 "$VERIFY_ERRF")"
    VERIFY_FAIL=1
    rm -rf "$VERIFY_DIR"; VERIFY_DIR=""; rm -f "$VERIFY_ERRF"; VERIFY_ERRF=""; return 1
  fi
  line="$(head -n1 "$manifest")"
  rm -f "$VERIFY_ERRF"; VERIFY_ERRF=""
  if [ "$line" != "commit $commit" ]; then
    log "kit: ERROR manifest commit mismatch for $tag: '$line' vs 'commit $commit'"
    FAIL="kit: release $tag manifest names a different commit ('$line', expected commit $commit) — nothing applied"
    REJECT_REASON="manifest names a different commit ('$line', expected commit $commit)"
    VERIFY_FAIL=1
    rm -rf "$VERIFY_DIR"; VERIFY_DIR=""; return 1
  fi
  rm -rf "$VERIFY_DIR"; VERIFY_DIR=""
  return 0
}

# sync_release <tag> — the default (release) channel: nothing to do when HEAD is already at <tag> or
# already past it (e.g. a channel switch back from `main`); without --accept, holds (preview + status
# `held <tag>`, applies nothing) — unless .sync-rejected already names this exact tag, in which case
# the run reports `error` instead of holding again what --accept already refused (a later tag is
# held as usual, and the stale rejection is cleared); with --accept, verifies the tag's manifest
# (verify_release above) and fast-forwards to it — unless the check ran and failed, in which case
# nothing is applied and the rejection is remembered in .sync-rejected for the next unattended run.
#
# Already at <tag> and --accept is given: usually a no-op, except when .sync-unverified still marks
# this exact commit unverified — then the manifest is checked again (the user is asking on purpose,
# e.g. after fixing `gh`), so a release that now verifies can clear its own mark. A check that still
# cannot run refreshes the stored reason and says `unverified` in this run's status again; one that
# runs and fails reports `error` (exit 1) and rewrites the mark as `<commit-sha> rejected (<reason>)`
# — the release stays applied, nothing is rolled back, and `kit-health` § 1 reports an error with
# that reason from then on (the status line's `error` only lasts until the next plain run). A
# `rejected` mark is only ever removed, never turned back into `unverified`: a later check that
# cannot run leaves it as it is.
sync_release() {
  local tag=$1 target before verify_suffix rej_line rej_tag mark_line mark_sha
  target="$(git rev-parse "refs/tags/$tag^{commit}" 2>/dev/null)"
  before="$(git rev-parse HEAD 2>/dev/null)"
  # an unreadable tag must not look like "already there": the ancestor test below fails on an empty target too
  [ -n "$target" ] || { FAIL="kit: release tag $tag does not resolve to a commit"; return 1; }
  rm -f "$PREVIEW"
  if [ "$target" = "$before" ] || ! git merge-base --is-ancestor "$before" "$target" 2>/dev/null; then
    PULLED="kit@$(git rev-parse --short HEAD)"
    if [ -n "$ACCEPT" ] && [ "$target" = "$before" ] && [ -f "$UNVERIFIED" ]; then
      mark_line=""
      IFS= read -r mark_line <"$UNVERIFIED" 2>/dev/null || true
      mark_sha="${mark_line%% *}"
      if [ "$mark_sha" = "$before" ]; then
        if verify_release "$tag" "$before"; then
          if [ -n "$VERIFY_SUFFIX" ]; then
            PULLED="$PULLED $VERIFY_SUFFIX"
            # a check that could not run says nothing new about a release an earlier check rejected
            case "${mark_line#* }" in
              rejected*) ;;
              *) printf '%s %s\n' "$before" "$VERIFY_SUFFIX" >"$UNVERIFIED" ;;
            esac
          else
            rm -f "$UNVERIFIED"
          fi
        else
          # verify_release words its failure for a release that was held back; this one is applied
          FAIL="kit: release $tag is applied but failed verification: $REJECT_REASON"
          printf '%s rejected (%s)\n' "$before" "$REJECT_REASON" >"$UNVERIFIED"
          return 1
        fi
      fi
    fi
    return 0
  fi
  if [ -z "$ACCEPT" ]; then
    rej_tag=""; rej_line=""   # an unreadable file leaves `read` unrun: rej_line must still be set under `set -u`
    if [ -f "$REJECTED" ]; then
      IFS= read -r rej_line <"$REJECTED" 2>/dev/null || true
      rej_tag="${rej_line%% *}"
    fi
    if [ -n "$rej_tag" ] && [ "$rej_tag" = "$tag" ]; then
      FAIL="kit: release $tag failed verification: ${rej_line#* } — not applied"
      return 1
    fi
    [ -n "$rej_tag" ] && rm -f "$REJECTED"
    write_preview "$tag" "$before" "$target"
    HELD="$tag"
    return 0
  fi
  if ! verify_release "$tag" "$target"; then
    printf '%s %s\n' "$tag" "$REJECT_REASON" >"$REJECTED"
    return 1
  fi
  verify_suffix="$VERIFY_SUFFIX"
  ff_to "refs/tags/$tag" " ($tag)" || return 1
  rm -f "$REJECTED"
  if [ -n "$verify_suffix" ]; then
    PULLED="$PULLED $verify_suffix"
    printf '%s %s\n' "$target" "$verify_suffix" >"$UNVERIFIED"
  fi
  return 0
}

# sync_kit — PR-only: install the pre-push guard, then move main to the right target when the
# checkout is clean — the highest release tag `origin/main` contains by default (held until
# --accept), or `origin/main` itself with `kit.channel main` or before the first release tag. Never
# stages, commits or pushes. Sets FAIL (and pulls nothing) when the checkout is off main, dirty, or
# ahead of origin — that work belongs on a branch + PR; sets OFFLINE when origin could not be reached.
sync_kit() {
  cd "$HERE" || return 1
  if [ "$(git config --get core.hooksPath 2>/dev/null)" != "$HERE/hooks" ]; then
    git config core.hooksPath "$HERE/hooks" >>"$LOG" 2>&1 && log "kit: installed git hooks pre-push + commit-msg (core.hooksPath=$HERE/hooks)"
  fi
  local branch; branch="$(git symbolic-ref -q --short HEAD 2>/dev/null || echo DETACHED)"
  if [ "$branch" != "main" ]; then
    log "kit: ERROR checked out on '$branch' — .claude/ must stay on main"
    FAIL="kit is on '$branch' — .claude/ must stay on main (git switch main); branch work lives in a worktree under .worktrees/"
    return 1
  fi
  if ! git diff --quiet || ! git diff --cached --quiet || [ -n "$(git ls-files --others --exclude-standard)" ]; then
    # name the paths (first five, one line: the status file is one line) so a stray download is told apart
    # from real work
    local dirty; dirty="$(git status --short --untracked-files=normal 2>/dev/null | awk 'NR<=5 {printf "%s%s", (NR>1 ? ", " : ""), $0} END {if (NR>5) printf ", … +%d more", NR-5}')"
    log "kit: ERROR uncommitted changes in .claude/ — pull skipped (main is PR-only): $dirty"
    FAIL="kit has uncommitted changes in .claude/ ($dirty) — main is PR-only: delete a stray file, or move real work to a branch worktree (git worktree add .worktrees/kit_<topic> -b <topic>) and open a PR"
    return 1
  fi
  git remote get-url origin >/dev/null 2>&1 || { log "kit: skip, no origin"; return 0; }
  # pending first: a run killed mid-fetch (terminal closed, forced exit) leaves this, not the previous `ok`
  status "pending $(date -u +%s) fetch started (pid $$) — still here minutes later = the run was killed"
  local rc=0
  ERRF="$(mktemp 2>/dev/null || echo "${TMPDIR:-/tmp}/kit-sync.$$")"
  # no -q: a rejected ref is reported only without it. A clean fetch's per-ref report (the `From …` line
  # and the indented ref lines) is dropped below, so a normal run still logs nothing.
  with_timeout "$FETCH_TIMEOUT" git fetch --tags origin 2>"$ERRF" 9>&- || rc=$?
  if [ "$rc" -ne 0 ]; then
    [ -s "$ERRF" ] && cat "$ERRF" >>"$LOG"
  else
    grep -Ev '^(From | )' "$ERRF" >>"$LOG" || true
  fi
  if [ "$rc" -eq 124 ]; then
    log "kit: ERROR fetch timed out after ${FETCH_TIMEOUT}s"
    FAIL="kit fetch timed out after ${FETCH_TIMEOUT}s (hung network or a credential prompt? see sync.log)"; return 1
  elif [ "$rc" -ne 0 ] && fetch_offline "$ERRF"; then
    log "kit: offline — origin unreachable, nothing pulled"; OFFLINE=1; return 0
  elif [ "$rc" -ne 0 ]; then
    local tail_ remedy; tail_="$(fetch_tail "$ERRF")"; remedy="$(fetch_remedy "$ERRF")"
    log "kit: ERROR fetch failed (exit $rc)${tail_:+: $tail_}${remedy:+ — $remedy}"
    FAIL="kit fetch failed (exit $rc)${tail_:+: $tail_}${remedy:+ — $remedy} (see sync.log)"; return 1
  fi
  local ahead; ahead="$(git rev-list --count origin/main..HEAD 2>/dev/null || echo 0)"
  if [ "$ahead" -gt 0 ]; then
    log "kit: ERROR $ahead local commit(s) on main not on origin — main is PR-only, nothing pushed"
    FAIL="kit has $ahead local commit(s) on main that will never be pushed — main is PR-only: git branch <topic> && git reset --hard origin/main, then open a PR from <topic>"
    return 1
  fi
  local channel; channel="$(git config --get kit.channel 2>/dev/null || true)"
  if [ "$channel" != main ]; then
    local tag; tag="$(release_tag)"
    [ -n "$tag" ] && { sync_release "$tag"; return $?; }
  fi
  # the main channel, or the release channel before the first release tag exists: no tag to hold on
  rm -f "$PREVIEW"
  ff_to origin/main ""
}

# the cheap check first: no repo means no lock, no status
[ -d "$HERE/.git" ] || { log "skip: .claude is not a git repo"; exit 0; }

# lock: flock where it exists (Linux); on hosts without it (macOS without coreutils, or any host
# whose `mkdir` is not actually exclusive — some uutils coreutils builds let two concurrent `mkdir
# <newdir>` calls on the same new path both exit 0) a lock dir instead, whose holder is never
# whoever `mkdir` said yes to but whoever wins claim_owner's exclusive create of its `owner` file
# (`(set -C; : >"<path>")` — POSIX `noclobber`, exclusive on every shell/host this kit targets).
# Either way the holder then records `<pid> <utc-ts> <process-start-time>` (in .sync.lock, or
# .sync.lock.d/owner) — the third field is the owner's own process start time as `ps -o lstart=`
# reports it, so a stale lock can be told apart from a live one even after its pid gets reused (a
# reboot or pid wraparound): a lock dir is stale when its owner pid is gone (`kill -0`), or when the
# pid is alive but `ps -o lstart=` for it now differs from the start time recorded when the lock was
# taken (same pid number, different process). There is deliberately no time ceiling on a live owner —
# a lock is only ever judged by whether its owner process still is the process that took it, never by
# age, so a slow-but-live sync can hold it as long as it needs to. An owner line with no third field
# (written before this check existed) or one `ps` cannot answer right now falls back to `kill -0`
# alone, same as before — a lock is never stolen just because the extra check could not be made. With
# no owner file at all (a sync.sh from before owner files, or one killed between claiming the lock dir
# and writing its stamp) a lock dir is stale only once older than 10 minutes. Breaking a stale lock is
# serialised the same way, by a second claim (on the breaker dir's own `owner` file), re-checked
# inside it, so two runs that both saw the same dead owner can never both remove-and-retake it (the
# second would delete the first's fresh lock). A busy lock is logged as
# `skipped`, said on stderr with the holder, and exits 3 (the SessionEnd hook swallows it; `make
# claude_sync` shows it) but never writes .sync-status: the holder's pending/ok/error is newer.
LOCKDIR="$HERE/.sync.lock.d"; LOCKBRK="$HERE/.sync.lock.break"; HAVE_LOCKDIR=""; HAVE_LOCKBRK=""
OWNER_PID=""; OWNER_TS=""; OWNER_START=""; STALE_WHY=""
cleanup() {
  [ -n "$ERRF" ] && rm -f "$ERRF"
  [ -n "$VERIFY_ERRF" ] && rm -f "$VERIFY_ERRF"
  [ -n "$VERIFY_DIR" ] && rm -rf "$VERIFY_DIR"
  [ -n "$HAVE_LOCKBRK" ] && rm -f "$LOCKBRK/owner" && rmdir "$LOCKBRK" 2>/dev/null
  [ -n "$HAVE_LOCKDIR" ] && rm -f "$LOCKDIR/owner" && rmdir "$LOCKDIR" 2>/dev/null
  return 0
}
trap cleanup EXIT
# pid_start <pid> — the process's start time as `ps -o lstart=` reports it, or empty when `ps` has
# nothing to say (no such pid, or a `ps` without `lstart`, e.g. some minimal containers): callers then
# fall back to `kill -0` alone rather than trust an empty answer either way.
pid_start() { ps -o lstart= -p "$1" 2>/dev/null | sed -e 's/^ *//' -e 's/ *$//'; }
owner_stamp() { printf '%s %s %s\n' "$$" "$(date -u +%FT%TZ)" "$(pid_start "$$")"; }
# owner_of <file> — sets OWNER_PID / OWNER_TS / OWNER_START from a `<pid> <utc-ts> <process-start-time>`
# owner file; OWNER_START is empty for an old two-field line, and for both when the file is absent or partial
owner_of() {
  OWNER_PID=""; OWNER_TS=""; OWNER_START=""
  [ -f "$1" ] || return 0
  local p="" t="" s=""
  read -r p t s <"$1" 2>/dev/null || true
  case "$p" in ''|*[!0-9]*) return 0 ;; esac
  OWNER_PID=$p; OWNER_TS=${t:-?}; OWNER_START=$s
}
# owner_gone — is the owner recorded in $OWNER_PID/$OWNER_START (set by owner_of) no longer the
# process that took the lock? True when the pid is gone outright, or when it is alive but `ps
# -o lstart=` for it now differs from the start time recorded at lock-take time (the pid was reused,
# same number, different process — see the block comment above). Sets $STALE_WHY on true. A live pid
# with no recorded start (an owner line from before this check) or one `ps` can't answer right now is
# judged by `kill -0` alone: never steal a lock just because the extra check could not be made.
owner_gone() {
  if ! kill -0 "$OWNER_PID" 2>/dev/null; then STALE_WHY="owner pid $OWNER_PID is gone"; return 0; fi
  [ -n "$OWNER_START" ] || return 1
  local now; now="$(pid_start "$OWNER_PID")"
  [ -n "$now" ] || return 1
  [ "$now" = "$OWNER_START" ] && return 1
  STALE_WHY="owner pid $OWNER_PID is a different process now (reused pid, start time changed)"
  return 0
}
# lockdir_stale — is $LOCKDIR left behind by a run that is no longer there? (sets STALE_WHY)
# $LOCKDIR itself may already be gone: the fast `mkdir` in take_lockdir can lose to a holder that
# releases the lock in the gap before this runs, and a missing dir is a free lock, not a busy one —
# treat it as stale so take_lockdir's break-and-retake path (already serialised by $LOCKBRK) just
# recreates it, instead of reporting busy on a lock nothing holds any more.
lockdir_stale() {
  [ -d "$LOCKDIR" ] || { STALE_WHY="lock dir vanished before the staleness check"; return 0; }
  owner_of "$LOCKDIR/owner"
  if [ -n "$OWNER_PID" ]; then
    owner_gone && return 0
    return 1
  fi
  [ -n "$(find "$LOCKDIR" -maxdepth 0 -mmin +10 2>/dev/null)" ] || return 1
  STALE_WHY="no owner recorded, older than 10 min"; return 0
}
# claim_owner <path> — the actual holder of a lock dir is whoever creates <path> (its `owner` file)
# with the shell's own exclusive create, in a subshell so this call's own `noclobber` setting never
# leaks into the rest of the script. POSIX `noclobber` refuses to open an existing file for output
# and is exclusive on every shell/host this kit targets — unlike a plain `mkdir "<newdir>"`, whose
# exit status is NOT a safe exclusivity check on every host (see the block comment above take_lock).
# Same lines as skills/_lib/portable.sh's own claim_owner — duplicated here, not sourced, because
# this script has no other dependency on the kit checkout and must keep working run standalone.
claim_owner() {
  (set -C; : >"$1") 2>/dev/null
}
own_lockdir() { HAVE_LOCKDIR=1; owner_stamp >"$LOCKDIR/owner"; }
take_lockdir() {
  if mkdir "$LOCKDIR" 2>/dev/null && claim_owner "$LOCKDIR/owner"; then own_lockdir; return 0; fi
  lockdir_stale || return 1
  mkdir "$LOCKBRK" 2>/dev/null
  claim_owner "$LOCKBRK/owner" || return 1
  HAVE_LOCKBRK=1
  local rc=1
  # re-check under the breaker: another run may have broken it and taken a fresh lock meanwhile
  if lockdir_stale; then
    rm -f "$LOCKDIR/owner"; rmdir "$LOCKDIR" 2>/dev/null
    mkdir "$LOCKDIR" 2>/dev/null
    if claim_owner "$LOCKDIR/owner"; then own_lockdir; log "lock: removed a stale lock dir ($STALE_WHY)"; rc=0; fi
  fi
  rm -f "$LOCKBRK/owner"; rmdir "$LOCKBRK" 2>/dev/null; HAVE_LOCKBRK=""
  return "$rc"
}
skipped() {
  local who="lock busy"
  [ -n "$OWNER_PID" ] && who="lock busy (held by pid $OWNER_PID since $OWNER_TS)"
  log "skipped: $who — $*"; printf 'sync.sh: skipped, %s — %s\n' "$who" "$*" >&2
}
take_lock() {
  if command -v flock >/dev/null 2>&1; then
    exec 9>>"$HERE/.sync.lock"
    if flock -w "$LOCK_WAIT" 9; then owner_stamp >"$HERE/.sync.lock"; return 0; fi
    owner_of "$HERE/.sync.lock"
    skipped "another sync.sh holds .sync.lock (hung SessionEnd sync? \`pgrep -af sync.sh\`, kill it)"
  else
    take_lockdir && return 0
    owner_of "$LOCKDIR/owner"
    local hint="\`rm -r\` it if no sync is running"
    [ -d "$LOCKBRK" ] && hint="$hint; so is $LOCKBRK, left by a run killed while breaking a stale lock"
    skipped "no flock on this host and $LOCKDIR is held ($hint)"
  fi
  return 1
}
take_lock || exit 3

# sync.log keeps its last LOG_KEEP lines, trimmed in place (a temp file outside the checkout, never
# a second file inside it — an untracked file would make the next sync refuse to pull)
if [ -f "$LOG" ] && [ "$(wc -l <"$LOG")" -gt "$LOG_KEEP" ]; then
  if t="$(mktemp 2>/dev/null)"; then tail -n "$LOG_KEEP" "$LOG" >"$t" && cat "$t" >"$LOG"; rm -f "$t"; fi
fi

# an offline streak keeps the epoch of its first offline run, so sync-check can tell a day from a week
since=""
if [ -f "$STATUS" ]; then
  read -r _ prev_state prev_since _ <"$STATUS" || true
  [ "${prev_state:-}" = offline ] && case "${prev_since:-}" in ''|*[!0-9]*) ;; *) since=$prev_since ;; esac
fi

sync_kit

# .sync-unverified is only good for the exact commit it was written against: once `main` no longer
# points at it — a later fast-forward, verified or not, moved it on, or anything else changed it
# outside this script — the mark is stale and must stop warning about a commit that is no longer
# current. `main` is read, not HEAD: this also runs after sync_kit refused a checkout that is
# detached or on another branch, and switching back to `main` returns to the marked release. A
# branch that cannot be read proves nothing, so the mark stays.
if [ -f "$UNVERIFIED" ]; then
  unv_line=""
  IFS= read -r unv_line <"$UNVERIFIED" 2>/dev/null || true
  main_sha="$(git -C "$HERE" rev-parse -q --verify refs/heads/main 2>/dev/null)" || main_sha=""
  [ -z "$main_sha" ] || [ "${unv_line%% *}" = "$main_sha" ] || rm -f "$UNVERIFIED"
fi

if [ -n "$FAIL" ]; then
  status "error $FAIL"
  # a failed manifest verification is the one FAIL that must be loud and non-zero: it is only ever
  # reached from `--accept` (a foreground `make claude_sync`, never the SessionEnd hook), and
  # workspace.mk's `claude_sync` target already treats any exit other than 0 or 3 as a real failure.
  # Every other FAIL cause keeps today's exit 0 (the SessionEnd hook ignores it either way).
  [ -n "$VERIFY_FAIL" ] && printf 'sync.sh: %s\n' "$FAIL" >&2
elif [ -n "$OFFLINE" ]; then
  since="${since:-$(date -u +%s)}"
  # BSD date takes -r <epoch>, GNU date -d @<epoch>
  since_ts="$(date -u -r "$since" +%FT%TZ 2>/dev/null || date -u -d "@$since" +%FT%TZ 2>/dev/null || echo "$since")"
  status "offline $since since $since_ts — origin unreachable, nothing pulled"
elif [ -n "$HELD" ]; then status "held $HELD"
else status "ok ${PULLED:-kit no-origin}"; fi
[ -n "$VERIFY_FAIL" ] && exit 1
exit 0
