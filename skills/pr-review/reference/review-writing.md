# review-writing.md — how the posted text reads

## Inline comments
- One finding per comment, anchored to the line where the reader must look. Lead with the concrete risk and the evidence, then the fix: "`created_at` here is naive UTC; converting it with the session's local timezone shifts it +7h before the comparison (checked: the column stores no UTC offset). Compare in UTC, or convert explicitly, before the cast."
- Optional feedback starts with `nit:` or `suggestion:`. Questions end with a question mark and say what answer would close them.
- Suggest code with a ```suggestion block only when the replacement is exact and ≤10 lines.
- Write to the change, not the author. No "you forgot"; "this misses …".
- Never include local paths (`.context/`, `.worktrees/`, `.claude/`, a scratchpad, `/tmp/`, `~/`, a home dir: the full list is `PATH_SHAPES` in `context-db/bin/outbound_lint.py`), session names, or SSM values. Link the tracker key (`[KEY-123](<tracker.url_template>)`) or the PR/commit instead. `submit-review.sh` and `reply-threads.sh` run `context-db/bin/outbound_lint.py` before any `gh` read: a local path, a secret shape, an attribution line (body, comment or config footer) or a bare tracker key is refused (exit 2), each hit named by rule, item (`comments[i]`, `replies[i]`) and line. The path list is the one every caller shares, so it now also refuses `~/`, `.worktrees/` and an absolute home dir under any prefix (`/home/` in any case, `/Users/`, a WSL `/mnt/c/users/` mount, `C:/Users/`, a `file://` or `ssh://` URL), a suggestion block included: write `$HOME/…` or a repo-relative path instead. A repo path that only names a `users` or `home` segment (`app/users/views.py`, `docs/home/x`) passes, and so does a home path wholly inside an http(s) URL (`https://host/home/x`). One exemption: a path the PR itself changes under `.claude/`, `.context/` or `.worktrees/`, written bare and repo-relative exactly as the PR's file list has it (`:12` or `#L12` after it is fine), passes on these two scripts when the bundle's `files.json` and `manifest.json` (this PR, this head) sit beside the request; the preview names it in a note. `./x`, an absolute path, a blob URL and an old name from a rename stay refused, and so does every other shape.

## Body
The body repeats nothing the inline comments and GitHub already show. The rule, in order:
1. **Empty** when every finding is anchored and the event is COMMENT. `submit-review.sh` adds the invisible snapshot marker and allows an empty body when inline comments exist. With no finding at all the body is the one-line scope line ("Checked: <what>, <axis>."), because `submit-review.sh` refuses an empty COMMENT with no inline comment. The same line is the one-line COMMENT that a permanent gate refusal posts (`scripts/submit-review.sh` header).
2. **One line** only when it carries a decision the inline comments do not ("Blocking: X."). On APPROVE, the scope line ("Checked: <what>, <axis>."), plus the NIT under rule 10; never a blanket "LGTM".
3. **Findings in the body** only when they have no anchor.
4. **"Not checked"** only for a risk the author must own. Never pending or red CI.
5. **Fast follows** only with a ticket link or a `suggestion:` inline; else keep them in `ff.json`.
6. **Never post "Checked and fine"** (or a verdict paragraph, an overview, numbered findings of anchored items). The trail of what was verified stays in the ledger and the KB. Every `submit-review.sh` path (preview and submit, any flag) refuses a body that says it.
7. **Inline comments**: soft cap of about 350 characters.
8. **No repeats of a bot.** Do not post a point that the configured review bot (`github.review_bot`) or another bot already raised on the same head.
9. **NIT floor.** Post a NIT only when it is cheap to fix and misleading as it stands (a wrong message, a stale doc line). Drop style and intended-behavior NITs.
10. **NIT under thread resolution** (interactive APPROVE only). When the base ruleset has `required_review_thread_resolution: true` (read in `walk.md` § 6 with `gh api --paginate "repos/<o>/<r>/rules/branches/<base>?per_page=100"`, the call the approve_on_clean gate makes), put the NIT in the body, not inline: an inline comment opens a thread, and that thread blocks the merge the APPROVE gives. The unattended path never does this: its clean gate refuses any finding and any inline comment.

`submit-review.sh preview` prints every inline comment in full, warns on one over 350 characters (it names the comment, `path:line` and its length; `--auto-comment` does not refuse it), refuses an anchor outside its file's patch, a `start_line` after `line` on the same side or a range across two hunks (exit 2), shows a text with a control character JSON-escaped under a `!!` note that names the count (the posted text is unchanged), warns on a body over about 300 characters beside inline comments and on "Not checked" next to a CI phrase (ci, tests, pipeline, lint, e2e, workflow, required checks, "the build is red/pending/failing"; same or next line); under `--auto-comment` the body and "Not checked" warnings are refusals (exit 2). Under `--auto` (the trivial-PR approve) it refuses an inline comment, a body over 3 lines or 300 characters, and attribution wording (auto-approved, AI-generated, by a bot).

The snapshot marker (an HTML comment, invisible when rendered) is appended by `submit-review.sh`; do not add it yourself. **No footer, no AI-attribution line of any kind** — owner decision (2026-09-19): it only wastes the reader’s attention and the author’s bot tokens. The review reads as the user’s own.

## Replies in threads (follow-up mode)
- First person, short, answer first. Never open with a SHA or "Addressed in".
- Acknowledge a fix in one line ("Confirmed on `abc1234`, thanks."). When we were wrong, say so: "You're right — I misread the grain; withdrawing this."
- On a contested design call, state the recommendation and offer to settle it synchronously; do not restate the whole argument.
- Resolve only threads we opened whose point is settled (`resolve:true` is refused for other people's threads by the script). Never resolve a thread waiting on a named third party.

## Chat / tracker mentions of the review
- A review-request message stays 1–3 lines: link + one clause + who must act.
- A review is never announced in stakeholder channels.
