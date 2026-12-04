# Our kit reviews of a PR. Run: jq [-r] --arg me <login> --arg scope mode|scan --arg head <live head sha> -f my-review.jq <reviews.json>
# (all three --arg are required; jq 1.5 has no $ARGS). One definition of a kit review, read by fetch-context.sh and pr-scan.sh:
# ours (login $me), not PENDING, not DISMISSED, and its body carries the marker submit-review.sh writes,
# `pr-review:v1 head=<h> base=<b>`, whose <h> is the commit the review sits on (`commit_id`). A marker that names another commit
# (quoted or copied) makes no kit review; an empty-body review (a thread reply shows up as one) never does.
#  scope=mode (fetch-context.sh, the review mode): our last kit review plus `marker_head`, or null.
#  scope=scan (pr-scan.sh, its one thread-reply case; -r): the head of our last kit review on an older head, printed only when every review of
#    ours on the live head is a bodiless COMMENTED one (at least one), and no review of ours on another commit has a marker naming the
#    live head (origin/main's my_head reads that marker); else "". The caller also checks the ledger and our open threads.
def kit_head: ((.body // "") | [capture("pr-review:v1 head=(?<h>[0-9a-f]+) base=[0-9a-f]+")] | first | .h) as $h
  | if $h != null and $h == .commit_id then $h else null end;
def ours: select(.user.login == $me and .state != "PENDING");
def kit: ours | select(.state != "DISMISSED") | kit_head as $h | select($h != null) | . + {marker_head: $h};
def named_head: (((.body // "") | [capture("pr-review:v1 head=(?<h>[0-9a-f]+)")] | first | .h) // .commit_id);
if $scope == "mode" then [.[] | kit] | last // null
elif $scope == "scan" then
  [.[] | ours | select(.commit_id == $head)] as $on_head
  | ([.[] | kit | select(.commit_id != $head)] | last) as $k
  | if $k != null and ($on_head | length) > 0
       and all($on_head[]; .state == "COMMENTED" and (.body // "") == "")
       and all(.[] | ours | select(.commit_id != $head); named_head != $head)
    then $k.marker_head else "" end
else error("my-review.jq: --arg scope must be mode or scan, got \($scope)") end
