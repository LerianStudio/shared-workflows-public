<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>severino-ticket</h1></td>
  </tr>
</table>

Asks Severino, the Slack bot that opens review tickets, to open one for a chart bump pull request that needs a human: a bump the classifier did not call routine, or one whose CI failed. It sends the ticket **once per pull request** and labels the pull request so auto-merge leaves it alone.

Used by [`chart-bump-automerge.yml`](../../../docs/chart-bump-automerge.md) (bump not routine) and [`chart-bump-merge.yml`](../../../docs/chart-bump-merge.md) (CI failed, or a bump left open too long), for chart bumps and for the bot's docs pull requests alike, and by [`helm-update-chart.yml`](../../../docs/helm-update-chart.md) for the PR a legacy patch opens on a maintenance line, when the caller passes a bot mention.

## Behavior

1. Reads the pull request. A pull request that is no longer open gets no ticket (`sent=false`).
2. A pull request already carrying `ticket-label` gets no second ticket (`sent=false`).
3. Adds `review-label`, the veto that keeps the pull request off auto-merge, before posting: a run that dies after Slack accepted still leaves the pull request vetoed. A failed label call fails the step: nothing is posted to Slack and `ticket-label` is not added, so a later run tries again.
4. Posts the mention to `slack-channel` with `chat.postMessage`. A refused message (`ok: false`) fails the step, and `ticket-label` is not added, so a later run tries again.
5. Adds `ticket-label` (dedupe across runs) once Slack accepted. A failed label call is a warning: the ticket was sent, but a later run may send another one.

Empty `slack-bot-token`, `bot-mention` or `slack-channel` fails the step outside a dry run.

### Concurrent senders

The `ticket-label` read in step 2 is the dedupe, and it is a read followed by a later write, not a lock: two runs that read the pull request before either adds the label both send. The callers narrow that window with a job-level concurrency group per pull request, `chart-bump-ticket-<repository>-<pr>` with `cancel-in-progress: false`, shared by chart-bump-automerge's `Notify Severino` and chart-bump-merge's sweep ticket jobs: the second one waits and then finds the label. GitHub keeps one running and one pending job per group, so a third sender cancels the one already pending; the one left still reads the label first, so at most one ticket goes out.

chart-bump-merge's `merge` job is not in that group (its concurrency is keyed by `head_sha`). A ticket it sends for a failed CI or a failed merge can still race a sweep ticket for the same pull request, and then both are sent. That is a known limitation; the label read is the only dedupe between them.

### Message format

Severino parses the text, so the format is a contract and must not change:

```
<@BOT> helm chart PR review | <pull request url> | Chart: <chart> | Reason: <reason>
```

- `<chart>` is the `chart` input; when it is empty, the second segment of the head branch, `update/<chart>/<ref>-<timestamp>`. For a docs pull request (`release/upgrade-doc-<chart>-v<version>`) that fallback is `upgrade-doc-<chart>-v<version>`; the callers pass the classifier's `chart` wherever they have it, and only the sweep's stale ticket relies on the fallback.
- `| Reason: ...` is left out when `reason` is empty.
- `|` separates Severino's fields, so in `reason` and `<chart>` every `|` becomes `/`, every newline a space, and the text is cut (300 characters for `reason`, 100 for `<chart>`).
- Slack reads `&`, `<` and `>` as markup (`<!channel>`, `<@U…>`, links), so in `reason` and `<chart>` they become `&amp;`, `&lt;` and `&gt;`, after the cut. The fixed `<@BOT>` mention and the pull request URL are sent as they are.

### Follow-up: label and review agent

With `classification` or `agent` set, the step keeps talking in the ticket's thread after the ticket went out, the way the [slack-issue-card](../slack-issue-card/README.md) composite does for an issue card:

```
@Severino helm chart PR review | <url> | Chart: lender | Reason: …                    ← the ticket
  ├─ Severino: ✅ MAP-1234 | PR: <url>                                                ← card-key
  ├─ @Severino label operational-excellence                                          ← only with classification
  ├─ Severino: MAP-1234 classificada como `operational-excellence`.
  └─ @Noro faça a revisão deste PR de chart `lender` de `LerianStudio/helm-internal` e passe ao agente do domínio: <url> (MAP-1234)   ← only with agent
```

The thread is addressed by the channel ID `chat.postMessage` returned, so `slack-channel` may be an ID or, for a public channel, a `#name`.

1. Polls the thread (`conversations.replies`, every 3 s, up to `wait-seconds`) until Severino confirms the card (only its `:white_check_mark: <url|KEY-n> | PR: …` answer counts, case-sensitively) and reads its display key from the confirmation link (`card-key` output): `MAP-n` on a Lerian Map channel, a Jira key on a Jira one.
2. With `classification`, replies `<@BOT> label <classification>` and waits for `classificada como <classification>`. Severino's helm review handler always creates the card as `operational-excellence` (`HELM_REVIEW_LABEL` in severino-bot), so for that label the reply only makes the classification explicit in the thread, as for issue cards; for any other label the reply is what changes it. Severino applies the label before it answers, so after a warning in this step the card may already carry the requested label: whoever finishes the thread by hand checks the card's current label. Only Severino's primary labels are accepted (`operational-excellence`, `security`, `reliability`, `performance-efficiency`, `cost-optimization`, `sustainability`); anything else fails the step before anything is posted.
3. With `agent` (a Slack user id, `U…`/`W…`), tags it last. No answer is awaited. The agent is normally Noro, which picks the domain agent by repository (Osvaldo for the helm repositories) and hands the card over; the agent must admit mentions from the bot of `slack-bot-token` (Helmilton).

