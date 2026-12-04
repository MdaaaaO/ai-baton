# Our last kit review of a PR: the last review of ours whose body carries the `pr-review:v1` marker and whose
# state is neither PENDING nor DISMISSED, with the head the marker names added as `marker_head`. Null when there is none.
# An empty-body review of ours (a thread reply shows up as one) never counts: it says nothing about a head the kit reviewed.
# Used by fetch-context.sh (the mode) and pr-scan.sh (my_head). Run: jq -c --arg me <login> -f my-review.jq <reviews.json>
[ .[] | select(.user.login == $me and .state != "PENDING" and .state != "DISMISSED")
  | ((.body // "") | [capture("pr-review:v1 head=(?<h>[0-9a-f]+)")] | first | .h) as $h
  | select($h != null) | . + {marker_head: $h} ] | last // null
