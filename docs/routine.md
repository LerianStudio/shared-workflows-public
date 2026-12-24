<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>routine</h1></td>
  </tr>
</table>

Reusable workflow that orchestrates standard repository maintenance routines: branch cleanup (stale and post-merge), stale PR/issue triage, label synchronization, workflow runs cleanup, the issue card (`issue-card`), which posts an issue to Slack as a task card through Severino, and the Dependabot card (`dependabot-card`, deprecated: use [`dependabot-card-sweep.yml`](dependabot-card-sweep.md)), which does the same for a pull request Dependabot opened. The issue card runs only when the caller names it in the `routine` input, and only for issues opened by members, owners and collaborators. The Dependabot card runs only when named, and only for a pull request opened by `dependabot[bot]`. `all` never includes either.

This is an aggregator — it does not contain logic itself, but dispatches to the underlying reusable workflows based on the caller event and the `routine` input. Use it as the single integration point in consumer repositories instead of wiring each routine workflow individually.

## What it does

| Job | Triggered when | Calls |
|---|---|---|
| `branch_cleanup_merged` | `pull_request` closed and merged | `branch-cleanup.yml` (merged mode, `dry_run: false`) |
| `branch_cleanup_stale` | `schedule` or dispatch with `routine: all\|branch-cleanup-stale` | `branch-cleanup.yml` (stale mode) |
| `stale_pr` | `schedule` or dispatch with `routine: all\|stale-pr` | `stale-pr.yml` |
| `stale_issue` | `schedule` or dispatch with `routine: all\|stale-issue` | `stale-issue.yml` |
| `labels_sync` | `push`, `schedule`, or dispatch with `routine: all\|labels-sync` | `labels-sync.yml` |
| `workflow_runs_cleanup` | `schedule` or dispatch with `routine: all\|workflow-runs-cleanup` | `workflow-runs-cleanup.yml` |
| `issue_card` | `routine: issue-card` only, never `all`; on the `issues` event, only for an author whose `author_association` is `MEMBER`, `OWNER` or `COLLABORATOR`, bots skipped | [`slack-issue-card`](../src/notify/slack-issue-card/README.md) composite |
| `issue_card_skipped` | `routine: issue-card` on the `issues` event for any other human author | Prints a `::notice::`; holds no token |
| `dependabot_card_prs` (deprecated) | Same gate as `dependabot_card` | Parses `pr_numbers` into the matrix; holds no token, no permissions, no checkout |
| `dependabot_card` (deprecated) | `routine: dependabot-card` only, never `all`; on a manual run, or on the `pull_request` event only for the `opened` action and when the author is `dependabot[bot]` | [`dependabot-card.yml`](dependabot-card.md), once per number |

The caller controls the triggers (schedule cron, push paths, pull_request types, workflow_dispatch inputs). `routine.yml` decides which jobs run based on `github.event_name` and the `routine` input.

## Inputs

| Input | Type | Required | Default | Description |
|---|---|:---:|---|---|
| `routine` | `string` | No | `all` | Routine to run: `all`, `branch-cleanup-stale`, `stale-pr`, `stale-issue`, `labels-sync`, `workflow-runs-cleanup`, `issue-card`, `dependabot-card` (the last two only when named; `all` never includes them; `dependabot-card` is deprecated, use [`dependabot-card-sweep.yml`](dependabot-card-sweep.md)) |
| `dry_run` | `boolean` | No | `false` | Preview changes without applying them |
| `merged_branch` | `string` | No | `""` | Branch to delete in merged-PR mode — typically `${{ github.head_ref }}` |
| `branch_stale_days` | `number` | No | `20` | Days without commits before a branch is stale |
| `pr_days_before_stale` | `number` | No | `20` | Days of PR inactivity before the stale label is applied |
| `pr_days_before_close` | `number` | No | `7` | Days after a PR is marked stale before it is closed |
| `pr_operations_per_run` | `number` | No | `60` | Maximum API operations per stale PR run (non-schedule events) |
| `pr_operations_per_run_schedule` | `number` | No | `420` | Maximum API operations per stale PR run on `schedule` |
| `issue_days_before_stale` | `number` | No | `30` | Days of issue inactivity before the stale label is applied |
| `issue_days_before_close` | `number` | No | `7` | Days after an issue is marked stale before it is closed |
| `workflow_runs_retention_days` | `number` | No | `45` | Delete workflow runs older than this many days |
| `protected_branches` | `string` | No | `main,master,develop,release-candidate,hotfix/*,tier-*` | Branch patterns the cleanup never deletes — full override |
| `extra_protected_branches` | `string` | No | `""` | Branch patterns appended to `protected_branches` (use this when you only want to add patterns) |
| `issue_number` | `string` | No | `""` | Issue the `issue-card` routine posts; empty reads the number from the caller's `issues` event |
| `issue_card_channel` | `string` | No | `""` | Slack channel the `issue-card` routine posts to: its name (`#channel`) or its id. Empty posts nothing |
| `issue_card_agent` | `string` | No | `""` | Agent the `issue-card` routine tags in the thread after Severino's last answer to triage and hand over the issue (e.g. the DevOps orchestrator `@noro`): its name (`@name`, needs `users:read`) or its Slack user id. Empty tags nobody |
| `pr_numbers` | `string` | No | `""` | Deprecated (use [`dependabot-card-sweep.yml`](dependabot-card-sweep.md)). Pull requests the `dependabot-card` routine posts: one or more numbers separated by commas and/or spaces, at most 20, each 1 to 9 digits and not 0, each posted in turn (one at a time, a failure does not stop the others). Ignored on a `pull_request` event, which uses its own number |
| `dependabot_card_channel` | `string` | No | `""` | Deprecated (use [`dependabot-card-sweep.yml`](dependabot-card-sweep.md)). Slack channel the `dependabot-card` routine posts to: its name (`#channel`) or its id. Empty posts nothing |
| `dependabot_card_agent` | `string` | No | `""` | Deprecated (use [`dependabot-card-sweep.yml`](dependabot-card-sweep.md)). Agent the `dependabot-card` routine tags in the thread to triage the pull request (e.g. `@noro`): its name (`@name`, needs `users:read`) or its Slack user id. Empty tags nobody |
| `dependabot_card_version_updates_branch` | `string` | No | `""` | Deprecated (use [`dependabot-card-sweep.yml`](dependabot-card-sweep.md)). Branch Dependabot version updates target (e.g. `develop`); a pull request with another base is a security update (priority `high`). Empty means one branch |

