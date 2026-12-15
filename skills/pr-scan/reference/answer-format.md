# pr-scan — the brief (template and column rules)

`brief.py` renders this; `pr-scan.sh --brief` runs it on the sweep's own run dir, so no model formats the queue.
Loaded from `SKILL.md` § Answer. The rules below are the code's rules: a change to one is a change to both, and
`context-db/tests/test_pr_scan_brief.py` holds the worked example at the end of this file to the code byte for byte.

## NO-OP

The tick is NO-OP when the summary says `new=0`, `hidden_new=0`, `dead_new=0` and `pending_auto=0` (this section is the one home of the
rule; `hidden_new` counts only unseen rows past `max_rows` that no earlier brief announced, § Template 4; `dead_new` counts shown rows that just turned to `runner died` and have no `runner_dead` ledger row yet: news for exactly one sweep, because `--mark` writes that row). The whole output is the single word `NO-OP`, no table and no trailer,
and `printed.json` is `[]`, so `--mark` marks nothing. A sweep error does not change the word; `pr-scan.sh` exits 1
on it, and the Monitor path turns that exit into its own `PR SCAN ERRORS` line (`SKILL.md` § `--monitor`: for a session that is awake anyway).

## Template

Real markdown, no code fence, so the terminal draws the tables. Nothing before the header line.

1. Header: `**PR QUEUE** · YYYY-MM-DD HH:MM UTC · <candidates> candidates · <new> new · dropped: <buckets> · errors <n>`.
   Time from the clock (UTC), counts from the summary line. `dropped:` lists only the non-zero buckets, in the order
   `bots` · `draft` · `stale` · `done` · `skipped` · `approved` · `over cap` · `failed`; with none, the segment is left out.
2. The five sections, always in this order, each a bold title line, then its table, or the word `none` when empty:
   **Needs you** · **New — not started** · **Handled this tick** · **Follow-up — manual** · **Watching**. When every
   row of a section is in one repo, the title line ends ` · <repo>` and the PR cell drops the repo (see § Width). A row goes in
   the section its `.section` (`row-state.py`) names, never a grouping computed here; a row with no `.section` (the
   row-state step failed, so `errors` is not 0) goes in **New — not started** with State `?`. A blank line follows each.
3. The rows are the shown rows `.[:max_rows]` of `queue.json`; the sections group them, they never re-rank which rows
   made the cut. These are the printed rows, written to `printed.json`.
4. With `hidden_new` above 0 in the summary (unseen rows `max_rows` cut), the line `+<n> more unseen, not shown: <links>`
   follows the sections, naming those rows; with `hidden_needs` above 0 (rows already surfaced that need the user and
   `max_rows` cut), so does `+<n> more rows that need you beyond max_rows`. `pr-scan.sh` fills the `max_rows` slots in this
   order, each group in rank order: unseen rows that need the user (a follow-up, a hold, an uncertain post or a blocked
   failed post, a prio 1 to 3 row), surfaced rows that need the user, other unseen rows, other surfaced rows; only a first group longer than
   `max_rows` cuts a row that needs the user, and the two counters then name every hidden row of that kind. A hidden row
   is never printed in a table, so never marked `surfaced`. A hidden unseen row wakes the tick once: `brief.py` writes the
   rows the line names to `announced.json`, and `--mark` / `--mark-only` record each as an `announced` ledger row. An
   announced row is still unseen (it takes a slot when one frees, then shows as new and is marked `surfaced`), but
   `hidden_new` no longer counts it, so a later tick whose hidden unseen rows are all announced is NO-OP, and a new
   hidden unseen row wakes once more. `hidden_needs` alone is not a reason to print: the rows were surfaced already.
5. Trailing lines: `**Auto** (<auto_mode>) · …`, `**AUTO-COMMENT** (<auto_comment_mode>) · …`, then
   `**Errors** · …` only when `errors.txt` has lines, then `**Next** · …`, then the `MARK` trailer. `--brief --mark`
   has marked the run already and prints no trailer.

