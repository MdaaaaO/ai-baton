#!/usr/bin/env python3
"""row-state.py --queue FILE --ledger FILE

Derives one `state` (+ `section`, `state_label`) per pr-scan candidate row from the row's own
`kind` and `mine` (our review on the row's head, both set by pr-scan.sh) and the pr-review
ledger's entries for that PR. No `gh` calls — everything needed is already in queue.json and
the ledger.

Precedence (first match wins), per row:
  1. kind == follow_up (author replied after our review)  -> needs_you (author replied)
  2. kind == done, our APPROVE stands on this head        -> watching (you approved)
  3. kind == done, our REQUEST_CHANGES stands on it       -> watching (you requested changes)
  4. kind == done otherwise (a review the kit posted)     -> handled this tick
  5. a `held` ledger entry on this exact head             -> needs_you (STOP), or (body refused) when every such
      entry carries `reason: body_refused` (the unattended COMMENT body was refused twice), or (datalake reauth) when
      every one carries `reason: datalake_reauth` (the runner's early probe failed; nobody could reauth). Any other
      mix, two known reasons together included, or any entry with another or no reason, stays (STOP): the label
      is a safe default, one STOP finding among the holds must not hide behind a milder label. State and section
      are `needs_you` for all three; pr-scan.sh reads `held` by status alone, so every hold blocks the unattended paths
  5b. a `clean_pending` ledger entry on this head, nothing posted on it -> new (approve pending checks): the
      approve_on_clean gate refused only because required checks were still running; the next tick runs
      the gate again on the same head (sheet.json is bound to it), no new runner
  5c. an `uncertain` ledger entry on this head (submit-review.sh exit 7), no review of ours listed on it
      -> needs_you (post uncertain): the review may have landed while the list lags, so no auto path
      posts again; the interactive walk checks GitHub (the submit-review.sh header). With our review listed
      (`done`/`follow_up` above) the rules above already won.
  5d. `post_failed` ledger entries on this head that block it, nothing posted on it -> needs_you (post failed). The one
      rule (pr-scan.sh's A and C gates, pending_auto and NEED_DEF read the same, via its `post_failed` flag): ONE row
      without `"transient": true` (submit-review.sh exit 6: GitHub rejected the request, a person fixes it), or THREE
      rows with `"transient": true` (exit 10 after a 401, 429 or rate-limit 403: GitHub may lift it by itself). Fewer
      transient rows block nothing: the unattended path tries the head again on a later tick. A person clears a blocked
      head by posting from the interactive walk (submit-review.sh never reads this row, so the post goes through, and its
      posted row, or our review listed on the head, wins over this one); a new head starts clean.
  5e. the row carries `runner_dead` (pr-scan.sh: `auto_comment.dead_runner_ticks` hand-overs on this head with no ledger
      status since, the first older than `auto_comment.dead_runner_minutes`) -> needs_you (runner died): it takes no max_per_tick slot, a person looks at it
  6. an older-head review, or kind == re_review           -> follow-up (auto|manual policy)
  7. otherwise                                            -> new (auto|manual policy)

`follow_up` and `done` both mean our review already sits on the row's head, so they are read
before the ledger: a reply in a thread we opened needs an answer whatever verdict we left, and
a hold recorded before that review is resolved by it. A `done` row's verdict is the row's own
`mine.state` (the reviews API); when that is missing (the reviews fetch degraded) the ledger's
`event` for this head stands in. pr-scan.sh keeps a `done` row while such a verdict stands on
an open PR, and once for a kit-posted COMMENT (the next scan drops it as done).

The auto/manual policy bit for states 6 and 7 is read straight off the row's own
`auto_comment.eligible` field (already computed by pr-scan.sh's gh-call-free gate) —
this script does not re-read config.json or recompute eligibility itself. An
auto-policy follow-up (a direct re-request `auto_comment` already covers via
`include_re_review`) needs no action from the user, same as an auto-eligible new
request, so it renders in the New section; only a manual-policy follow-up — the one
that actually needs a human decision — lands in the Follow-up section, matching that
section's "— manual" name.

Reads queue.json (a JSON array) and ledger.jsonl (JSON-lines, may be missing or
empty). A ledger line that is no usable row (not JSON, an array or scalar, an object without repo/pr/head) is
reported on stderr with its number and reason, and the run then exits 3 deriving nothing: a head whose hold sat on
that line must never read as new. Glued objects on one line are read whole); writes the same array back to stdout with `state`, `section` and
`state_label` added to every row.
"""
import argparse
import json
import sys

SECTION_NEEDS_YOU = "Needs you"
SECTION_NEW = "New — not started"
SECTION_HANDLED = "Handled this tick"
SECTION_FOLLOWUP = "Follow-up — manual"
SECTION_WATCHING = "Watching"


def _objects(line):
    """The JSON objects a line holds, back to back; [] when any part is not an object."""
    dec, i, out = json.JSONDecoder(), 0, []
    try:
        while i < len(line):
            obj, i = dec.raw_decode(line, i)
            if not isinstance(obj, dict):
                return []
            out.append(obj)
            while i < len(line) and line[i] in " \t":
                i += 1
    except ValueError:
        return []
    return out


ROW_KEYS = ("repo", "pr", "head")