## Secrets

`MANAGE_TOKEN`, `HOB_BOT_SLACK_TOKEN` and `SLACK_BOT_SEVERINO` are declared in
the `workflow_call` contract, so a caller can pass them by name and nothing else:

```yaml
    secrets:
      MANAGE_TOKEN: ${{ secrets.MANAGE_TOKEN }}
      HOB_BOT_SLACK_TOKEN: ${{ secrets.HOB_BOT_SLACK_TOKEN }}   # issue-card and dependabot-card only
      SLACK_BOT_SEVERINO: ${{ secrets.SLACK_BOT_SEVERINO }}     # issue-card only
```

`secrets: inherit` still works, but it is not equivalent: inheritance hands this
workflow every secret available to the caller, whether or not the contract names
it, and from here that reaches the routines it calls. Passing `MANAGE_TOKEN` by
name is what keeps the rest of your secrets out. Omitting the secret entirely is
valid too — the routines then run on `GITHUB_TOKEN`.

| Secret | Required | Description |
|---|---|---|
| `GITHUB_TOKEN` | No | Auto-injected; covers branch cleanup, label sync, workflow runs cleanup |
| `MANAGE_TOKEN` | No | Preferred for stale PR/issue scans so the bot identity attributes the labels and comments. Falls back to `GITHUB_TOKEN` when absent. Only the stale routines receive it. |
| `HOB_BOT_SLACK_TOKEN` | No | Slack bot token (Hob-bot, an organization secret) the issue card and the Dependabot card post with. Only those jobs use it; without it they post nothing. A run Dependabot triggers needs it as a Dependabot secret. |
| `SLACK_BOT_SEVERINO` | No | Slack user id of Severino (an organization secret), the task bot the issue card talks to. Only the issue card's steps use it; without it the job prints a `::notice::` and posts nothing. |

## Permissions

```yaml
permissions:
  contents: write
  pull-requests: write
  issues: write
  actions: write
```

## Usage

### Standard caller — full routine setup

Drop this in any consumer repository as `.github/workflows/self-routine.yml`:

```yaml
name: Self — Repository Routines

on:
  schedule:
    - cron: "0 3 * * 1"
  pull_request:
    types: [closed]
  push:
    branches: [main]
    paths:
      - .github/labels.yml
  workflow_dispatch:
    inputs:
      routine:
        description: Routine to run
        type: choice
        options:
          - all
          - branch-cleanup-stale
          - stale-pr
          - stale-issue
          - labels-sync
          - workflow-runs-cleanup
        default: all
      dry_run:
        description: Preview changes without applying them
        type: boolean
        default: true

permissions:
  contents: write
  pull-requests: write
  issues: write
  actions: write

jobs:
  routine:
    uses: LerianStudio/shared-workflows-public/.github/workflows/routine.yml@tier-1
    with:
      routine: ${{ inputs.routine || 'all' }}
      dry_run: ${{ inputs.dry_run || false }}
      merged_branch: ${{ github.head_ref }}
    secrets:
      MANAGE_TOKEN: ${{ secrets.MANAGE_TOKEN }}
```

