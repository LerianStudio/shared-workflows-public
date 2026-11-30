#!/usr/bin/env bash
# Prints the CI verdict of a pull request: green, pending or failed (one word, last stdout line),
# and on stderr the detail (which checks failed, or which are still missing or pending).
# The chart-bump-checks composite runs it and turns those two streams into its outputs.
#
# env: GH_TOKEN REPO PR_NUMBER REQUIRED_CHECKS IGNORED_CHECKS NON_BLOCKING_PENDING [HEAD_SHA]
#   REQUIRED_CHECKS       newline list; each must exist and pass
#   IGNORED_CHECKS        JSON list; left out entirely. A check matches an entry by its exact
#                         name or by a name ending in " / <entry>" (a called workflow's job, which
#                         GitHub prefixes with the calling job's id)
#   NON_BLOCKING_PENDING  JSON list; may still be pending, but a failure blocks
#   HEAD_SHA              optional; `gh pr checks` reads the live head, so the head is read before
#                         and after the checks, and anything but HEAD_SHA both times is pending.
#                         Every check run at HEAD_SHA is also read, and one not completed (a
#                         queued re-run included) is pending unless ignored or non-blocking
set -uo pipefail

head_oid() {
  gh pr view "$PR_NUMBER" --repo "$REPO" --json headRefOid --jq .headRefOid 2>/dev/null
}

head_before=""
if [ -n "${HEAD_SHA:-}" ]; then
  head_before=$(head_oid) || head_before=""
fi

checks=""
for _ in 1 2 3; do
  checks=$(gh pr checks "$PR_NUMBER" --repo "$REPO" --json name,bucket 2>/dev/null) && [ -n "$checks" ] && break
  checks=""
  sleep 5
done
if [ -z "$checks" ]; then
  echo "::warning::Could not read the checks of #${PR_NUMBER}"
  echo pending
  exit 0
fi

if [ -n "${HEAD_SHA:-}" ]; then
  head_after=$(head_oid) || head_after=""
  if [ "$head_before" != "$HEAD_SHA" ] || [ "$head_after" != "$HEAD_SHA" ]; then
    echo "Head of #${PR_NUMBER} moved: expected ${HEAD_SHA}, read ${head_before:-nothing} before and ${head_after:-nothing} after the checks" >&2
    echo pending
    exit 0
  fi
  # `gh pr checks` keeps one run per check name and prefers a completed run over a queued
  # re-run of the same check (cli/cli#14371), so a passed check that was re-run would still
  # read as pass. Read every check run at HEAD_SHA: any that is not completed is pending.
  if ! unfinished=$(gh api --paginate "repos/${REPO}/commits/${HEAD_SHA}/check-runs?per_page=100" \
      --jq '.check_runs[] | select(.status != "completed") | .name' 2>/dev/null); then
    echo "Could not read the check runs of ${HEAD_SHA}" >&2
    echo pending
    exit 0
  fi
  queued=$(jq -R -s -r --argjson ignored "$IGNORED_CHECKS" --argjson nb "$NON_BLOCKING_PENDING" '
    split("\n") | map(select(. != ""))
    | map(select(. as $n
        | (any($ignored[]; . as $i | $n == $i or ($n | endswith(" / " + $i))) or ($nb | index($n)))
        | not))
    | unique | join(",")' <<<"$unfinished")
fi
queued=${queued:-}

checks=$(jq -c --argjson ignored "$IGNORED_CHECKS" \
  'map(select(.name as $n | any($ignored[]; . as $i | $n == $i or ($n | endswith(" / " + $i))) | not))' <<<"$checks")
failed=$(jq -r 'map(select(.bucket == "fail" or .bucket == "cancel")) | .[].name' <<<"$checks")
if [ -n "$failed" ]; then
  echo "Checks failed: $(paste -sd ',' - <<<"$failed")" >&2
  echo failed
  exit 0
fi
# After the failure rule, so a failed check still wins over a run that is not done yet.
if [ -n "$queued" ]; then
  echo "Not yet. Check runs not completed at ${HEAD_SHA}: ${queued}" >&2
  echo pending
  exit 0
fi
missing=""
while IFS= read -r name; do
  [ -z "$name" ] && continue
  jq -e --arg n "$name" 'any(.[]; .name == $n and .bucket == "pass")' <<<"$checks" >/dev/null || missing+="${name}; "
done <<<"$REQUIRED_CHECKS"
pending=$(jq -r --argjson nb "$NON_BLOCKING_PENDING" \
  'map(select(.bucket == "pending" and (.name as $n | $nb | index($n) | not))) | .[].name' <<<"$checks" | paste -sd ',' -)
if [ -n "$missing" ] || [ -n "$pending" ]; then
  echo "Not yet. Required not passed: ${missing:-none}. Pending: ${pending:-none}" >&2
  echo pending
  exit 0
fi
echo "All checks green." >&2
echo green
