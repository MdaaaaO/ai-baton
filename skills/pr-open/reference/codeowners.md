# codeowners.py — exit codes and reading the output

`python3 $BATON/skills/pr-open/codeowners.py` reads the repo's CODEOWNERS from the branch GitHub evaluates
(the PR's base branch with `--pr`, the default branch with `--paths`). Used by `pr-open` step 2 (`resolve`) and
by `pr-watch` on a real `HEAD MOVED` (`check`). A failed read is never an answer: exit 2 is not "no owners"
and not "OK".

## `resolve <o>/<r> --pr <n>` (pr-open step 2)

| Exit | Meaning | Do |
|---|---|---|
| 0 | stdout is the owners of the changed paths, one `team:<slug>` / `user:<login>` per line | request exactly those, plus the repo's review bot when `kit_profile.py review-bot <o>/<r>` prints a login (empty = off in this repo: request none): `gh api -X POST repos/<o>/<r>/pulls/<n>/requested_reviewers` with `-f 'reviewers[]=…'` / `-f 'team_reviewers[]=…'` |
| 3 | the repo is readable but no CODEOWNERS line owns a changed path, or there is no CODEOWNERS file | nothing to request from owners — say so (the bot is still requested when `kit_profile.py review-bot <o>/<r>` prints a login) |
| 2 | the read failed; stderr `FAIL …` says why (repo or PR not readable, a `gh` call failed) | never "nothing to request": retry once, then request by hand from the CODEOWNERS file you can see, or say the reviewer step is blocked |

`github.owner_teams` only names the approval you cannot give yourself; it is never the list to request. The PR
author is left out of the output (GitHub refuses a review request on it); an e-mail owner is skipped with a
stderr note.

## `check <o>/<r> --pr <n> [--ignore <login>]` (pr-watch, head moves; `<login>` is `kit_profile.py review-bot <o>/<r>`, passed only when it prints one)

| Exit | Output | Do |
|---|---|---|
| 0 | `OWNERS OK …` | nothing |
| 3 | `OWNERS CHANGED +<owner> …` | report that one line and request the `+` owners as in step 2 above |
| 2 | stderr `FAIL …` | the read failed, never "OK": retry once, then check the CODEOWNERS file by hand or say the step is blocked |

- The check only asks for MISSING owners; it never asks to remove anyone. A reviewer the author requested by
  hand is one stderr `note:` only.
- A team counts as reviewed once one of its members reviewed (GitHub drops the team from the requests then).
  When the membership is not readable (403/404), a team that was ever requested counts once any review exists
  from a login other than the author and `--ignore`, with a stderr `note:`.

## `slack-cc <o>/<r> <n>` (pr-open step 6, the review ask's cc)

Prints a line of `<@ID>` mentions, one per person `resolve --pr` gives, from the env fact `slack.user <login>` (rows
keyed by GitHub login, case ignored), then one `team:<slug>` line per team owner: a team has no member id, so it is
named in the ask and never mentioned.

| Exit | Output | Do |
|---|---|---|
| 0 | `<@U…> <@U…>`, then `team:<slug>` lines | put the mention line after `cc`; name each team in the ask's `<team>` slot; a team-only output has no mention line: leave the cc off |
| 4 | `NEEDS slack.user <login>` per line, no mention line | resolve each (`kb.py discover slack.user <login>`), then run again; never type `@name` or a guessed id |
| 3 | nothing | no owner to mention: leave the cc off |
| 2 | stderr `FAIL …` | the PR read failed, the env store cannot be read, or a stored id is not a Slack member id: never "no row"; retry once, fix the row |

A row past its ttl is still used; its re-verify hint is on stderr.