### Customizing thresholds

```yaml
jobs:
  routine:
    uses: LerianStudio/shared-workflows-public/.github/workflows/routine.yml@tier-1
    with:
      routine: all
      branch_stale_days: 45
      pr_days_before_stale: 30
      pr_days_before_close: 14
      issue_days_before_stale: 60
      workflow_runs_retention_days: 90
      merged_branch: ${{ github.head_ref }}
    secrets:
      MANAGE_TOKEN: ${{ secrets.MANAGE_TOKEN }}
```

### Adding extra protected branches

Use `extra_protected_branches` when you only want to add patterns to the default and keep the rest:

```yaml
jobs:
  routine:
    uses: LerianStudio/shared-workflows-public/.github/workflows/routine.yml@tier-1
    with:
      extra_protected_branches: "develop-*,feature-stable"
      merged_branch: ${{ github.head_ref }}
    secrets:
      MANAGE_TOKEN: ${{ secrets.MANAGE_TOKEN }}
```

Use `protected_branches` to fully override the default (not recommended unless you really need to drop one of the standard patterns):

```yaml
jobs:
  routine:
    uses: LerianStudio/shared-workflows-public/.github/workflows/routine.yml@tier-1
    with:
      protected_branches: "main,trunk,prod-*"
      merged_branch: ${{ github.head_ref }}
    secrets:
      MANAGE_TOKEN: ${{ secrets.MANAGE_TOKEN }}
```

### Testing on a feature branch

```yaml
jobs:
  routine:
    uses: LerianStudio/shared-workflows-public/.github/workflows/routine.yml@<pr-branch>
    with:
      routine: all
      dry_run: true
      merged_branch: ${{ github.head_ref }}
    secrets:
      MANAGE_TOKEN: ${{ secrets.MANAGE_TOKEN }}
```

## Issue card

The `issue_card` job posts an issue to Slack through the [`slack-issue-card`](../src/notify/slack-issue-card/README.md) composite, which opens a task card with Severino from the priority and classification in the issue form. It runs only when the caller passes `routine: issue-card`, never as part of `all`, so a schedule or a push never posts a card. It reads the issue (number from `issue_number` or from the event) with the run's token, under `contents: read` and `issues: read` only, and one issue's cards never run in parallel. Its `timeout-minutes` is 15, which covers the composite's worst case (up to 120 s of rate limits for each of the `#channel` and `@agent` lookups, three 60 s waits for Severino and the 30 s HTTP timeouts), so the job is not cancelled before it prints the root `message-ts`. Without `HOB_BOT_SLACK_TOKEN`, `SLACK_BOT_SEVERINO` or `issue_card_channel` it prints a `::notice::` and succeeds; with `dry_run: true` it prints the priority, classification and messages (the author replaced by a placeholder) and posts nothing.

### Author gate

In a public repository anyone on GitHub can open an issue, and the `issues` event runs with the caller's secrets. So a card is posted only when the issue's `author_association` is `MEMBER` or `OWNER` (of the organization) or `COLLABORATOR` (of the repository):

- **On the `issues` event** the gate is the `issue_card` job's `if:`, together with the bot check: for any other author the job never starts, so the Slack token never reaches a runner. The `issue_card_skipped` job, which holds no token, prints a `::notice::` naming the association, and the run succeeds.
- **On a manual run** (or any event other than `issues`), the resolve step reads the issue through the API and applies the same rule to its `author_association`. Any other value ends the step with a `::notice::` and success, and the card step is skipped. A dry run is gated the same way.

`CONTRIBUTOR`, `FIRST_TIME_CONTRIBUTOR`, `FIRST_TIMER`, `MANNEQUIN` and `NONE` post nothing. GitHub may report an organization member whose membership is private as `CONTRIBUTOR` or `NONE`; such a person makes the membership public, or is added to the repository as a collaborator, to get cards. The gate is not configurable. In a private repository only people with access can open an issue, so it rarely changes anything there.

The issue title, body and author are text someone else chose, and the run log prints every step's inputs and env. So they never cross a step boundary: the resolve step saves the issue to a JSON file under `RUNNER_TEMP` and hands the composite only that path and the number (its `issue-file` input), and a dry run shows a placeholder instead of the author. The log therefore carries neither the author's login nor the body, or anything pasted into it. Nothing of the issue reaches `run:`, and the issue number is validated before use. The tests in [`src/notify/slack-issue-card/test.py`](../src/notify/slack-issue-card/test.py) check the job's `if:` and run the resolve step against a fake `gh` for each association.

### Message and agent

