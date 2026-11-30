#!/usr/bin/env bash
# Sends the Severino PR review ticket for a bot chart bump, once per pull request.
#
# Severino parses the message text into a ticket, so its format is a contract:
#   <@BOT> helm chart PR review | <url> | Chart: <chart> | Reason: <reason>
# Labels the pull request REVIEW_LABEL (keeps it off auto-merge) before posting, so the veto holds
# even if the run dies after Slack accepted (a failed veto fails the step, nothing is posted), and TICKET_LABEL (dedupe across runs) only once Slack
# accepted the message. Writes sent=true|false to GITHUB_OUTPUT.
#
# env: GH_TOKEN REPO PR_NUMBER SLACK_BOT_TOKEN BOT_MENTION SLACK_CHANNEL TICKET_LABEL REVIEW_LABEL
#      REASON (optional): why the bump needs a human; Severino puts it in the task body.
#      CHART (optional): chart name; empty falls back to the head branch update/<chart>/...
#      DRY_RUN (optional): "true" prints the message and sends nothing, adds no label.
set -euo pipefail

emit() {
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    echo "sent=$1" >> "$GITHUB_OUTPUT"
  fi
}

pr=$(gh pr view "$PR_NUMBER" --repo "$REPO" --json state,url,headRefName,labels)
if ! jq -e '.state == "OPEN"' <<<"$pr" >/dev/null; then
  echo "Pull request is no longer open; no ticket"
  emit false
  exit 0
fi
if jq -e --arg l "$TICKET_LABEL" 'any(.labels[]; .name == $l)' <<<"$pr" >/dev/null; then
  echo "Severino ticket already sent for this pull request"
  emit false
  exit 0
fi
if [ "${DRY_RUN:-false}" != "true" ] \
  && { [ -z "${SLACK_BOT_TOKEN:-}" ] || [ -z "${BOT_MENTION:-}" ] || [ -z "${SLACK_CHANNEL:-}" ]; }; then
  echo "::error::The slack-bot-token, bot-mention or slack-channel input is empty; the review ticket was not sent"
  emit false
  exit 1
fi

# Slack reads &, < and > as markup (<@U…> mentions, <!channel>, links), so text taken from the
# pull request is escaped; the fixed mention and the URL below are not.
slack_escape() {
  sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'
}
# "|" separates Severino's fields, so it cannot appear inside a field; one line. Cut before the
# escape, so the cut never splits an entity.
field() {
  printf '%s' "$1" | tr '|\n' '/ ' | cut -c1-"$2" | slack_escape
}

PR_URL=$(jq -r .url <<<"$pr")
CHART=${CHART:-}
if [ -z "$CHART" ]; then
  # update/<chart>/<ref>-<timestamp>, as helm-update-chart.yml names it.
  CHART=$(jq -r .headRefName <<<"$pr" | cut -d/ -f2)
fi
CHART=$(field "$CHART" 100)
TEXT="<@${BOT_MENTION:-}> helm chart PR review | ${PR_URL} | Chart: ${CHART}"
REASON=$(field "${REASON:-}" 300)
if [ -n "$REASON" ]; then
  TEXT="${TEXT} | Reason: ${REASON}"
fi

if [ "${DRY_RUN:-false}" = "true" ]; then
  echo "Dry run: this message is not sent to ${SLACK_CHANNEL:-<no channel>}, and no label is added:"
  printf '%s\n' "$TEXT"
  emit false
  exit 0
fi

# The veto goes on first: once Slack accepts, a human owns the pull request, and a run that dies
# right after must not leave it open to auto-merge. No veto, no ticket: a ticket without the veto
# (and with the dedupe label) would leave the pull request open to auto-merge for good, while a
# failed step leaves both labels off, so a later run tries again.
if ! gh api "repos/${REPO}/issues/${PR_NUMBER}/labels" -f "labels[]=${REVIEW_LABEL}" >/dev/null; then
  echo "::error::The ${REVIEW_LABEL} label could not be added; the ticket was not sent, so a later run tries again"
  emit false
  exit 1
fi

payload=$(jq -n --arg channel "$SLACK_CHANNEL" --arg text "$TEXT" '{channel: $channel, text: $text}')
# Bounded: an endpoint that never answers must not hold the run open.
response=$(curl -s --connect-timeout 10 --max-time 30 -X POST \
  -H "Authorization: Bearer ${SLACK_BOT_TOKEN}" \
  -H "Content-type: application/json; charset=utf-8" \
  --data "$payload" \
  "https://slack.com/api/chat.postMessage")
if ! jq -e '.ok == true' <<<"$response" >/dev/null 2>&1; then
  echo "::error::Failed to send the Severino message"
  jq . <<<"$response" 2>/dev/null || printf '%s\n' "$response"
  emit false
  exit 1
fi
echo "Severino ticket sent for ${PR_URL}"
emit true
gh api "repos/${REPO}/issues/${PR_NUMBER}/labels" -f "labels[]=${TICKET_LABEL}" >/dev/null \
  || echo "::warning::Ticket sent, but the ${TICKET_LABEL} label could not be added; a later run may send another"
