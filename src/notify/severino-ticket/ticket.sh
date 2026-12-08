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
#      CLASSIFICATION (optional): after Severino confirms the card, reply `<@BOT> label <it>` in the
#        thread and wait for `classificada como`.
#      AGENT (optional): Slack user id (U…/W…) tagged last in the thread to review the pull request
#        and hand it to the domain agent, e.g. Noro.
#      WAIT_SECONDS (optional, default 60): how long to wait for each Severino answer.
#      POLL_SECONDS (optional, default 3): pause between thread reads.
# The follow-up (label and agent) runs only after the ticket was sent; any failure in it is a
# warning, never a failed step: the ticket and the veto already hold, and a person can finish in
# the thread. It reads the thread with conversations.replies, so the token also needs
# channels:history (groups:history for a private channel). Writes card-key (MAP-n, or a Jira key) when confirmed.
set -euo pipefail

emit() {
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    echo "sent=$1" >> "$GITHUB_OUTPUT"
  fi
}

# Severino's primary labels (CLASSIFICATION_LABELS in severino-bot); anything else would be refused.
CLASSIFICATION=${CLASSIFICATION:-}
AGENT=${AGENT:-}
case "$CLASSIFICATION" in
  "" | operational-excellence | security | reliability | performance-efficiency | cost-optimization | sustainability) ;;
  *)
    echo "::error::classification must be one of Severino's labels (operational-excellence, security, reliability, performance-efficiency, cost-optimization, sustainability)"
    emit false
    exit 1
    ;;
esac
if [ -n "$AGENT" ] && ! [[ "$AGENT" =~ ^[UW][A-Z0-9]{2,}$ ]]; then
  echo "::error::agent must be a Slack user id (U… or W…)"
  emit false
  exit 1
