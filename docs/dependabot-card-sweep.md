<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>dependabot-card-sweep</h1></td>
  </tr>
</table>

Reusable workflow that runs one sweep of the Dependabot repository card: a single Slack thread per repository, kept in step with the repository's open Dependabot pull requests. Hob-bot opens the card through Severino, lists the ready pull requests, hands them to the triage agent in batches, adds a line when a pull request is merged, closed or reopened, and asks Severino to close the card when none is left. The [`dependabot-repo-card`](../src/notify/dependabot-repo-card/README.md) composite does the work; its README has the step by step.

It replaces [`dependabot-card.yml`](dependabot-card.md), which is deprecated. The `dependabot-card` routine of [`routine.yml`](routine.md#dependabot-card), which calls that workflow, is deprecated too.

It sweeps only from the default branch, with an Actions secret. No run Dependabot triggers holds the token, so no Dependabot copy of it is needed.

## What it does

| Step | What |
|------|------|
| Event and ref | Goes on only on a `schedule`, or on a `push` or a manual run (`workflow_dispatch`) whose ref is the default branch of the caller's repository. Anything else prints one `::notice::` and ends. It screens mistakes; it is not a security boundary |
| Configuration | Checked in this order. An empty `channel`: a `::notice::` naming `HOB_BOT_DEPENDABOT_CARD_CHANNEL`, and nothing is swept (the feature is off), a dry run included. A token that is not available: a `::warning::`, and nothing is swept, a dry run included, because the dry run reads Slack. An empty `agent`: a `::error::` and the run fails, in both modes. An empty `reviewer` or `alert`: on a dry run one `::notice::` per missing variable and the run goes on, without retries and the watchdog or without alerts; on a real run one `::error::` per missing variable and the run fails after all the checks. A message names the variable, never a value. A dry run that passes prints one `::notice::` saying nothing is posted; a real run that passes prints nothing |
| Sweep | Runs the composite at `@v1` with the run's `GITHUB_TOKEN` (read only). The run ends with exit code 1 when a card stopped; the next sweep resumes it |

## Inputs

| Input | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `channel` | `string` | No | `''` | Slack channel of the card: its id (`C...`, preferred: avoids a lookup on every sweep) or its `#name`. Empty ends with a notice and sweeps nothing |
| `agent` | `string` | No | `''` | Triage agent tagged for every batch of pull requests (Noro): its user id (`U...`, preferred: avoids a lookup on every sweep) or its `@name`. Empty fails the run |
| `reviewer` | `string` | No | `''` | Reviewer agent (Sarah): its user id or `@name`. Its `Resultado:` messages count as progress for retries and the watchdog. Empty: a dry run goes on without them, a real run fails |
| `alert` | `string` | No | `''` | Slack user group mentioned by alerts, without the `<!subteam^>` wrapper: its id (`S...`, preferred: it skips a `usergroups.list` lookup on every sweep) or its `@handle`, matched by exact handle (needs the `usergroups:read` scope). Empty: a dry run goes on without alerts, a real run fails |
| `version_updates_branch` | `string` | No | `''` | Branch Dependabot version updates target (e.g. `develop`); a pull request with another base is a security update (priority `high`). Empty: the repository has one branch |
| `classification` | `string` | No | `security` | Label sent to Severino for every card; must not be empty |
| `batch_max` | `number` | No | `5` | Most pull requests in one hand-off to the agent (1 to 20) |
| `quiet_minutes` | `number` | No | `20` | Minutes without a new Dependabot pull request before the unplaced ones are ready, and after the last close before the card ends (0 to 1440). `0` does not wait: use it on a `push` run, when no later run is near |
| `busy_hours` | `number` | No | `2` | Hours a hand-off keeps the card busy before a retry (1 to 72) |
| `closed_lookback_hours` | `number` | No | `72` | How far back closed Dependabot pull requests are read (1 to 720) |
| `history_days` | `number` | No | `90` | Days of channel history in which legacy cards and re-adoption are read (1 to 365) |
| `only_prs` | `string` | No | `''` | Test runs: comma-separated pull request numbers (`142`, `121,142`; up to 20, digits only). Only these unplaced pull requests may open or join a card in this run. Empty: every ready pull request. Anything else fails the run |
| `dry_run` | `boolean` | No | `false` | Read GitHub and Slack and print the planned actions (types and pull request numbers only); post nothing |

### Test runs

Set `channel` to a test channel and `only_prs` to the pull requests to test. In that run:

- Only the listed pull requests may open or join a card. A listed one becomes ready exactly when it would without the input: after the quiet window or the cap, or at once when its priority is high or urgent.
- Existing cards work as always: members, merged and closed lines, tags, retries, the watchdog and the end.
- A listed number that is not an open Dependabot pull request gets a notice. One that is already on a card in the channel opens or joins nothing, and the log says so.

For the test card this means:

- Its `done` or `delete` waits, like any newest card's, until no unplaced pull request is open. While a pull request left out is open, end the test card by hand.
- Every run in the test channel needs the same `only_prs` and `channel`. A run without the input puts the other ready pull requests on the test card and hands them to the agent.

In the real channel, the pull requests left out open or join a card on the next sweep without the input.

A schedule or a push runs without either input. In the real channel, `only_prs` therefore holds only until the next of those runs. A sweep reads only its own channel, so that run also puts the pull requests tested in a test channel on the real channel's card and hands them to the agent again. To keep them out during a test, disable the caller's workflow and enable it again afterwards.

Severino's Slack user id is the composite default `U09L0EGCAGJ` and is not an input.

To switch `alert` from the group id to its `@handle`, first add `usergroups:read` to Hob-bot and reinstall the app, then change `HOB_BOT_DEPENDABOT_CARD_ALERT`. Without the scope every sweep fails in the Slack setup, idle ones included. A `dry_run` resolves the handle too, so run one after the change.

## Outputs

| Output | Description |
|--------|-------------|
| `acted` | `'true'` when the sweep posted at least one message; `'false'` on a dry run, with nothing to do, or when the configuration check stopped the run |

## Secrets

| Secret | Required | Description |
|--------|----------|-------------|
| `HOB_BOT_SLACK_TOKEN` | No | Hob-bot token. An Actions secret, never a Dependabot secret. The scopes are in [Slack app](../src/notify/dependabot-repo-card/README.md#slack-app). Without it the run ends with a `::warning::` and nothing is swept |

Hob-bot and Severino must be members of the channel.

## Permissions

```yaml
permissions:
  contents: read        # the head commit message, for the priority
  pull-requests: read
  issues: read          # comments and events of a closed pull request
```

Nothing is written to GitHub.

## Turning it on

| Variable | Input | Meaning | Dry run | Real run |
|----------|-------|---------|---------|----------|
| `HOB_BOT_DEPENDABOT_CARD_CHANNEL` | `channel` | The card's channel, id or `#name` | Empty: a `::notice::`, nothing is swept | Same |
| `HOB_BOT_DEPENDABOT_CARD_AGENT` | `agent` | The triage agent, id or `@name` | Empty: the run fails | Same |
| `HOB_BOT_DEPENDABOT_CARD_REVIEWER` | `reviewer` | The reviewer agent, id or `@name` | Empty: a `::notice::`, the run goes on | Empty: the run fails |
| `HOB_BOT_DEPENDABOT_CARD_ALERT` | `alert` | The user group alerts mention: its id (`S...`) or its `@handle` | Empty: a `::notice::`, the run goes on | Empty: the run fails |

A repository variable overrides an organization one of the same name. The Actions secret `HOB_BOT_SLACK_TOKEN` is passed by name. A caller:

```yaml
name: Dependabot Card Sweep

on:
  workflow_dispatch:
    inputs:
      dry_run:
        description: Print the planned actions instead of posting
        type: boolean
        default: true
  # once a dry run and a real run look right:
  # push:
  #   branches: [main]       # the default branch: a merged pull request
  # schedule:
  #   - cron: "7 14 * * 1"   # after Dependabot opens its weekly pull requests

permissions:
  contents: read

jobs:
  sweep:
    # a schedule, or a push or a manual run from the default branch
    if: github.event_name == 'schedule' || github.ref == format('refs/heads/{0}', github.event.repository.default_branch)
    permissions:
      contents: read
      pull-requests: read
      issues: read
    uses: LerianStudio/shared-workflows-public/.github/workflows/dependabot-card-sweep.yml@tier-1
    with:
      channel: ${{ vars.HOB_BOT_DEPENDABOT_CARD_CHANNEL }}     # a channel id, or "#name"
      agent: ${{ vars.HOB_BOT_DEPENDABOT_CARD_AGENT }}         # a user id, or "@name"
      reviewer: ${{ vars.HOB_BOT_DEPENDABOT_CARD_REVIEWER }}   # a user id, or "@name"
      alert: ${{ vars.HOB_BOT_DEPENDABOT_CARD_ALERT }}         # a user group id (S...), or "@handle"
      # version_updates_branch: develop   # when version updates target develop and security updates the default branch
      quiet_minutes: ${{ fromJSON(github.event_name == 'push' && '0' || '20') }}   # a push run does not wait
      closed_lookback_hours: 192   # a week and a day, for the Monday schedule
      dry_run: ${{ inputs.dry_run || false }}
    secrets:
      HOB_BOT_SLACK_TOKEN: ${{ secrets.HOB_BOT_SLACK_TOKEN }}   # an Actions secret
```

Go in this order: a dry run from the default branch first, then a real run, then the push and the schedule.

The sweep acts only when it runs: retries after `busy_hours`, the watchdog, the next batch and the end of a card nobody owns wait for the next run. With the triggers above, a pull request that opens, reopens, closes without a merge or merges into another branch (`develop`) starts no run, so it waits for the next push to the default branch or Monday, a midweek security update included. Use a more frequent schedule if those must be quick. Keep `closed_lookback_hours` longer than the longest gap between runs.

Do not trigger it on `pull_request` or `pull_request_target`. Do not set a workflow-level concurrency group named `dependabot-card-<owner/repo>` (the value of `${{ github.repository }}`) in the caller: the job holds that group, and an equal one in the caller deadlocks.

## In this repository

[`self-dependabot-card.yml`](../.github/workflows/self-dependabot-card.yml) calls it by local path, so a run uses the default branch's copy of the workflow. The composite comes from `@v1`, so a new composite input takes effect only after the release moves `v1`: dry-run a test first and check that the log has `only-prs: #N` before the real run. It runs on every push to `main`, without the quiet window, and on Mondays at 14:07 UTC, after Dependabot's weekly check; both are real runs with the defaults below, except that they post and read pull requests closed in the last 192 hours. A manual run is a dry run unless `dry_run=false`, and a dispatch from another branch skips the job. To stop the sweep, disable the workflow: `gh workflow disable self-dependabot-card.yml`.

| Input | Default | Description |
|-------|---------|-------------|
| `dry_run` | `true` | Read and print the planned actions instead of posting |
| `closed_lookback_hours` | `72` | How far back closed Dependabot pull requests are read |
| `channel` | `''` | Slack channel for one run only; empty uses the variable `HOB_BOT_DEPENDABOT_CARD_CHANNEL` |
| `only_prs` | `''` | Test runs, this run only: comma-separated pull request numbers (up to 20); only these may open or join a card (see [Test runs](#test-runs)). Empty: every ready pull request |

```bash
gh workflow run self-dependabot-card.yml --ref main -f dry_run=true
gh workflow run self-dependabot-card.yml --ref main -f dry_run=true -f channel=<id> -f only_prs=142
```

It passes the four variables, `version_updates_branch: ""` (this repository has only `main`) and the secret by name.

## Moving from dependabot-card.yml or the routine

[`dependabot-card.yml`](dependabot-card.md) and the `dependabot-card` routine of [`routine.yml`](routine.md#dependabot-card) are deprecated and unchanged: they keep posting one card per pull request. To move, call this workflow directly, on a schedule and from the default branch, as in [Turning it on](#turning-it-on), and drop the Dependabot copy of `HOB_BOT_SLACK_TOKEN` once no caller relies on it.

## Testing a change

- Before the release, a caller repository pins `@<pr-branch>` and dispatches on its own default branch with `dry_run: true`. The composite stays at `@v1`, which already holds it.
- To test a composite change, point the composite `uses:` at the branch temporarily and revert it to `@v1` before merging.
- The static tests are in [`src/notify/slack-issue-card/test.py`](../src/notify/slack-issue-card/test.py).

## Security

- **Token placement:** an Actions secret only. The sweep step runs only after the event and ref check, on a schedule, or on a default-branch push or dispatch. A caller's job may start on another branch (a caller with no `if:`) and then ends with a notice; the job `if:` of [`self-dependabot-card.yml`](../.github/workflows/self-dependabot-card.yml) stops it earlier. There is no `pull_request` path. `self-routine.yml` passes no secret to a run on a `dependabot/` branch.
- **Code next to the token:** no checkout, no install, no third-party action. The only `uses:` is the composite at `@v1`.
- **Read-only GitHub permissions.** Nothing is written to GitHub, so no event chain starts from a run.
- **Every value reaches a script through `env:`.**
- **Public log:** only actions, pull request numbers and counts. The configuration check names variables, never values.
- **One sweep at a time per repository:** the group is `dependabot-card-${{ github.repository }}`, shared by every caller, with `cancel-in-progress: false` and `queue: max`, so a waiting push run is never replaced by a dry run.
- **The event and ref check screens mistakes:** anyone who can push a branch can edit a caller there.