## Column rules

Same meaning in every section.

- `#` — row number, counting across sections (not restarting per section).
- `PR` — always a link: `[repo#n](url)`, repo without the `<org>/` prefix, or `[#n](url)` in a section whose title
  names the repo.
- `Prio` — the number: `1` direct, `2` follow-up, `3` team, `4` sweep, `5` other, `6` reviewed; then ` ‼` when the row
  is over `deep_lines`, and ` ✓` when it passed the trivial gate (`.auto.eligible`). No `*` marker: first-time rows
  are counted in `new`.
- `Why now` — one clause of fact the other columns do not carry: prio 1 → `direct, upd MM-DD`; prio 2 →
  `replied in N` (a follow-up: threads the author replied in; `?` when they could not be read) or `new head`
  (a re-review); prio 3 → `via @<team>` (the first requested team that is one of `github.owner_teams`; any
  requested team when that key is unset; else `team request`); prio 4/5 → `upd MM-DD`; prio 6 →
  `your review`. `MM-DD` is the PR's `updatedAt`, the only date the queue holds. A row another live session claims
  (`.claimed_by`, read from `prs.tsv` by `session_claims.py`) adds `; lane: <session>` (the first claimant; the name is cut
  to 14 characters, then to 8 while the row is over 95 columns, never shorter; then the `lane: ` word goes), and the row is never `C` (`.auto_comment.reason` `claimed by <session>` where it held or awaited a slot).
- `Size` — `lines/files` (no spaces).
- `Humans · Thr · Bot` — last state per human reviewer (`APP`/`CHA`/`COM`, comma-joined, `–` if none, `?` when the
  reviews could not be read) · unresolved thread count (`?` when the threads could not be read) · review-bot
  Assessment on this head (`🟢`/`🟡`/`🔴`, `–` if none).
- `Author · Title` — first name from the profile's `github.display_names` map, otherwise the login verbatim · title cut
  to at most 45 characters plus `…`, and shorter where § Width asks.
- `State` — the short form of `.state_label` (§ State short forms).
- A cell never wraps: whitespace runs fold to one space and a `|` is escaped as `\|`.
- `**Auto**` — each shown `.auto.eligible` row as `[repo#n](url) <class> (<packages>) · threads <n> · bot <verdict>`,
  comma-joined, or `none`: the gate's facts the queue holds (no CI state: `queue.json` carries none).
- `**AUTO-COMMENT**` — each shown `.auto_comment.eligible` row as a `[repo#n](url)` link, comma-joined; read off
  `queue.json`, never recomputed here. With none shown but `pending_auto` above 0 (rows `max_rows` cut or
  `max_per_tick` deferred), `none shown · <k> pending`; else `none`.
- `**Errors**` — the first three lines of `errors.txt`, `; `-joined, `(+N more in errors.txt)` past three.
- `**Next**` — `` `/pr-review <org>/<repo> <pr>` for the row you pick · errors <n> ``.
- `MARK` — `MARK — run: bash $BATON/skills/pr-scan/pr-scan.sh --mark-only --run '<out dir>'` with the run dir.

## State short forms

A label's lead word is dropped when it is the lead word of the section it sits in (the title says it), except
`follow-up`, which stays so no short form repeats; otherwise the
label stays whole with its parentheses read as words. One table, and no two states share a short form
(`test_pr_scan_brief.py` holds it):

| `.state_label` | Section | State cell |
|----------------|---------|------------|
| `needs you (author replied)` | Needs you | `author replied` |
| `needs you (body refused)` | Needs you | `body refused` |
| `needs you (datalake reauth)` | Needs you | `datalake reauth` |
| `needs you (STOP)` | Needs you | `STOP` |
| `needs you (post uncertain)` | Needs you | `post uncertain` |
| `needs you (post failed)` | Needs you | `post failed` |
| `needs you (runner died)` | Needs you | `runner died` |
| `new (auto)` | New — not started | `auto` |
| `new (manual)` | New — not started | `manual` |
| `follow-up (auto)` | New — not started | `follow-up auto` |
| `follow-up (manual)` | Follow-up — manual | `follow-up manual` |
| `approve pending checks (retry gate)` | New — not started | `pending checks` |
| `handled (review #<id>)` | Handled this tick | `review #<id>` |
| `handled` | Handled this tick | `handled` |
| `watching (you approved)` | Watching | `you approved` |
| `watching (you requested changes)` | Watching | `you requested changes` |