fi
WAIT_SECONDS=${WAIT_SECONDS:-60}
POLL_SECONDS=${POLL_SECONDS:-3}
# Read as base 10: a zero-padded value (08) is not octal.
if [[ "$WAIT_SECONDS" =~ ^[0-9]+$ ]]; then WAIT_SECONDS=$((10#$WAIT_SECONDS)); else WAIT_SECONDS=60; fi
if [[ "$POLL_SECONDS" =~ ^[0-9]+$ ]]; then POLL_SECONDS=$((10#$POLL_SECONDS)); else POLL_SECONDS=3; fi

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

# The agent's request names the chart and the repository, both already safe here: CHART went
# through field(), and REPO is the running repository's owner/name.
agent_text() {
  local text="<@${AGENT}> faça a revisão deste PR de chart \`${CHART}\` de \`${REPO}\` e passe ao agente do domínio: ${PR_URL}"
  if [ -n "$1" ]; then
    text="${text} ($1)"
  fi
  printf '%s' "$text"
}

if [ "${DRY_RUN:-false}" = "true" ]; then
  echo "Dry run: this message is not sent to ${SLACK_CHANNEL:-<no channel>}, and no label is added:"
  printf '%s\n' "$TEXT"
  if [ -n "$CLASSIFICATION" ]; then
    echo "Then, in the thread, once Severino confirms the card:"
    printf '%s\n' "<@${BOT_MENTION:-}> label ${CLASSIFICATION}"
  fi
  if [ -n "$AGENT" ]; then
    echo "And last, in the thread:"
    agent_text "MAP-?"; echo
  fi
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

if [ -z "$CLASSIFICATION" ] && [ -z "$AGENT" ]; then
  exit 0
fi

# The helpers below run inside $(...), which captures stdout; their workflow commands go to fd 3,
# a copy of the step's stdout, so the runner still reads them.
exec 3>&1
ROOT_TS=$(jq -r '.ts // ""' <<<"$response")
# The thread is addressed by the channel ID chat.postMessage answers with: SLACK_CHANNEL may be a
# #name, which chat.postMessage accepts but conversations.replies refuses with channel_not_found.
CHANNEL_ID=$(jq -r '.channel // ""' <<<"$response")
if [ -z "$ROOT_TS" ] || [ -z "$CHANNEL_ID" ]; then
  echo "::warning::Slack returned no message ts or channel; the label and the agent tag were not posted"
  exit 0
fi

# Prints a Slack failure without the text of any message: a thread can name people.
slack_failed() {
  echo "::warning::$1 (Slack error: $(jq -r '.error // "unknown"' <<<"$2" 2>/dev/null)). Thread ${ROOT_TS}; finish it by hand." >&3
}

# reply <text> <step>: posts in the thread; prints the reply's ts.
reply() {
  local body resp
  body=$(jq -n --arg channel "$CHANNEL_ID" --arg ts "$ROOT_TS" --arg text "$1" \
    '{channel: $channel, thread_ts: $ts, text: $text, unfurl_links: false, unfurl_media: false}')
  resp=$(curl -s --connect-timeout 10 --max-time 30 -X POST \
    -H "Authorization: Bearer ${SLACK_BOT_TOKEN}" \
    -H "Content-type: application/json; charset=utf-8" \
    --data "$body" \
    "https://slack.com/api/chat.postMessage")
  if ! jq -e '.ok == true' <<<"$resp" >/dev/null 2>&1; then
    slack_failed "The thread reply for $2 was refused" "$resp"
    return 1
  fi
  jq -r '.ts // ""' <<<"$resp"
}

# await <after-ts> <regex> <step> [flags]: waits for a Severino message in the thread, newer than
# after-ts, whose text matches regex (jq flags, default "i": case-insensitive); prints that text. A Severino answer
# that starts with :warning: or ❌, or carries :error-win:, is a refusal and ends the wait.
await() {
  local after=$1 pattern=$2 step=$3 flags=${4-i} deadline resp msg
  deadline=$(( $(date +%s) + WAIT_SECONDS ))
  while :; do
    resp=$(curl -s --connect-timeout 10 --max-time 30 -G \
      -H "Authorization: Bearer ${SLACK_BOT_TOKEN}" \
      --data-urlencode "channel=${CHANNEL_ID}" \
      --data-urlencode "ts=${ROOT_TS}" \
      --data-urlencode "limit=100" \
      "https://slack.com/api/conversations.replies")
    if ! jq -e '.ok == true' <<<"$resp" >/dev/null 2>&1; then
      if [ "$(jq -r '.error // ""' <<<"$resp" 2>/dev/null)" != "ratelimited" ]; then
        local hint=""
        [ "$(jq -r '.error // ""' <<<"$resp" 2>/dev/null)" = "missing_scope" ] \
          && hint="; the token needs channels:history (groups:history for a private channel)"
        slack_failed "Could not read the thread while waiting for ${step}${hint}" "$resp"
        return 1
      fi
    else
      # Every newer Severino reply in this read, oldest first, up to the first one that is the
      # awaited answer or a refusal: a reply that is neither is skipped, never the read itself.
      msg=$(jq -c --arg bot "$BOT_MENTION" --arg after "$after" --arg re "$pattern" --arg fl "$flags" '
        [.messages[] | select(.user == $bot and ((.ts | tonumber) > ($after | tonumber)))]
        | sort_by(.ts | tonumber)
        | (map(select((.text | test($re; $fl)) or (.text | test("^\\s*(:warning:|❌)|:error-win:")))) | first)
          // ({skipped: (last // empty | .ts)})' <<<"$resp")
      if [ -n "$msg" ] && jq -e 'has("text")' <<<"$msg" >/dev/null; then
        if jq -e --arg re "$pattern" --arg fl "$flags" '.text | test($re; $fl)' <<<"$msg" >/dev/null; then
          jq -r '.text' <<<"$msg"
          return 0
        fi
        echo "::warning::Severino refused while this step waited for ${step}; its answer is in thread ${ROOT_TS}." >&3
        return 1
      elif [ -n "$msg" ]; then
        # Only other Severino messages (not the one awaited): wait past them.
        after=$(jq -r '.skipped' <<<"$msg")
      fi
    fi
    if [ "$(date +%s)" -ge "$deadline" ]; then
      echo "::warning::Severino did not answer within ${WAIT_SECONDS}s while this step waited for ${step}. Thread ${ROOT_TS}; finish it by hand." >&3
      return 1
    fi
    sleep "$POLL_SECONDS"
  done
}

# Severino creates the card from the root message and answers ":white_check_mark: <url|KEY-n> | PR: …".
# The key is the task backend's display key: MAP-n on a Lerian Map channel, a Jira key on a Jira one.
# Only that exact shape, matched case-sensitively, is the confirmation: another Severino answer in
# the thread (a list, a convert to task) can carry other key-shaped links.
CONFIRMATION='^:white_check_mark: <[^|>]+\|[A-Z][A-Z0-9]*-[0-9]+> \| PR: '
if ! confirmation=$(await "$ROOT_TS" "$CONFIRMATION" "the card confirmation" ""); then
  exit 0
fi
# The confirmation pattern above already requires the key, so this always finds it.
CARD_KEY=$(grep -oE '\|[A-Z][A-Z0-9]*-[0-9]+>' <<<"$confirmation" | head -n1 | tr -d '|>')
echo "Severino opened ${CARD_KEY}"
if [ -n "${GITHUB_OUTPUT:-}" ]; then
  echo "card-key=${CARD_KEY}" >> "$GITHUB_OUTPUT"
fi

if [ -n "$CLASSIFICATION" ]; then
  if ! label_ts=$(reply "<@${BOT_MENTION}> label ${CLASSIFICATION}" "the classification"); then
    exit 0
  fi
  if ! await "$label_ts" "classificada como \`?${CLASSIFICATION}" "the classification" >/dev/null; then
    exit 0
  fi
  echo "${CARD_KEY} classified as ${CLASSIFICATION}"
fi

if [ -n "$AGENT" ]; then
  if reply "$(agent_text "$CARD_KEY")" "the agent tag" >/dev/null; then
    echo "Agent tagged in the thread of ${CARD_KEY}"
  fi
fi