The root message is two lines of Slack mrkdwn: `<@SEVERINO> <title> <<issue url>|#<number>>`, then `Opened by <https://github.com/<author>|<author>>`. Slack shows them as the title followed by a `#<number>` link to the issue, and `Opened by <author>` linked to the author's GitHub page (a bot's app page for a bot; plain text for a login it cannot link). Only the title is cut at 200 characters, never the link. With `issue_card_agent`, after Severino's last answer (the label confirmation, or the card creation when the issue has no classification) Hob-bot tags the agent in the thread, in Portuguese: ``@<agent> faça a triagem desta issue de `<owner/repo>` e passe ao agente do domínio: <issue url> (<MAP-n>)``, with the card key Severino returned (no parenthesis when it is missing), and awaits nothing. A `@name` is resolved to the user id before the root is posted, so an unknown name fails with nothing posted. Callers pass a variable, `HOB_BOT_ISSUE_CARD_AGENT` by convention, normally `@noro`: Noro, the DevOps orchestrator, triages the issue and hands the card to the domain agent it picks by repository. A repository variable overrides an organization variable of the same name, so a repository can still name its agent directly.

### Calling it

This repository runs it on `issues: opened` from `self-routine.yml`, posting for real, and on a manual run (`routine: issue-card`, `issue_number`, `dry_run` defaulting to `true`). Another repository can call the same routine with its own channel variable and the organization secrets:

```yaml
on:
  issues:
    types: [opened]

# The issue card itself reads only; the block is routine.yml's, whose other
# jobs GitHub checks against the caller's grant even when they are skipped.
permissions:
  contents: write
  pull-requests: write
  issues: write
  actions: write

jobs:
  issue-card:
    uses: LerianStudio/shared-workflows-public/.github/workflows/routine.yml@tier-1
    with:
      routine: issue-card
      issue_card_channel: ${{ vars.MY_TEAM_ISSUE_CARD_CHANNEL }}   # "#my-team" or a channel id
      issue_card_agent: ${{ vars.HOB_BOT_ISSUE_CARD_AGENT }}       # "@noro" or a user id; empty tags nobody
    secrets:
      HOB_BOT_SLACK_TOKEN: ${{ secrets.HOB_BOT_SLACK_TOKEN }}
      SLACK_BOT_SEVERINO: ${{ secrets.SLACK_BOT_SEVERINO }}
```

The Hob-bot app must be a member of the channel, and so must Severino. A channel given by name needs the `channels:read` and `groups:read` scopes; an agent given by name needs `users:read`. The agent, a Slack app, must accept mentions from other bots.

The routine calls the composite at `@v1`, which does not contain it until it is released. Before release, a branch test must temporarily point that `uses:` at the branch, and revert it to `@v1` before merging.

## Dependabot card

> **Deprecated.** The `dependabot-card` routine still posts one card per pull request through [`dependabot-card.yml`](dependabot-card.md), with its behaviour unchanged. New callers call [`dependabot-card-sweep.yml`](dependabot-card-sweep.md) on a schedule from the default branch: one card per repository, and no Dependabot secret.

The `dependabot_card` job calls [`dependabot-card.yml`](dependabot-card.md), which opens a Severino task card for a pull request Dependabot opened and tags the triage agent. It is off by default: it runs only when the caller passes `routine: dependabot-card`, never as part of `all`, and only on a manual run or on a `pull_request` `opened` event whose author is `dependabot[bot]`. Only `opened` posts a card, so a caller that maps other `pull_request` types does not repost. For any other action or author the job never starts, so the Slack token never reaches a runner. The card job holds `contents: read` and `pull-requests: read`, checks out nothing, runs nothing from the pull request, and receives only `HOB_BOT_SLACK_TOKEN`, by name. Without that secret or `dependabot_card_channel` it posts nothing. A prep job, `dependabot_card_prs`, parses `pr_numbers` first (no permissions, no checkout, no secret): digits only, each at most 9 digits and greater than 0, at most 20 numbers, otherwise one error before any Slack call.

To turn it on, name the routine from the caller for `pull_request: opened`, pass `dependabot_card_channel` and `dependabot_card_agent`, and give the repository the Dependabot secret `HOB_BOT_SLACK_TOKEN`: the full steps, with a caller, are in [Turning it on](dependabot-card.md#turning-it-on). Calling `dependabot-card.yml` directly keeps working.

## Notes

- The `pull_request` trigger must include `types: [closed]`, and `opened` for a consumer that maps the dependabot-card routine to it (this repository's `self-routine.yml` no longer offers the routine, and this repository runs the Dependabot card from `self-dependabot-card.yml`). The merged-branch job filters for `github.event.pull_request.merged == true` internally.
- The `push` trigger is intended for `branches: [main]` with `paths: [.github/labels.yml]`. Pushes to other branches do not trigger label sync.
- Sub-workflows are referenced by major-version tag (`@v1`) so patch and minor updates flow automatically. To freeze, fork the entrypoint and pin to a specific `@vX.Y.Z`.
