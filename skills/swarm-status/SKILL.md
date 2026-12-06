---
name: swarm-status
description: "Posts the swarm digest: what changed in shipped, blocked, decisions open, spend, stalls, next, plus the operator lines, when the ledger changed after swarm.digest_hours and at each wave end. Use when the swarm tick reaches its digest step."
metadata:
  version: "7"
  updated: "2026-12-06"
  reviewed: "2026-11-05"
argument-hint: "<epic key> [--wave-end]"
---

# swarm-status — the digest of a running swarm

`$ARGUMENTS`: the epic key, and `--wave-end` when a wave just finished. `S=$BATON/skills/swarm-status/scripts`.
Run by the orchestrator at `swarm-run`'s digest step, in the main session. `due` only reads the ledger; `render` also leaves a pending record of the facts it printed.

## Steps

1. `python3 $S/digest.py due <key> [--wave-end]` → `due`, `not due: next <iso>`, or `not due: unchanged` (the window passed, the
   ledger gives the facts of the last digest). Not due ends the run: nothing is rendered or posted, and the reply is the one line,
   `not due until <iso>` or `not due: unchanged`.
2. `python3 $S/digest.py render <key> > $CTX/digest.txt` (`CTX` is `swarm-run`'s scratch directory, `mktemp -d`) → the digest: a dated
   headline ending in `<!-- swarm-digest -->`, then only the sections with a new or changed line (Shipped, Blocked with who must
   act, Decisions open, Spend against the caps with one `Signal:` line and its recommended action per reached cap, Stalls, Next; Blocked and Decisions open in full while they hold a line) and the
   closing `**For the operator**` lines (Can now / Do differently / Check with / Not covered). Post it as rendered; reword nothing
   and keep the marker, `swarm-inbox` drops any comment that holds it.
3. Post `$CTX/digest.txt` as one delta on the tracking issue (skill `ticket-update`), then log one line to the epic's context doc
   with `ctx_log`: the headline, without the marker. The context doc keeps dated one-liners, not the text.
4. Where `systems.slack` is true, draft the chat form (skill `slack-draft`): `python3 $S/digest.py render <key> --chat` → the headline,
   the Blocked and Decisions open lines, `Do differently:` and a link to the epic; 8 lines at most (past that the section lines give way
   to a `+<n> more` line with the link; the headline and `Do differently:` stay), every key and PR a link, no marker. Before creating, run `python3 $BATON/context-db/bin/drafts.py open --key <key>`: a draft still open in that thread is not
   doubled, so tell the user in one line what to change in it (`slack-draft` § 1) and create nothing. Record a new draft:
   `python3 $BATON/skills/swarm-inbox/scripts/inbox.py draft-add --key <key> --channel <c> --thread <t> --draft-id <id> --gist "swarm digest"`;
   its `exists <id>` or `id <id> is already open …` output (nothing written) means a draft was open after all: the same one-line tell, no second draft.
   With slack false this step is one line and nothing else: `chat tier not applicable here`.
5. `python3 $S/digest.py posted <key> < $CTX/digest.txt` stores the time, the text and the facts `render` printed for that text (the lines of each section,
   without stall minutes and spend figures), so a row that landed after the render is still to be reported in the ledger directory; the next `due`, `render` and the mission-control swarm panel read
   it. Run it last, only after step 3 succeeded.

Headless (no `AskUserQuestion`): the open decisions of the digest also go into a `Decisions` block (`docs/carousel.md` § No
tool), the top option marked `(Recommended)`.

## Notes

- The digest is deterministic for one ledger, one clock and one last posted digest: re-running `render` posts nothing and changes nothing in the ledger; it only rewrites the pending record (`digest-pending.json`).
- A ticket re-blocked with the very same reason line reads as unchanged: change the reason, or the digest stays silent on it.
- Spend moving alone posts no digest, on purpose; `swarm.py show <key>` and the mission-control swarm panel show it meanwhile.
- Spend with no reading is named under Not covered, never shown as zero.
- A failed post leaves `posted` unrun, so the next tick tries again.
