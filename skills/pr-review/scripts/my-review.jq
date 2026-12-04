# Our last review of a PR, as one of two readings chosen by `--arg scope`. Run: jq -c --arg me <login> [--arg scope scan] -f my-review.jq <reviews.json>
# Both never take a PENDING or a DISMISSED review, and return null when none qualifies.
#  (no scope, the review MODE: fetch-context.sh) the last review whose body carries the `pr-review:v1` marker, with the head the marker
#    names as `marker_head`. An empty-body review never counts: a thread reply shows up as one, and says nothing about a head the kit reviewed.
#  (scope=scan, the row state: pr-scan.sh) the last review that carries the marker, OR has a verdict (APPROVED, CHANGES_REQUESTED), OR has a
#    non-empty body. Its head is `anchor`: the marker's head when it has one, else its commit_id (a hand review counts on the head it sits on).
def mh: ((.body // "") | [capture("pr-review:v1 head=(?<h>[0-9a-f]+)")] | first | .h);
[ .[] | select(.user.login == $me and .state != "PENDING" and .state != "DISMISSED") | mh as $h
  | if ($ARGS.named.scope // "") == "scan"
    then select($h != null or .state == "APPROVED" or .state == "CHANGES_REQUESTED" or ((.body // "") | test("\\S"))) | . + {anchor: ($h // .commit_id)}
    else select($h != null) | . + {marker_head: $h} end ] | last // null
