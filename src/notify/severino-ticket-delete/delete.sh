#!/usr/bin/env bash
# Deletes the Severino card of a chart review ticket when its pull request was closed without a
# merge: posts `<@BOT> delete` in the ticket's thread and waits for Severino's "foi deletado".
#
# The ticket thread is found in the channel history, not in a stored link: severino-ticket posts
#   <@BOT> helm chart PR review | <url> | ...
# so every root message posted since the pull request was opened whose text carries
# `helm chart PR review | <url>` is a ticket of it (a rerun may have posted more than one).
# A root is skipped when its card is already gone or closed: no Severino confirmation in the
# thread, a "foi deletado" answer, or Severino's done, canceled or deleted reaction on the root.
#
# env: GH_TOKEN REPO PR_NUMBER SLACK_BOT_TOKEN BOT_MENTION SLACK_CHANNEL TICKET_LABEL
#      DRY_RUN (optional): "true" prints what it would delete and posts nothing.
#      WAIT_SECONDS (optional, default 60), POLL_SECONDS (optional, default 3): Severino's answer.
#      MAX_PAGES (optional, default 50): history pages (200 messages each) read at most.
# The token (Hob-bot, not Helmilton nor Severino) needs chat:write and channels:history
# (groups:history for a private channel), plus channels:read/groups:read when SLACK_CHANNEL is
# a #name. Writes deleted=<n> to GITHUB_OUTPUT. Only a missing input or an unreadable channel
# fails the step; a Severino refusal or a missing answer is a warning naming the thread.
set -euo pipefail

DELETED=0
emit() {
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    echo "deleted=${DELETED}" >> "$GITHUB_OUTPUT"
  fi
}
trap emit EXIT