`needs you (datalake reauth)` is a head held because the review runner's early datalake probe failed and nobody could
reauth unattended (`held` row, `reason: datalake_reauth`): reauth the datalake MCP (`/mcp`), then review the PR. The hold
ends when the head moves or a person reviews it. Holds with another reason, or a mix of reasons, read `needs you (STOP)`.

## Width

A rendered table row is at most 95 terminal columns wide, a `[text](url)` link counted as `[text]` (the target is not
drawn) and an emoji or CJK character as 2; a wider table shows as stacked cards. `brief.py` holds it by the cells above (the prio number without its word,
short Why now clauses, the parenthesised State, the repo moved to the section title when the section has one) and
last by the title: it is cut to the longest of 45 characters that fits, never under 8 while the name can give way.
A name over 12 characters is cut to 12 only when the title at 8 still leaves the row over 95, and the title then shrinks
on to 1, then the name to 8. Cells other than the title and the name are never cut, so a row with very long other cells can pass 95. The worked example's rows all fit, and
`context-db/tests/test_pr_scan_brief.py` asserts it.

## Worked example

Five queue rows, `max_rows` 4 (the fifth is cut), `display_names` mapping `alice` to `Alice`, `owner_teams`
`["acme/platform"]` (row 3 was requested from `@frontend` and `@platform`), the clock at
2026-12-02 06:00 UTC. The fixture is `context-db/tests/test_pr_scan_brief.py`; the output, fenced here only so this
file shows it as text:

```markdown
**PR QUEUE** · 2026-12-02 06:00 UTC · 5 candidates · 2 new · dropped: 33 bots · 1 draft · 9 done · 2 approved · errors 0

**Needs you** · widgets
| # | PR | Prio | Why now | Size | Humans · Thr · Bot | Author · Title | State |
|--:|----|------|---------|-----:|:--:|----|----|
| 1 | [#12](https://github.com/acme/widgets/pull/12) | 2 | replied in 1 | 592/2 | APP · 1 · 🟢 | Alice · Migrate the… | author replied |

**New — not started**
| # | PR | Prio | Why now | Size | Humans · Thr · Bot | Author · Title | State |
|--:|----|------|---------|-----:|:--:|----|----|
| 2 | [gadgets#7](https://github.com/acme/gadgets/pull/7) | 1 ✓ | direct, upd 12-01 | 12/1 | – · 0 · – | carol · Pin the tool… | auto |
| 3 | [widgets#30](https://github.com/acme/widgets/pull/30) | 3 | via @platform | 159/3 | – · ? · 🟡 | dave · Add retries | manual |

**Handled this tick**
none

**Follow-up — manual**
none

**Watching** · widgets
| # | PR | Prio | Why now | Size | Humans · Thr · Bot | Author · Title | State |
|--:|----|------|---------|-----:|:--:|----|----|
| 4 | [#44](https://github.com/acme/widgets/pull/44) | 6 ‼ | your review | 901/14 | – · 2 · 🔴 | erin · Refactor the e… | you approved |

**Auto** (shadow) · [gadgets#7](https://github.com/acme/gadgets/pull/7) patch-bump (left-pad 1.0.0→1.0.1) · threads 0 · bot –
**AUTO-COMMENT** (shadow) · [gadgets#7](https://github.com/acme/gadgets/pull/7)
**Next** · `/pr-review <org>/<repo> <pr>` for the row you pick · errors 0
MARK — run: bash $BATON/skills/pr-scan/pr-scan.sh --mark-only --run '<out dir>'
```
