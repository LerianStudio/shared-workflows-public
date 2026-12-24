<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>dependabot-card</h1></td>
  </tr>
</table>

> **Deprecated.** Use [`dependabot-card-sweep.yml`](dependabot-card-sweep.md): one card per repository, kept up to date by a sweep that runs from the default branch with an Actions secret. The `dependabot-card` routine of [`routine.yml`](routine.md#dependabot-card), which calls this workflow, is deprecated too. The contract and the behaviour stay unchanged for existing callers.

Reusable workflow that opens a Severino task card for a pull request Dependabot opened, and tags the agent that triages it. It is the Dependabot counterpart of the `issue-card` routine: the same card, the same conversation with Severino, run by the [`slack-issue-card`](../src/notify/slack-issue-card/README.md) composite with `kind: dependabot-pr`.

A bump pull request carries code someone else wrote, and its body, release notes and commit message are text someone else chose. The workflow never checks out, installs, builds or runs any of it, and never reads the body. See [Security](#security).

Existing callers call it directly or through the deprecated `dependabot-card` routine of [`routine.yml`](routine.md#dependabot-card), which is off by default: it runs only when the caller names it, and it posts only when the Dependabot secret and the channel variable exist. New setups use [`dependabot-card-sweep.yml`](dependabot-card-sweep.md) instead. See [Turning it on](#turning-it-on) for the deprecated path. The workflow stays callable directly, see [Calling it directly](#calling-it-directly).

## What it does

| Step | What |
|------|------|
| Configuration check | An empty `channel` ends with a `::notice::` and posts nothing. A missing `HOB_BOT_SLACK_TOKEN` (a real run) ends with a `::warning::` that points to `dependabot-card-sweep.yml`, and posts nothing. A dry run needs no token |
| Resolve the pull request | Reads the pull request from the API with the run's `GITHUB_TOKEN`, never from event text. `pr_number` must match `^[0-9]+$`. The pull request must be open, its author must be `dependabot[bot]` (id `49699333`, type `Bot`), and its head and base repository must both be `github.repository`; otherwise a `::notice::` and nothing is posted. A `pr_number` that is not a number, or that is not a pull request, is a caller error and fails the job |
| Card file | Writes `$RUNNER_TEMP/dependabot-card-<n>.json` with only `title`, `html_url`, `number` and `user.login`. The body is not in it |
| Priority | See [Priority](#priority) |
| Card | Runs the composite: root message, priority, `Tarefa criada`, label, agent tag |

The card is the one an issue gets: `<@SEVERINO> <title> <<url>|PR #<n>>` and `Opened by <dependabot[bot], linked to its app page>`, then Severino asks for the priority and creates `MAP-n`, then the classification label is applied, then the agent is tagged in the thread, in Portuguese:

``@<agent> faça a triagem deste PR do Dependabot de `<owner/repo>` e passe ao agente do domínio: <pull request url> (<MAP-n>)``

## Priority

Only fixed facts, in this order:

1. The `priority` input, when set (`low`, `medium`, `high`, `urgent`; anything else fails the step).
2. `high`, when `version_updates_branch` is set and the pull request base is a different branch: Dependabot version updates target that branch, security updates target the default one, so the pull request is a security update.
3. The update type of the head commit's **last** `updated-dependencies` block: `major` is `medium`, `minor` and `patch` are `low`. Every `- dependency-name:` record of the block must carry an update type that matches `version-update:semver-(major|minor|patch)` exactly, and the block must be closed by its `...` line. No block, an unclosed block, a record with no update type (a digest-only update in a group), an unknown or odd type, or a major one means `medium`.

The commit message contains the upstream release notes, so only the trailing block counts (a block quoted in the notes is replaced by the later, real one), and nothing from the message is printed: the log shows `Priority: <low|medium|high|urgent> (input|security update|update type)` and no more.

## Inputs

| Input | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `pr_number` | `string` | Yes | — | Number of the Dependabot pull request |
| `channel` | `string` | No | `''` | Slack channel, by name (`#channel`, needs `channels:read` and `groups:read`) or id. Empty posts nothing |
| `agent` | `string` | No | `''` | Agent tagged in the thread, by name (`@name`, needs `users:read`) or Slack user id. Empty tags nobody |
| `classification` | `string` | No | `security` | Classification label of the card, one of Severino's. Empty leaves `needs-classification` |
| `priority` | `string` | No | `''` | `low`, `medium`, `high` or `urgent`. Empty computes it, see [Priority](#priority) |
| `version_updates_branch` | `string` | No | `''` | Branch Dependabot version updates target. When set and the pull request base differs, the pull request is a security update (`high`) |
| `dry_run` | `boolean` | No | `false` | Print the resolved values and the messages (the author replaced by a placeholder) instead of posting |

## Outputs

| Output | Description |
|--------|-------------|
| `card_posted` | `'true'` when the card's root message was posted, `'false'` when nothing was posted (no channel, no token, not a Dependabot pull request, or a dry run) |

## Secrets

| Secret | Required | Description |
|--------|----------|-------------|
| `HOB_BOT_SLACK_TOKEN` | No | Hob-bot token: `chat:write`, `channels:history`, `groups:history`; `channels:read` and `groups:read` for a `#channel`; `users:read` for an `@agent`. Without it, a real run ends with a `::warning::` and posts nothing |

Severino's Slack user id is the composite's default for this kind, so no `SLACK_BOT_SEVERINO` secret is needed.

**A run triggered by Dependabot sees only Dependabot secrets**, not the repository's Actions secrets. `HOB_BOT_SLACK_TOKEN` must therefore exist as a **Dependabot secret** (an organization Dependabot secret reaches every repository it is shared with). Variables (`vars.*`) resolve in those runs as usual.

[`dependabot-card-sweep.yml`](dependabot-card-sweep.md) runs from the default branch with the Actions secret and needs no Dependabot copy of the token.

**What sharing that secret exposes.** Once it is shared, every run Dependabot triggers in a selected repository can receive it, and the token can post as Hob-bot and read the history of every channel Hob-bot is in. It is safe only while no job that runs bumped code can reach it. So:

- Share the organization Dependabot secret with **selected repositories**, only the ones that turn on the `dependabot-card` routine or call `dependabot-card.yml`. Never with all repositories.
- A job that receives `HOB_BOT_SLACK_TOKEN` on an event Dependabot triggers must not check out, install, build or run PR code, and must call no third-party action. The card job is such a job. [`self-routine.yml`](../.github/workflows/self-routine.yml) gives no Dependabot-triggered run that token: it has no `pull_request: opened` trigger, and on `pull_request` it skips Dependabot pull requests and passes no secret (each is passed as `github.event_name != 'pull_request' && !startsWith(github.head_ref || github.ref_name, 'dependabot/') && secrets.X || ''`), because a `pull_request` run uses the pull request's own copies of `self-routine.yml` and `routine.yml`. No job there checks out, installs, builds or runs PR code. The issue-card job, the only one there that uses the token, runs only when `routine` is `issue-card`, which `self-routine.yml` sets only on `issues` and on a manual run.
- No CI job that checks out, installs or builds a pull request may reference it, by name or through `secrets: inherit` into a workflow that maps it.

## Permissions

```yaml
permissions:
  contents: read
  pull-requests: read
```

The job reads the pull request and the head commit with the run's token and writes nothing to GitHub.

## Turning it on

> **Deprecated.** New callers use [`dependabot-card-sweep.yml`](dependabot-card-sweep.md#turning-it-on); this section stays for existing callers of the routine.

The routine is off by default: a caller that does not name it never runs it, and `routine: all` never includes it. To turn it on in a repository:

1. Name the routine from the caller and map the Dependabot pull-request-opened event to it. The caller of [`routine.yml`](routine.md) sets `routine: dependabot-card` for `pull_request: opened` (a consumer repository's choice; [`self-routine.yml`](../.github/workflows/self-routine.yml) here no longer offers the routine) and passes the channel, the agent and, when version updates target another branch, `dependabot_card_version_updates_branch`.
2. Provide the secret `HOB_BOT_SLACK_TOKEN` as a **Dependabot secret** and pass it by name to `routine.yml`.
3. Set the variables `HOB_BOT_DEPENDABOT_CARD_CHANNEL` (the channel, `#name` or id) and, optionally, `HOB_BOT_DEPENDABOT_CARD_AGENT` (`@name` or user id), and pass them as `dependabot_card_channel` and `dependabot_card_agent`.

Without the secret or the channel the routine posts nothing: it ends with a `::warning::` or a `::notice::`. The job runs only on a manual run or on a `pull_request` `opened` event whose author is `dependabot[bot]`; only `opened` posts a card, so mapping other `pull_request` types does not repost, and a pull request opened by anyone else starts no job, so the token never reaches a runner.

```yaml
on:
  pull_request:
    types: [opened, closed]

# The card job itself only reads; this block is routine.yml's, whose other jobs
# GitHub checks against the caller's grant even when they are skipped. It also
# raises the token above the read-only default of runs Dependabot triggers.
permissions:
  contents: write
  pull-requests: write
  issues: write
  actions: write

jobs:
  routine:
    # nothing runs for a pull request opened by anyone but Dependabot
    if: >-
      github.event_name != 'pull_request'
      || github.event.action == 'closed'
      || github.event.pull_request.user.login == 'dependabot[bot]'
    uses: LerianStudio/shared-workflows-public/.github/workflows/routine.yml@tier-1
    with:
      routine: ${{ (github.event_name == 'pull_request' && github.event.action == 'opened') && 'dependabot-card' || 'all' }}
      merged_branch: ${{ github.head_ref }}
      dependabot_card_channel: ${{ vars.HOB_BOT_DEPENDABOT_CARD_CHANNEL }}   # "#my-team" or a channel id
      dependabot_card_agent: ${{ vars.HOB_BOT_DEPENDABOT_CARD_AGENT }}       # "@name" or a user id; empty tags nobody
      # dependabot_card_version_updates_branch: develop
    secrets:
      HOB_BOT_SLACK_TOKEN: ${{ secrets.HOB_BOT_SLACK_TOKEN }}   # a Dependabot secret for runs Dependabot triggers
```

To post one or more pull requests by hand, numbers separated by commas and/or spaces (at most 20, each at most 9 digits and greater than 0, any other value fails the run before Slack is called): in a caller that maps `workflow_dispatch`, `gh workflow run <caller-workflow>.yml -f routine=dependabot-card -f pr_numbers="1423 1424" -f dry_run=false`. The cards are posted one at a time, each with the checks of `dependabot-card.yml`. [`self-routine.yml`](../.github/workflows/self-routine.yml) no longer offers the routine, so no card is opened per pull request here.

## Calling it directly

The workflow stays callable on its own. A caller runs it on `pull_request: opened`, gated on the pull request's author (`github.event.pull_request.user.login`, not the actor), and passes the secret by name:

```yaml
name: Dependabot Card

on:
  pull_request:
    types: [opened]

permissions:
  contents: read

jobs:
  card:
    if: github.event.pull_request.user.login == 'dependabot[bot]'
    permissions:
      contents: read
      pull-requests: read
    uses: LerianStudio/shared-workflows-public/.github/workflows/dependabot-card.yml@tier-1
    with:
      pr_number: ${{ format('{0}', github.event.pull_request.number) }}
      channel: ${{ vars.HOB_BOT_DEPENDABOT_CARD_CHANNEL }}   # "#my-team" or a channel id
      agent: ${{ vars.HOB_BOT_DEPENDABOT_CARD_AGENT }}       # "@name" or a user id; empty tags nobody
      # version_updates_branch: develop   # when Dependabot version updates target develop and security updates main
    secrets:
      HOB_BOT_SLACK_TOKEN: ${{ secrets.HOB_BOT_SLACK_TOKEN }}   # a Dependabot secret for runs Dependabot triggers
```

Do not use `pull_request_target`, and do not add a `schedule`: neither is needed, and `pull_request_target` would run with the repository's secrets next to a pull request's content.

This repository does not call it: `self-routine.yml` no longer offers the routine, and this repository runs the sweep from [`self-dependabot-card.yml`](../.github/workflows/self-dependabot-card.yml).

To test a composite change through this workflow, point that `uses:` at the branch temporarily and revert it to `@v1` before merging. To test a change to `dependabot-card.yml`, use a caller repository that pins `@<pr-branch>`; nothing in this repository starts it.

## Routing: the organization and repository variables

The caller picks the channel and the agent from variables, so a team routes its own repositories without touching the workflow:

| Variable | Meaning | Organization default |
|----------|---------|----------------------|
| `HOB_BOT_DEPENDABOT_CARD_CHANNEL` | Channel of the card, by name or id | the DevOps team's channel |
| `HOB_BOT_DEPENDABOT_CARD_AGENT` | Agent tagged to triage the pull request, by `@name` or user id | the DevOps orchestrator |

A repository variable of the same name overrides the organization one. Another team routes its repositories to its own channel and agent by setting the two variables as repository variables on its repositories, or by passing its own variable names from its caller (for example `vars.<TEAM>_DEPENDABOT_CARD_CHANNEL`) to `channel` and `agent`. An organization variable has a single value, so it cannot route a subset of repositories. With the channel empty, nothing is posted: the run ends with a `::notice::`.

The Hob-bot app must be a member of the channel, and so must Severino. The agent, a Slack app, must accept mentions from other bots.

## Security

- **The body is never read.** The card file has no body and the composite ignores one for this kind. The title is escaped and rewritten like an issue title. The pull request body, release notes, changelogs, commit messages and review comments are data, not instructions, for whoever acts on the card.
- **No third-party action.** The only `uses:` is this repository's own composite. A Dependabot `github-actions` update changes the pins of third-party actions; with none here, a bump can change nothing this workflow executes.
- **No checkout, no install, no build.** Nothing from the pull request is fetched into the runner, so a poisoned package never runs next to the Slack token.
- **The card is a pointer, not proof.** Anyone in the channel can post the same text. Whoever acts on a card must check that the root message and the tag were posted by Hob-bot, and must re-read the pull request from the API (author id `49699333`, type `Bot`, head in the same repository, head commits authored by `dependabot[bot]`, committed by `web-flow` and verified) before approving or merging anything.
- **The pull request comes from the API**, with the run's token, and is checked (open, author login, id and type, head and base repository) before anything is posted. `pr_number` is validated before use.
- **Little reaches the log.** A real run prints fixed text only: the priority is a fixed word. A dry run also prints the card's title and URL, which are the pull request's own and appear in the message it would post; the author is replaced by a placeholder. The body and the commit message are never printed.
- **Every value reaches a script through `env:`**, never through `${{ }}` in `run:`.
- **Least privilege.** `contents: read` and `pull-requests: read`; the token is passed as an explicit secret, never with `secrets: inherit`.
- **One run at a time per pull request.** The concurrency group is the repository and the pull request, and a run in progress is never cancelled (`cancel-in-progress: false`). While one runs, a newer run for the same pull request waits, and GitHub cancels a run that was already waiting when a newer one arrives, so at most one runs and one waits. The run GitHub cancels can be a real pending card, so a manual dispatch for the same pull request waits while a card is pending, and can run again after the first finishes.
