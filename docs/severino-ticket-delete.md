<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>severino-ticket-delete</h1></td>
  </tr>
</table>

Reusable workflow that deletes the Severino card of a chart review ticket when its pull request is closed without a merge. Hob-bot replies `@Severino delete` in the ticket's thread through the [severino-ticket-delete](../src/notify/severino-ticket-delete/README.md) composite.

The tickets are the ones [severino-ticket](../src/notify/severino-ticket/README.md) posts for [chart-bump-automerge](chart-bump-automerge.md), [chart-bump-merge](chart-bump-merge.md) and [helm-update-chart](helm-update-chart.md). A bump closed unmerged (replaced by a newer one on the same maintenance line, or closed by hand) otherwise leaves its card open on the board with nothing left to review.

## What it does

The job `Delete Severino card` runs the composite, which:

- leaves an open or merged pull request, and one without `ticket_label`, alone, so the caller can run it on every closed pull request;
- finds every ticket of the pull request in the channel history since the pull request was opened, by the ticket's root text `helm chart PR review | <url>`;
- skips a card already done, canceled or deleted, and a thread where Severino never confirmed a card;
- replies `<@Severino> delete` in each remaining thread and waits for Severino's confirmation.

It shares the concurrency group `chart-bump-ticket-<repository>-<pr>` with the ticket senders, so a ticket still being posted when the pull request closes is sent first and then deleted.

A Severino refusal or a missing answer is a warning naming the thread. A missing input or a history the token cannot read fails the job.

## Inputs

| Input | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `pr_number` | number | yes | — | Closed pull request whose ticket is deleted |
| `slack_channel` | string | yes | — | Channel the tickets were posted to: an ID, or a `#name` Hob-bot can see |
| `ticket_label` | string | no | `severino-ticket-sent` | Label severino-ticket adds once a ticket was sent; a pull request without it is skipped |
| `dry_run` | boolean | no | `false` | Find the tickets and print what would be deleted; post nothing |

## Secrets

| Secret | Required | Description |
|--------|----------|-------------|
| `HOB_BOT_SLACK_TOKEN` | yes | Hob-bot's token (`chat:write`, `channels:history`; `channels:read` for a `#name` channel). Severino ignores its own messages, so it cannot be Severino's token |
| `SLACK_BOT_SEVERINO` | yes | Slack user ID of Severino |

## Outputs

| Output | Description |
|--------|-------------|
| `deleted` | How many cards Severino confirmed deleted |

## Caller

```yaml
name: Severino Ticket Delete

on:
  pull_request_target:
    types: [closed]

permissions:
  contents: read

jobs:
  delete:
    if: >-
      !github.event.pull_request.merged
      && contains(github.event.pull_request.labels.*.name, 'severino-ticket-sent')
    permissions:
      contents: read
      pull-requests: read
    uses: LerianStudio/shared-workflows-public/.github/workflows/severino-ticket-delete.yml@tier-1
    with:
      pr_number: ${{ github.event.pull_request.number }}
      slack_channel: ${{ vars.SLACK_CHANNEL_DEVOPS }}
    secrets:
      HOB_BOT_SLACK_TOKEN: ${{ secrets.HOB_BOT_SLACK_TOKEN }}
      SLACK_BOT_SEVERINO: ${{ secrets.SLACK_BOT_SEVERINO }}
```

`pull_request_target` runs the caller from the base branch with the repository's secrets, and nothing from the pull request is checked out. No `branches` filter: a maintenance line's bump targets its own branch, not `main`, and the label check already keeps every other pull request out.

## Limitations

- **Reopened pull requests.** The card is deleted, but the pull request keeps `severino-ticket-sent`, so reopening it sends no new ticket. Remove the label to have one sent again.
- **History window.** The composite reads at most 50 pages of 200 messages since the pull request was opened. A ticket further back than that is not found, and the run ends with a notice.

## Testing

The workflow calls its composite at `@v1`, which does not contain it until it is released. Before release, a branch test must temporarily point the composite `uses:` at the branch and revert it to `@v1` before merging. With `dry_run: true` nothing is posted.