The ticket and both labels are already in place by then, so nothing in the follow-up fails the step: a refused post, an unreadable thread (the token lacks `channels:history`, or `groups:history` in a private channel), a Severino refusal (`:warning:`, `❌`, `:error-win:`) or a wait past `wait-seconds` each end the follow-up with a warning that names the step and the thread's ts, so a person can finish there. Severino's text is never copied to the log. A rate-limited read only waits longer. A dry run prints the follow-up messages too, with `MAP-?` for the card key.

### Dry run

`dry-run: true` still reads the pull request and applies the open and dedupe rules, then prints the message it would send. It calls neither Slack nor the labels API, needs no Slack token, and outputs `sent=false`.

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `github-token` | Token with `pull-requests: write` and `issues: write` | Yes | — |
| `pr-number` | Pull request the ticket is about | Yes | — |
| `reason` | Why a human is needed; sanitized to one line, no `\|`, 300 characters, `&` `<` `>` escaped | No | `''` |
| `chart` | Chart the pull request bumps; empty falls back to the head branch's second segment | No | `''` |
| `slack-bot-token` | Slack bot token that posts the mention (`chat:write`; plus `channels:history`, or `groups:history` for a private channel, when `classification` or `agent` is set) | Yes | — |
| `bot-mention` | Slack user ID of Severino | Yes | — |
| `slack-channel` | Slack channel the mention goes to: an ID, or a `#name` for a public channel | Yes | — |
| `ticket-label` | Dedupe label, added once Slack accepted the ticket | No | `severino-ticket-sent` |
| `review-label` | Veto label, added before the ticket is posted; keeps the pull request off auto-merge | No | `needs-human-review` |
| `classification` | Severino label replied in the thread once the card is confirmed; empty sends none | No | `''` |
| `agent` | Slack user id (`U…`/`W…`) tagged last in the thread to review the pull request; empty tags nobody | No | `''` |
| `wait-seconds` | How long to wait for each Severino answer before giving up with a warning | No | `60` |
| `dry-run` | Print the message that would be sent; send nothing, add no label | No | `false` |

The repository is the running one (`github.repository`).

## Outputs

| Output | Description |
|--------|-------------|
| `sent` | Whether Slack accepted the ticket message (`true`/`false`) |
| `card-key` | Display key of the card Severino confirmed (`MAP-n` on a Lerian Map channel, a Jira key on a Jira one); empty without `classification` or `agent`, or when no confirmation came |

## Usage as composite step

```yaml
jobs:
  notify:
    name: Notify Severino
    runs-on: ${{ vars.GENERAL_RUNNERS || vars.FALLBACK_RUNNERS }}
    permissions:
      pull-requests: write
      issues: write
    steps:
      - name: Ticket the bump
        uses: LerianStudio/shared-workflows-public/src/notify/severino-ticket@tier-1
        with:
          github-token: ${{ github.token }}
          pr-number: ${{ github.event.pull_request.number }}
          reason: ${{ needs.classify.outputs.reason }}
          chart: ${{ needs.classify.outputs.chart }}
          slack-bot-token: ${{ secrets.SLACK_BOT_TOKEN_HELM }}
          bot-mention: ${{ secrets.SLACK_BOT_SEVERINO }}
          slack-channel: ${{ vars.SLACK_CHANNEL }}
```

## Required permissions

```yaml
permissions:
  pull-requests: write   # read the pull request
  issues: write          # add the labels
```

## Tests

`python3 src/notify/severino-ticket/test.py` drives `ticket.sh` with stub `gh` and `curl` on `PATH`, so nothing reaches GitHub or Slack. It pins the exact message bytes and covers: an open pull request sent once, with the veto label added before the Slack call and the dedupe label after it, an empty reason, an already labelled pull request, a closed or merged one, a dry run (no Slack call, no label, no token needed), sanitizing of `|`, newlines and length in `reason`, escaping of `&`, `<` and `>` in `reason` and the chart, the `chart` input over the branch name, a Slack refusal failing the step with only the veto label added, a failed veto label failing the step with no Slack call and no dedupe label, the missing-config error, and the follow-up: off by default, label then agent tag in the thread with the card key, each one alone, no confirmation, a Severino refusal stopping before the agent, a refused label or agent post named in the warning, a classification wait that times out or starts at the label post, a Jira display key, a zero-padded `wait-seconds`, a missing history scope, invalid `classification` or `agent` failing before anything is posted, and the dry run printing the follow-up.