num() { if [[ "${1:-}" =~ ^[0-9]+$ ]]; then echo $((10#$1)); else echo "$2"; fi; }
WAIT_SECONDS=$(num "${WAIT_SECONDS:-}" 60)
POLL_SECONDS=$(num "${POLL_SECONDS:-}" 3)
MAX_PAGES=$(num "${MAX_PAGES:-}" 50)
DRY_RUN=${DRY_RUN:-false}

pr=$(gh pr view "$PR_NUMBER" --repo "$REPO" --json state,url,createdAt,mergedAt,labels)
if ! jq -e '.state == "CLOSED" and (.mergedAt // "") == ""' <<<"$pr" >/dev/null; then
  echo "Pull request is open or merged; its Severino card stays"
  exit 0
fi
if ! jq -e --arg l "$TICKET_LABEL" 'any(.labels[]; .name == $l)' <<<"$pr" >/dev/null; then
  echo "Pull request has no ${TICKET_LABEL} label: no Severino ticket was sent for it"
  exit 0
fi
if [ -z "${SLACK_BOT_TOKEN:-}" ] || [ -z "${BOT_MENTION:-}" ] || [ -z "${SLACK_CHANNEL:-}" ]; then
  if [ "$DRY_RUN" = "true" ]; then
    echo "Dry run without Slack config: would look for the ticket of $(jq -r .url <<<"$pr") and post <@${BOT_MENTION:-BOT}> delete in its thread"
    exit 0
  fi
  echo "::error::The slack-bot-token, bot-mention or slack-channel input is empty; the Severino card was not deleted"
  exit 1
fi

PR_URL=$(jq -r .url <<<"$pr")
# Severino's tickets are posted a few seconds after the pull request opens; a minute of margin
# covers clock skew.
OLDEST=$(( $(jq -r '.createdAt | fromdateiso8601' <<<"$pr") - 60 ))

# slack <method> [curl -G args...]: a read call; prints the JSON, retries a rate limit.
slack() {
  local method=$1 resp
  shift
  while :; do
    resp=$(curl -s --connect-timeout 10 --max-time 30 -G \
      -H "Authorization: Bearer ${SLACK_BOT_TOKEN}" "$@" \
      "https://slack.com/api/${method}")
    if [ "$(jq -r '.error // ""' <<<"$resp" 2>/dev/null)" = "ratelimited" ]; then
      sleep "$(( POLL_SECONDS > 0 ? POLL_SECONDS : 1 ))"
      continue
    fi
    printf '%s' "$resp"
    return 0
  done
}

# Fails the step on a read error: without the history, nothing can be told about the card.
read_or_die() {
  if ! jq -e '.ok == true' <<<"$2" >/dev/null 2>&1; then
    local err hint=""
    err=$(jq -r '.error // "unknown"' <<<"$2" 2>/dev/null || echo unknown)
    [ "$err" = "missing_scope" ] && hint="; the token needs $3"
    echo "::error::Slack refused ${1} (${err})${hint}"
    exit 1
  fi
}

CHANNEL_ID=$SLACK_CHANNEL
if ! [[ "$CHANNEL_ID" =~ ^[CG][A-Z0-9]{2,}$ ]]; then
  name=${CHANNEL_ID#\#}
  CHANNEL_ID=""
  cursor=""
  while :; do
    resp=$(slack conversations.list --data-urlencode "types=public_channel,private_channel" \
      --data-urlencode "exclude_archived=true" --data-urlencode "limit=1000" ${cursor:+--data-urlencode "cursor=${cursor}"})
    read_or_die "the channel list" "$resp" "channels:read (groups:read for a private channel)"
    CHANNEL_ID=$(jq -r --arg n "$name" '[.channels[] | select(.name == $n) | .id][0] // ""' <<<"$resp")
    cursor=$(jq -r '.response_metadata.next_cursor // ""' <<<"$resp")
    [ -n "$CHANNEL_ID" ] || [ -z "$cursor" ] && break
  done
  if [ -z "$CHANNEL_ID" ]; then
    echo "::error::No channel named #${name} is visible to the bot; /invite it or pass the channel id"
    exit 1
  fi
fi

# Every root of this pull request's tickets, oldest first. Slack stores the link as <url>, or
# as <url|label> when a person (or a client that formats links) posted the ticket.
MARK="helm chart PR review | <${PR_URL}"
roots='[]'
cursor=""
for _ in $(seq "$MAX_PAGES"); do
  resp=$(slack conversations.history --data-urlencode "channel=${CHANNEL_ID}" \
    --data-urlencode "oldest=${OLDEST}" --data-urlencode "limit=200" ${cursor:+--data-urlencode "cursor=${cursor}"})
  read_or_die "the channel history" "$resp" "channels:history (groups:history for a private channel)"
  roots=$(jq -c --argjson acc "$roots" --arg mark "$MARK" \
    '$acc + [.messages[] | select((.text // "") | contains($mark + ">") or contains($mark + "|")) | {ts, reactions: [(.reactions // [])[].name]}]' <<<"$resp")
  cursor=$(jq -r '.response_metadata.next_cursor // ""' <<<"$resp")
  [ -z "$cursor" ] && break
done
roots=$(jq -c 'sort_by(.ts | tonumber)' <<<"$roots")
count=$(jq 'length' <<<"$roots")
if [ "$count" -eq 0 ]; then
  echo "::notice::No Severino ticket for ${PR_URL} found in the channel since the pull request was opened"
  exit 0
fi

# reply runs inside $(...), which captures stdout; its warning goes to fd 3, a copy of the
# step's stdout, so the runner still reads it.
exec 3>&1
# reply <root-ts> <text>: posts in the thread; prints the reply's ts.
reply() {
  local body resp
  body=$(jq -n --arg channel "$CHANNEL_ID" --arg ts "$1" --arg text "$2" \
    '{channel: $channel, thread_ts: $ts, text: $text}')
  resp=$(curl -s --connect-timeout 10 --max-time 30 -X POST \
    -H "Authorization: Bearer ${SLACK_BOT_TOKEN}" \
    -H "Content-type: application/json; charset=utf-8" \
    --data "$body" "https://slack.com/api/chat.postMessage")
  if ! jq -e '.ok == true' <<<"$resp" >/dev/null 2>&1; then
    echo "::warning::The delete reply was refused (Slack error: $(jq -r '.error // "unknown"' <<<"$resp" 2>/dev/null)). Thread $1; delete the card by hand." >&3
    return 1
  fi
  jq -r '.ts // ""' <<<"$resp"
}

# Severino's reactions on a ticket root (config.py STATUS_EMOJIS): the card is closed or gone.
CLOSED_REACTIONS='["done-2","x","deleted"]'
CONFIRMATION='^:white_check_mark: <[^|>]+\|[A-Z][A-Z0-9]*-[0-9]+> \| PR: '
DELETED_RE='foi deletad'
REFUSAL='^\s*(:warning:|❌)|:error-win:'

while IFS= read -r row; do
  ts=$(jq -r .ts <<<"$row")
  if jq -e --argjson closed "$CLOSED_REACTIONS" 'any(.reactions[]; IN($closed[]))' <<<"$row" >/dev/null; then
    echo "Thread ${ts}: the card is already done, canceled or deleted"
    continue
  fi
  thread=$(slack conversations.replies --data-urlencode "channel=${CHANNEL_ID}" \
    --data-urlencode "ts=${ts}" --data-urlencode "limit=200")
  read_or_die "the ticket thread ${ts}" "$thread" "channels:history (groups:history for a private channel)"
  sev() { jq -c --arg bot "$BOT_MENTION" '[.messages[] | select(.user == $bot)]' <<<"$thread"; }
  if ! jq -e --arg re "$CONFIRMATION" 'any(.[]; .text | test($re))' <<<"$(sev)" >/dev/null; then
    echo "Thread ${ts}: Severino never confirmed a card; nothing to delete"
    continue
  fi
  if jq -e --arg re "$DELETED_RE" 'any(.[]; .text | test($re; "i"))' <<<"$(sev)" >/dev/null; then
    echo "Thread ${ts}: the card was already deleted"
    continue
  fi
  key=$(jq -r --arg re "$CONFIRMATION" '[.[] | select(.text | test($re)) | .text][0]' <<<"$(sev)" \
    | grep -oE '\|[A-Z][A-Z0-9]*-[0-9]+>' | head -n1 | tr -d '|>')
  if [ "$DRY_RUN" = "true" ]; then
    echo "Dry run: would post <@${BOT_MENTION}> delete in thread ${ts} (${key})"
    continue
  fi
  if ! sent=$(reply "$ts" "<@${BOT_MENTION}> delete"); then
    continue
  fi
  deadline=$(( $(date +%s) + WAIT_SECONDS ))
  outcome=""
  while :; do
    thread=$(slack conversations.replies --data-urlencode "channel=${CHANNEL_ID}" \
      --data-urlencode "ts=${ts}" --data-urlencode "limit=200")
    if jq -e '.ok == true' <<<"$thread" >/dev/null 2>&1; then
      outcome=$(jq -r --arg bot "$BOT_MENTION" --arg after "$sent" --arg ok "$DELETED_RE" --arg no "$REFUSAL" '
        [.messages[] | select(.user == $bot and ((.ts | tonumber) > ($after | tonumber)))]
        | sort_by(.ts | tonumber)
        | map(if (.text | test($ok; "i")) then "deleted" elif (.text | test($no)) then "refused" else empty end)
        | first // ""' <<<"$thread")
    fi
    [ -n "$outcome" ] && break
    if [ "$(date +%s)" -ge "$deadline" ]; then
      outcome="timeout"
      break
    fi
    sleep "$POLL_SECONDS"
  done
  case "$outcome" in
    deleted)
      DELETED=$((DELETED + 1))
      echo "Severino deleted ${key} (thread ${ts})" ;;
    refused)
      echo "::warning::Severino refused to delete ${key}; its answer is in thread ${ts}." ;;
    *)
      echo "::warning::Severino did not confirm the delete of ${key} within ${WAIT_SECONDS}s. Thread ${ts}; check it by hand." ;;
  esac
done < <(jq -c '.[]' <<<"$roots")
