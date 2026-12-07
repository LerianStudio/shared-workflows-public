<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>slack-notify</h1></td>
  </tr>
</table>

Composite action that sends a workflow status notification to Slack with rich formatting. Includes repo name, workflow name, failed jobs, author, branch, commit, and a link to the workflow run. Gracefully skips if the webhook URL is empty.

The message is posted straight to the webhook with `curl`, with no third-party action or container image. The payload is the one `rtCamp/action-slack-notify` (v2.3.3, the version this action pinned) built with `MSG_MINIMAL=true`: the actor as author, one field titled with the repository and holding the message, and `Workflow: <name>` in the footer. The channel therefore shows the same message as before. rtCamp's `rtBot` username and icon are not sent; a webhook created by a Slack app ignores both anyway. The webhook URL is trimmed of the same Unicode white space Go's `strings.TrimSpace` removed in rtCamp (non-breaking spaces included), and reaches `curl` on stdin, never on its command line. A message Slack refuses fails the step with `::error` and `sent=false`, as rtCamp did. The request is now bounded (10 s to connect, 30 s in all), which rtCamp's sender was not: a webhook that does not answer in time fails the step the same way. A 200 whose body is cut off still counts as posted.

**Runner prerequisites:** `bash`, `jq` and `curl` on the runner host. GitHub-hosted Ubuntu and Blacksmith images ship all three; a custom runner image must provide them, since rtCamp brought its own in a container image.

## Inputs

| Input | Description | Required | Default |
|---|---|:---:|---|
| `webhook-url` | Slack webhook URL for notifications | Yes | — |
| `status` | Workflow status (`success`, `failure`, `cancelled`) | Yes | — |
| `workflow-name` | Name of the calling workflow | Yes | — |
| `failed-jobs` | Comma-separated list of failed job names | No | `''` |
| `custom-message` | Optional custom message to include | No | `''` |

## Outputs

| Output | Description |
|---|---|
| `sent` | Whether Slack accepted the message (`true`/`false`) |

## Usage

### As a composite step (notification job)

```yaml
jobs:
  build:
    runs-on: ${{ vars.GENERAL_RUNNERS || vars.FALLBACK_RUNNERS }}
    steps:
      - name: Build
        run: make build

  notify:
    needs: build
    if: always()
    runs-on: ${{ vars.GENERAL_RUNNERS || vars.FALLBACK_RUNNERS }}
    steps:
      - name: Slack Notification
        uses: LerianStudio/shared-workflows-public/src/notify/slack-notify@v1.x.x
        with:
          webhook-url: ${{ secrets.SLACK_WEBHOOK_URL }}
          status: ${{ needs.build.result }}
          workflow-name: 'Build'
          failed-jobs: ${{ needs.build.result == 'failure' && 'Build' || '' }}
```

### Production usage

```yaml
- uses: LerianStudio/shared-workflows-public/src/notify/slack-notify@v1.0.0
  with:
    webhook-url: ${{ secrets.SLACK_WEBHOOK_URL }}
    status: ${{ needs.build.result }}
    workflow-name: 'My Workflow'
```

### Multi-line custom message

`custom-message`, `failed-jobs` and `workflow-name` are sent as literal text: backslash sequences such as `\n` are not expanded. For a line break, put a real one in the value, for example with a YAML block scalar:

```yaml
    custom-message: |
      Deployed to staging.
      Smoke tests pending.
```

## Permissions required

No special permissions required — notification is sent via webhook.
