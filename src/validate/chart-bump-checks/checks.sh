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
#                         The latest check run of every name at HEAD_SHA is also read, and it is
#                         authoritative: a run completed other than success/neutral/skipped is a
#                         failure, one not completed (a queued re-run included) is pending unless
#                         non-blocking, and a required check passes only if its latest run there
#                         (when it has one) completed as success. Ignored names are left out
set -uo pipefail

# A check name is ignored when it equals an entry or ends in " / <entry>" (a called workflow's job).
# shellcheck disable=SC2016 # a jq program: $n and $i are jq variables
IGNORED_JQ='def ignored: . as $n | any($ignored[]; . as $i | $n == $i or ($n | endswith(" / " + $i)));'

head_oid() {
  gh pr view "$PR_NUMBER" --repo "$REPO" --json headRefOid --jq .headRefOid 2>/dev/null
}

head_before=""
if [ -n "${HEAD_SHA:-}" ]; then
  head_before=$(head_oid) || head_before=""
fi

# gh's stderr is kept, so a read that keeps failing says why (a missing token permission reads
# exactly like an outage otherwise). Only its last line is reported.
checks=""
gh_err=$(mktemp)
trap 'rm -f "$gh_err"' EXIT
for _ in 1 2 3; do
  checks=$(gh pr checks "$PR_NUMBER" --repo "$REPO" --json name,bucket 2>"$gh_err") && [ -n "$checks" ] && break
  checks=""
  sleep 5
done
if [ -z "$checks" ]; then
  reason=$(grep -v '^[[:space:]]*$' "$gh_err" | tail -n1 | tr -d '\r')
  echo "::warning::Could not read the checks of #${PR_NUMBER}${reason:+: ${reason}}"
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
  # read as pass, and a re-run that has since failed may lose to the old pass. Read the latest
  # run of every name at HEAD_SHA (filter=latest is the API default, named so it cannot drift)
  # and let it decide: its failure fails, its unfinished run holds.
  if ! runs=$(gh api --paginate "repos/${REPO}/commits/${HEAD_SHA}/check-runs?per_page=100&filter=latest" \
      --jq '.check_runs[] | {name, status, conclusion}' 2>/dev/null) \
    || ! runs=$(jq -s -c --argjson ignored "$IGNORED_CHECKS" "${IGNORED_JQ}"'
        if all(.[]; type == "object" and (.name | type) == "string") then . else error("not check runs") end
        | map(select(.name | ignored | not))' <<<"$runs" 2>/dev/null); then
    echo "Could not read the check runs of ${HEAD_SHA}" >&2
    echo pending
    exit 0
  fi
  queued=$(jq -r --argjson nb "$NON_BLOCKING_PENDING" '
    map(select(.status != "completed" and (.name as $n | $nb | index($n) | not)))
    | map(.name) | unique | join(",")' <<<"$runs")
fi
runs=${runs:-[]}
queued=${queued:-}

checks=$(jq -c --argjson ignored "$IGNORED_CHECKS" "${IGNORED_JQ}"'map(select(.name | ignored | not))' <<<"$checks")
# A run at HEAD_SHA that completed as failure, cancelled, timed_out, action_required... fails
# even when `gh pr checks` still shows an older pass of the same name.
failed=$( {
  jq -r 'map(select(.bucket == "fail" or .bucket == "cancel")) | .[].name' <<<"$checks"
  jq -r 'map(select(.status == "completed" and ((.conclusion // "") | IN("success", "neutral", "skipped") | not))) | .[].name' <<<"$runs"
} | awk 'NF && !seen[$0]++')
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
  # Passed in `gh pr checks`, and, when HEAD_SHA has runs of that name, every latest one
  # completed as success: a skipped or neutral latest run is not a pass of a required check.
  jq -e --arg n "$name" --argjson runs "$runs" \
    'any(.[]; .name == $n and .bucket == "pass")
     and all($runs[] | select(.name == $n); .status == "completed" and .conclusion == "success")' \
    <<<"$checks" >/dev/null || missing+="${name}; "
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
