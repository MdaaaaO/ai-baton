# pr-review / pr-scan tooling

Scripts live in `$BATON/skills/pr-review/scripts/` and `$BATON/skills/pr-scan/`. Their
per-user **state** lives outside this repo, in the workspace's `.context/state/pr-review/` (found through
`kit_profile.py context` on a clone and a plugin install alike; override with `PR_REVIEW_HOME`; `setup.sh` creates the dir and seeds the config):

- `config.json` — tuning only: sweep repos, freshness window, footer, auto-approve gate, bundle caps,
  `.submitted` retention, the wording keys `voice_file` and `max_sentence_words`. Seeded from `config.example.json` here. The GitHub facts are not in it: the scripts
  read the login (`WORKSPACE_GITHUB_LOGIN`), owner (`github.org`), bot list (`github.bots` + every review bot: `github.review_bot`, `github.review_bots`)
  and owner teams (`github.owner_teams`) through `kit_profile.py review-facts`, which names the key when one is unset.
- `ledger.jsonl` — one JSON line per (repo, pr, head) event. Appends take `.ledger.lock`. Every status the scripts write, with the writer:
  `surfaced` (`pr-scan.sh --brief --mark`: a row a brief showed), `announced` (`pr-scan.sh`: an unseen row past `max_rows`, named but not shown),
  `handed` (`pr-scan.sh --brief --mark`: a shown, auto-eligible row given to a review runner, one per sweep), `runner_dead` (`pr-scan.sh --brief --mark`: the runner never answered after `dead_runner_ticks` hand-offs and `dead_runner_minutes`; written once per head),
  `reviewed` (`submit-review.sh`: a review a person posted), `replied` (`reply-threads.sh`: thread replies landed),
  `auto_approved` (`submit-review.sh --auto`), `auto_commented` (`--auto-comment`, a COMMENT), `auto_approved_clean` (`--auto-comment`, an APPROVE on a clean sheet),
  `clean_pending` (`submit-review.sh`: a clean sheet refused only because checks were pending, once per head),
  `shadow_comment` (`submit-review.sh`: the COMMENT posted in `auto_comment` shadow mode), `shadow_approve_clean` and `shadow_approve_refused` (`submit-review.sh`: the gate's would-approve verdict beside that COMMENT),
  `shadow_approve` and `shadow_fallback` (written by the runner per `reference/auto-approve.md`: would approve, or fell back to the walk),
  `skipped` (a person's skip, appended with `ledger-append.sh`), `held` (`post.sh`, or the runner on a refused body: a hold),
  `post_failed` (`submit-review.sh`: GitHub refused the POST), `uncertain` (`submit-review.sh`: a POST that got no review id, so it may have landed),
  `kb_flush` (`post.sh`: the review's own KB record: comments, `kb_added`, `traps_hit`).
- `.submitted/<digest>/` — the exact payload of every review posted (`submit-review.sh --confirm`);
  pruned after `submitted_retention_days`.
- `.scan.lock` — held by a running `pr-scan.sh`; a second sweep exits 3 instead of repeating the gh calls and racing the first for `latest` (only `--brief --mark` and `--mark-only` write the ledger, under `ledger-append.sh`'s lock); `.scan-monitor.lock` / `.scan-monitor.stamp` / `.scan-monitor.last` — the `pr-scan --monitor` loop's one-loop lock, its last-tick time and its last error line.

Nothing else lives in this directory — the former `config.json` / `ledger.jsonl` / `.submitted`
compatibility symlinks were removed on 2026-09-24; every script resolves `PR_REVIEW_HOME` itself.
