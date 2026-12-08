<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>severino-ticket-delete</h1></td>
  </tr>
</table>

Deletes the Severino card of a chart review ticket once its pull request was closed without a merge. The ticket is the thread [severino-ticket](../severino-ticket/README.md) opens; this composite replies `@Severino delete` in it, as a person would, so a closed bump does not leave an orphan card on the board.

Used by [`severino-ticket-delete.yml`](../../../docs/severino-ticket-delete.md).

## Behavior

1. Reads the pull request. One that is open or merged keeps its card; one without `ticket-label` never had a ticket. Both end with nothing called on Slack.
2. Resolves `slack-channel` to its ID when it is a `#name` (`conversations.list`).
3. Reads the channel history (`conversations.history`) from a minute before the pull request was opened, up to 50 pages of 200 messages, and keeps every message whose text carries `helm chart PR review | <pull request url>` (or `<pull request url|label>`, the form Slack keeps for a link a person posted): the root of each ticket posted for it. A rerun may have posted more than one, and each is handled.
4. Skips a root whose card is already closed or gone: Severino's done (`done-2`), canceled (`x`) or deleted (`deleted`) reaction on it, no Severino confirmation (`:white_check_mark: <url|KEY-n> | PR: …`) in its thread, or a Severino `foi deletado` answer.
5. Replies `<@Severino> delete` in the thread and waits up to `wait-seconds` for Severino's `foi deletado`.

No thread link is stored anywhere: the ticket's root text is the contract, so pull requests ticketed before this composite existed are handled too.

The post comes from the bot of `slack-bot-token`, Hob-bot: Severino ignores its own messages, so its token cannot be used.

### Failures

- An empty `slack-bot-token`, `bot-mention` or `slack-channel`, an unknown channel name, or a refused history or thread read fails the step. A `missing_scope` error names the scope.
- A refused post, a Severino refusal (`:warning:`, `❌`, `:error-win:`) or no answer within `wait-seconds` is a warning that names the card and the thread's ts, so a person can finish there. Severino's text is never copied to the log.
- A rate-limited read waits and tries again.

### Dry run

`dry-run: true` reads the pull request, the history and the threads, and prints `would post <@BOT> delete in thread <ts> (<KEY>)` for each card it would delete. It posts nothing. Without Slack config it only prints that it would look for the ticket.

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `github-token` | Token that reads the pull request (`pull-requests: read`) | Yes | — |
| `pr-number` | Pull request whose ticket is deleted | Yes | — |
| `slack-bot-token` | Hob-bot's token: `chat:write` and `channels:history` (`groups:history` for a private channel), plus `channels:read`/`groups:read` for a `#name` channel. Not Severino's own token | Yes | — |
| `bot-mention` | Slack user ID of Severino | Yes | — |
| `slack-channel` | Channel the tickets were posted to: an ID, or a `#name` the bot can see | Yes | — |
| `ticket-label` | Label severino-ticket adds once a ticket was sent; a pull request without it is skipped | No | `severino-ticket-sent` |
| `wait-seconds` | How long to wait for Severino to confirm each delete | No | `60` |
| `dry-run` | Find the tickets and print what would be deleted; post nothing | No | `false` |

The repository is the running one (`github.repository`). The bot must be a member of the channel.

## Outputs

| Output | Description |
|--------|-------------|
| `deleted` | How many cards Severino confirmed deleted |

## Usage as composite step

```yaml
jobs:
  delete:
    name: Delete Severino card
    if: ${{ !github.event.pull_request.merged }}
    runs-on: ${{ vars.GENERAL_RUNNERS || vars.FALLBACK_RUNNERS }}
    permissions:
      pull-requests: read
    steps:
      - uses: LerianStudio/shared-workflows-public/src/notify/severino-ticket-delete@v1
        with:
          github-token: ${{ github.token }}
          pr-number: ${{ github.event.pull_request.number }}
          slack-bot-token: ${{ secrets.HOB_BOT_SLACK_TOKEN }}
          bot-mention: ${{ secrets.SLACK_BOT_SEVERINO }}
          slack-channel: ${{ vars.SLACK_CHANNEL_DEVOPS }}
```

## Required permissions

```yaml
permissions:
  pull-requests: read   # read the pull request and its labels
```

## Tests

`python3 src/notify/severino-ticket-delete/test.py` drives `delete.sh` with stub `gh` and `curl` on `PATH`, so nothing reaches GitHub or Slack. It covers: a closed pull request whose card is deleted, the history read starting a minute before the pull request opened, a merged or open pull request and one without the ticket label left alone, the missing-config error, another pull request's ticket not matching (a longer pull request number included), a labelled `<url|label>` link, several tickets of one pull request, the done, canceled and deleted reactions, a thread without confirmation or already deleted, a Severino refusal, no answer, a refused post, an answer older than the delete, a missing history scope, a `#name` channel resolved and an unknown one, and the dry run.
