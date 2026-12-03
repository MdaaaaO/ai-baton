---
name: slack-draft
description: "Every Slack draft a session makes for the user: create it (never paste text), record it and read the channel/thread before any follow-up or status claim. Invoke on every `slack_send_message_draft`, before calling a draft \"pending\", and when resuming one."
compatibility: "Designed for Claude Code; needs slack (systems.*)"
metadata:
  version: "14"
  updated: "2026-12-02"
  reviewed: "2026-11-04"
  requires: "slack"
---

# slack-draft — a draft is a hand-off, not a send

Drafts sometimes go out: confirm whether each one went out and in what form. A session that assumes a draft is still pending — or gone — without reading the target
channel gets the state wrong in both directions: it re-drafts a message that is already live (a
duplicate in the composer the user must discard) or reports "unsent" for something the team already
answered.

> On a machine where `slack` is false, print `slack-draft: not applicable here — slack is false` and stop.

## 1. Create

Whether a draft is wanted now, its wording changed first, or the message skipped is the user's call —
ask it as a carousel question, recommended option marked, per `docs/carousel.md`; never a paste of
the draft text as a prose question. The session only ever creates the draft; sending stays the user's.

- `slack_send_message_draft` into the target channel / DM / thread (`thread_ts` for replies).
  Never paste draft text in the terminal (WORKSPACE.md § Rules). Formatting: `reference/formatting.md`
  beside this file (`**bold**`, `<url|label>`, ≤55-char code-block lines).
- **One attached draft per conversation** — a channel's top level, or one thread. Before creating, run
  `python3 $BATON/context-db/bin/drafts.py open` and, for a person's ask, `python3 $BATON/context-db/bin/drafts.py asked --to <who> --about <ref>`:
  an open draft for the conversation, or an ask already open or sent for that item, means no second create. If the
  tool returns `attached_draft_exists`, a draft is pending there: do not create a second. The tool has no update
  call, so a session never claims to have updated a draft; it tells the user in one line what to change in the
  pending draft (the user edits it in the composer, or discards it). Drafts in
  different threads of one channel coexist (observed: three thread drafts in one channel at once), so a
  thread draft does not use the channel's slot, and a draft elsewhere in the channel says nothing about
  this one. Whether a second create in the *same* conversation is refused or adds a draft is
  unconfirmed: the only create into a conversation that already holds one is the § 3 recreate, and a
  second `draft_id` for one conversation is a duplicate (§ 4) until the user says otherwise.
- Tell the user in one line where it is. **Thread drafts hide in the thread's reply box and under
  "Drafts & Sent", not in the channel composer** — say so when the draft is a thread reply.

## 2. Record — immediately

Record it through the ledger, then in the context doc's Session log (and the session file's pending list):
`python3 $BATON/context-db/bin/drafts.py add --channel <id> [--thread <thread_ts>] --draft-id <id> --gist "<one line>"
[--to <who> --about <ref>] [--key <epic key>] [--session <name>]` — the channel id, the `thread_ts` if any, the `draft_id`
and a one-line gist of what it says. A second `add` for the same channel and thread prints `exists <first id>`, and an `add` of a `draft_id` that is already
open prints `id <id> is already open in channel …`: both exit 0 and write nothing, and go in the Session log only. The gist is what §3 diffs against once it goes out. When §3 finds the outcome, `python3 $BATON/context-db/bin/drafts.py close <draft_id>
--outcome sent|sent-edited|gone`. When the create returned `attached_draft_exists`,
or a new `draft_id` for a conversation that already had one, record that result too, in the Session log only (`add` refuses a
second open draft for the conversation and keeps the first): those lines are the evidence that settles the slot rule.
A ledger that has a bad line skips it with a warning; delete that line from `state/drafts.ndjson` to silence it.

## 3. Before you touch it again — read first

Run this **before** any of: re-creating the draft, reporting its status, drafting a
follow-up to the same people, or acting on "no reply yet".

1. `slack_read_thread` (thread draft) or `slack_read_channel` (top-level) on the target.
   - Thread draft: `slack_read_thread`, omitting `oldest=` — the parameter is unreliable there — and
     filter by timestamp locally to find messages after the draft's creation time.
   - Top-level draft: `slack_read_channel` **with a time bound** (`oldest=` at or before the draft's
     creation time); an unbounded read on a busy channel returns only the latest page, so a message
     sent earlier would be missed and misreported as "not sent". Page back through the results until
     you reach the draft's creation time, not just the first page.
   Look for a message **from the user** whose substance matches the gist.
2. Outcomes:
   - **Sent** → record *sent* + timestamp + **what they changed** (dropped/added points, wording
     shifts). Their edits are signal: they tell you which of your positions they did not want stated,
     so downstream messages and context docs must follow the sent version, not your draft.
     Then read the replies (threads included) before any follow-up.
   - **Still pending** (no matching message; a recreate attempt **in the same conversation** — same
     channel, same `thread_ts` or none — returns `attached_draft_exists`) →
     leave it; do not nudge. If it needs a change, tell the user in one line what to change in it; never say it
     was updated.
   - **Gone or doubled** (no matching message and a recreate in the same conversation succeeds) → the
     first draft is gone, or the new one now sits beside it; which is unconfirmed, so say both and
     record the new `draft_id` with the create result in the Session log only (§ 2); the ledger keeps the first. This recreate is the one place a duplicate
     can arise: if the user later reports two drafts, the recorded line says which. A create that
     succeeds in another thread, or at the channel's top level, proves nothing about this draft.
3. Never infer "sent" or "vanished" from the draft tool alone — the tool cannot list, update or delete
   drafts, and a successful re-create proves only that the connector accepted a new one. A thread read shows sent
   messages only: no matching message leaves the draft *pending* (its gist says unverified), never *gone*; *gone* is the user's word.

## 4. Duplicates

If you did create a duplicate (step 3 skipped), say so at once: the tool has no delete, so the user
must discard it themselves in the thread reply box / "Drafts & Sent". Don't leave it for them to find.

## 5. On resume / after compaction

A summary's "draft pending" is a claim to re-verify per §3, not a fact. Do it before the first
status line you give the user about that message.

Related: `pr-open` § 6 (review-request drafts). One draft per conversation (§1) — it may still vanish (sent or
discarded) without telling you, so verify the surface, not the tool result; a timed-out tracker write needs
the same discipline (it usually still landed).