def load_ledger(path):
    """(rows, bad): every usable ledger row, and the number of lines that held none.

    A line is unusable when it is blank-free but not JSON, not an object (an array is never flattened into
    rows), or an object missing a key a row needs. Each is reported on stderr with its number and reason.
    A line of glued objects (`{..}{..}`, which `jq -sc .` reads as two) is read whole, with one note."""
    rows, bad = [], 0
    try:
        with open(path, errors="replace") as f:
            for n, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                objs = _objects(line)
                reason = None
                if not objs:
                    reason = "not a single JSON object (an array, a scalar or unparseable text)"
                else:
                    for o in objs:
                        missing = [k for k in ROW_KEYS if k not in o]
                        if missing:
                            reason = "object without " + ", ".join(missing)
                            break
                if reason:
                    bad += 1
                    print(f"row-state: skipped ledger line {n} of {path}: {reason}: {shown(line)}", file=sys.stderr)
                    continue
                if len(objs) > 1:
                    print(f"row-state: ledger line {n} of {path} holds {len(objs)} objects, all read: {shown(line)}", file=sys.stderr)
                rows.extend(objs)
    except FileNotFoundError:
        pass
    return rows, bad


POSTED = ("reviewed", "auto_commented", "auto_approved_clean")
VERDICTS = {"APPROVED": "approve", "APPROVE": "approve",
            "CHANGES_REQUESTED": "request_changes", "REQUEST_CHANGES": "request_changes"}


TRANSIENT_LIMIT = 3


def post_failed_blocks(cur):
    """Rule 5d: one permanent `post_failed` row, or TRANSIENT_LIMIT transient ones, on this head."""
    failed = [e for e in cur if e.get("status") == "post_failed"]
    transient = sum(1 for e in failed if e.get("transient") is True)
    return len(failed) > transient or transient >= TRANSIENT_LIMIT


def shown(line):
    """An unusable ledger line as the brief may show it: control bytes and backticks dropped, at most 80 characters,
    in a code span (markdown and links inside it are not rendered)."""
    text = "".join(ch for ch in line if ch.isprintable() and ch != "`")[:80]
    return f"`{text}`"


def derive_state(row, ledger_rows):
    repo, pr, head = row.get("repo"), row.get("pr"), row.get("head")
    kind = row.get("kind", "new")
    mine = [e for e in ledger_rows if e.get("repo") == repo and e.get("pr") == pr]
    cur = [e for e in mine if e.get("head") == head]
    posted_cur = [e for e in cur if e.get("status") in POSTED]

    if kind == "follow_up":
        return "needs_you", SECTION_NEEDS_YOU, "needs you (author replied)"
    if kind == "done":
        own = row.get("mine") or {}
        verdict = VERDICTS.get(own.get("state")) or next(
            (VERDICTS[e.get("event")] for e in reversed(posted_cur) if e.get("event") in VERDICTS), None
        )
        if verdict == "approve":
            return "watching", SECTION_WATCHING, "watching (you approved)"
        if verdict == "request_changes":
            return "watching", SECTION_WATCHING, "watching (you requested changes)"
        review_id = next(
            (e.get("review_id") for e in reversed(posted_cur) if e.get("review_id") is not None),
            own.get("review_id"),
        )
        label = f"handled (review #{review_id})" if review_id is not None else "handled"
        return "handled", SECTION_HANDLED, label
    held = [e for e in cur if e.get("status") == "held"]
    if held:
        # a hold whose only cause is a refused review body (`reason: body_refused`, runner.md § 2) is no STOP finding
        if all(e.get("reason") == "body_refused" for e in held):
            return "needs_you", SECTION_NEEDS_YOU, "needs you (body refused)"
        # likewise a hold whose only cause is a failed datalake probe (`reason: datalake_reauth`, runner.md): the person
        # reauths the datalake MCP, then reviews; a mix of the two known reasons stays (STOP), as does any other reason
        if all(e.get("reason") == "datalake_reauth" for e in held):
            return "needs_you", SECTION_NEEDS_YOU, "needs you (datalake reauth)"
        return "needs_you", SECTION_NEEDS_YOU, "needs you (STOP)"
    if any(e.get("status") == "uncertain" for e in cur) and not posted_cur:
        return "uncertain", SECTION_NEEDS_YOU, "needs you (post uncertain)"
    if post_failed_blocks(cur) and not posted_cur:
        return "post_failed", SECTION_NEEDS_YOU, "needs you (post failed)"
    if row.get("runner_dead") and not posted_cur:
        return "runner_dead", SECTION_NEEDS_YOU, "needs you (runner died)"
    if any(e.get("status") == "clean_pending" for e in cur) and not posted_cur:
        return "clean_pending", SECTION_NEW, "approve pending checks (retry gate)"

    older_posted = any(e.get("status") in POSTED and e.get("head") != head for e in mine)
    policy = "auto" if (row.get("auto_comment") or {}).get("eligible") else "manual"
    if older_posted or kind == "re_review":
        section = SECTION_NEW if policy == "auto" else SECTION_FOLLOWUP
        return "follow_up", section, f"follow-up ({policy})"
    return "new", SECTION_NEW, f"new ({policy})"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", required=True)
    ap.add_argument("--ledger", required=True)
    args = ap.parse_args()

    with open(args.queue) as f:
        rows = json.load(f)
    ledger_rows, bad = load_ledger(args.ledger)
    if bad:
        # fail closed: with a line unread, a held or posted head could come out as new, and the unattended path
        # would act on it. pr-scan.sh reports a non-zero exit as `FAIL row-state` and takes no auto action.
        print(f"row-state: {bad} ledger line(s) unusable, no state derived (fix or remove them in {args.ledger})", file=sys.stderr)
        return 3

    out = []
    for row in rows:
        state, section, label = derive_state(row, ledger_rows)
        out.append({**row, "state": state, "section": section, "state_label": label})
    json.dump(out, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
