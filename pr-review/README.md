# pr-review / pr-scan tooling

Scripts live in `$BATON/skills/pr-review/scripts/` and `$BATON/skills/pr-scan/`. Their
per-user **state** lives outside this repo, in the workspace's `.context/state/pr-review/` (found through
`kit_profile.py context` on a clone and a plugin install alike; override with `PR_REVIEW_HOME`; `setup.sh` creates the dir and seeds the config):

- `config.json` — tuning only: sweep repos, freshness window, footer, auto-approve gate, bundle caps,
  `.submitted` retention, the wording keys `voice_file` and `max_sentence_words`. Seeded from `config.example.json` here. The GitHub facts are not in it: the scripts
  read the login (`WORKSPACE_GITHUB_LOGIN`), owner (`github.org`), bot list (`github.bots` + `github.review_bot`)
  and owner teams (`github.owner_teams`) through `kit_profile.py review-facts`, which names the key when one is unset.
- `ledger.jsonl` — one JSON line per (repo, pr, head) event: `surfaced`, `reviewed`, `replied`,
  `skipped`, `shadow_approve`, `shadow_fallback`, `auto_approved`, `uncertain` (a POST that may have landed), `post_failed` (a POST GitHub refused),
  `announced` (an unseen row a brief named past its row cap) and `kb_flush` (the review's own KB record, never the last word on a head). Appends take `.ledger.lock`.
- `.submitted/<digest>/` — the exact payload of every review posted (`submit-review.sh --confirm`);
  pruned after `submitted_retention_days`.
- `.scan.lock` — held by a running `pr-scan.sh`; a second sweep exits 3 instead of repeating the gh calls and racing the first for `latest` (only `--brief --mark` and `--mark-only` write the ledger, under `ledger-append.sh`'s lock); `.scan-monitor.lock` / `.scan-monitor.stamp` / `.scan-monitor.last` — the `pr-scan --monitor` loop's one-loop lock, its last-tick time and its last error line.

Nothing else lives in this directory — the former `config.json` / `ledger.jsonl` / `.submitted`
compatibility symlinks were removed on 2026-09-24; every script resolves `PR_REVIEW_HOME` itself.
