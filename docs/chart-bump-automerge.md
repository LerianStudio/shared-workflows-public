<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>chart-bump-automerge</h1></td>
  </tr>
</table>

Reusable workflow that classifies a chart bump pull request opened by a bot and, when the bump is not routine, sends it to a human through the Severino review ticket.

It is the first half of chart bump auto-merge. A routine bump is left for [chart-bump-merge](chart-bump-merge.md), which merges it once CI is green. This workflow never merges anything.

It also judges the bot's **docs pull requests** (head branch starting with `docs_branch_prefix`, such as the upgrade guides [helm-upgrade-doc](helm-upgrade-doc.md) opens), with their own switch `docs_automerge_enabled`. See [Docs pull requests](#docs-pull-requests).

## What it decides

The job `Classify chart bump` runs the [chart-bump-classify](../src/validate/chart-bump-classify/README.md) composite. A bump is **routine** only when it raises `appVersion` and `image.tag` within the same major version (a reflowed `description` is allowed), adds no environment variable, touches no other key or file, targets `base_branch`, and every commit is authored and committed by `ci_committer`. With `head_sha` set, the pull request head and its last commit must also be that commit, so a push after the event is not judged in its place. The composite's README carries the full rule.

The job `Notify Severino` runs the [severino-ticket](../src/notify/severino-ticket/README.md) composite when any of these holds, with the reason it sends:

| Condition | Reason sent to Severino |
|---|---|
| The classifier failed | `the classifier failed, so the bump was not checked` |
| The bump is not routine | the classifier's own reason |
| A chart bump with `automerge_enabled` `false` | `auto-merge is off (AUTOMERGE_ENABLED)` |
| A docs pull request with `docs_automerge_enabled` `false` | `auto-merge is off for docs pull requests (docs_automerge_enabled)` |

The workflow **fails closed**: an error in the classifier is treated as "not routine", so a bump nobody could check reaches a human instead of the merge path. A routine bump with `automerge_enabled: true`, or a routine docs pull request with `docs_automerge_enabled: true`, sends no ticket.

The ticket is sent once per pull request. The composite skips a closed pull request and one that already carries `ticket_label`.

## Docs pull requests

A pull request whose head branch starts with `docs_branch_prefix` (default `release/upgrade-doc-`) is classified with the composite's [docs rule](../src/validate/chart-bump-classify/README.md#docs-pull-requests): it targets `base_branch`, its title starts with `docs:` or `docs(`, every commit is `ci_committer`'s and verified, and every file is an added or modified `<charts_path>/<chart>/<docs_dir>/<name>.md` of one chart. The `kind` output is `docs` for it, `chart` for everything else.

`docs_automerge_enabled` governs docs pull requests and `automerge_enabled` governs chart bumps; neither switch affects the other kind. Both default to `false`, and the chart-bump rule and behaviour do not change with the docs inputs.

Only the bot's docs pull requests are concerned: the caller's `if:` keeps requiring the bot login, and a docs pull request a human opens never reaches this workflow, so it keeps its normal review.

With `docs_automerge_enabled` off, a docs pull request that reaches this workflow is ticketed. A caller that does not want those tickets yet keeps the docs prefix out of its `if:` until it turns the switch on.

## Labels

| Label | Input | Meaning |
|---|---|---|
| `needs-human-review` | `review_label` | Veto. Added just before the ticket is posted, or by a human, to keep the pull request off auto-merge. chart-bump-merge reads it. |
| `severino-ticket-sent` | `ticket_label` | Dedupe. Added once Slack accepted the ticket, so later runs do not send another. |

Both labels must exist in the calling repository.

## Inputs

| Input | Type | Required | Default | Description |
|---|---|---|---|---|
| `pr_number` | number | yes | — | Pull request to classify |
| `head_sha` | string | no | `''` | Commit the verdict is pinned to; the caller passes the pull request's head SHA from its event. A pull request whose head or last commit is another commit is not routine. Empty classifies the live head |
| `automerge_enabled` | boolean | no | `false` | Kill switch for chart bumps. When `false` every chart bump is ticketed, routine or not |
| `docs_automerge_enabled` | boolean | no | `false` | Kill switch for bot docs pull requests. When `false` every docs pull request that reaches the workflow is ticketed |
| `docs_branch_prefix` | string | no | `release/upgrade-doc-` | Head branch prefix of the bot's docs pull requests, judged by the docs rule. Empty turns the docs rule off |
| `docs_dir` | string | no | `docs` | Directory under `<charts_path>/<chart>/` a docs pull request may add or edit Markdown in |
| `ci_committer` | string | yes | — | Login every commit of the bump must be authored and committed by |
| `base_branch` | string | no | `main` | Branch a routine bump must target |
| `charts_path` | string | no | `charts` | Directory holding `<chart>/Chart.yaml` and `<chart>/values.yaml` |
| `review_label` | string | no | `needs-human-review` | Veto label added with the ticket |
| `ticket_label` | string | no | `severino-ticket-sent` | Dedupe label |
| `ticket_classification` | string | no | `''` | Severino label sent in the ticket thread once the card is confirmed (`@Severino label <it>`); see [severino-ticket](../src/notify/severino-ticket/README.md#follow-up-label-and-review-agent) |
| `ticket_agent` | string | no | `''` | Slack user id of the agent tagged last in the ticket thread to review the pull request (Noro) |
| `slack_channel` | string | yes | — | Slack channel the Severino mention goes to: an ID, or a `#name` for a public channel |
| `dry_run` | boolean | no | `false` | Classify and print the ticket that would be sent; send nothing, add no label |

## Secrets

| Secret | Description | Required |
|---|---|---|
| `SLACK_BOT_TOKEN_HELM` | Slack bot token that posts the Severino mention | yes |
| `SLACK_BOT_SEVERINO` | Slack user ID of Severino | yes |

## Outputs

| Output | Description |
|---|---|
| `routine` | `true` or `false`; empty when the classifier failed |
| `reason` | Why the bump is not routine, in one line; empty when routine |
| `kind` | `docs` or `chart`, the rule the pull request was judged by; empty when the classifier failed |

## Permissions

The workflow declares `contents: read` at the top. `Classify chart bump` adds `pull-requests: read`; `Notify Severino` adds `issues: write` and `pull-requests: write` to label the pull request. The calling job must grant at least the union of these.

## Trigger and event filter

A reusable workflow cannot carry the trigger, so the caller owns it, together with the filter that picks which pull requests are chart bumps: the bot's login, the branch prefixes the bot uses (the chart prefix, and the docs prefix once docs pull requests should be judged), and a head branch in the same repository. The workflow takes the pull request number and head SHA as inputs and never reads the event payload (`runs-on` reads only the repository's visibility, to keep public repositories on public runners), which also lets a `workflow_dispatch` caller run it against any pull request.

The caller uses `pull_request_target`, so the workflow definition and the classification rule always come from the base branch: a pull request that edits them does not change how it is itself judged. This is safe here because nothing from the pull request is checked out or executed. The classifier reads the changed files through the API, and neither job checks out code. The caller passes only the two named secrets, never `secrets: inherit`.

Keep the job names `Classify chart bump` and `Notify Severino`: chart-bump-merge leaves checks with these names out of its CI verdict. GitHub shows them as `<caller job> / Classify chart bump` and `<caller job> / Notify Severino`; chart-bump-merge's `ignored_checks` matches that form too, so its caller does not list it.

## Requirements on the caller repository

**One ticket per bump.** [helm-update-chart](helm-update-chart.md) tickets only a legacy patch that lands on a maintenance line, and only when it receives `SLACK_BOT_SEVERINO`; a mainline PR gets no ticket from it. Older helm-update-chart versions posted the mention for every bump they opened. With auto-merge in place, that mention comes from this workflow and [chart-bump-merge](chart-bump-merge.md), and only for bumps that need a human. In the same change that adds this caller, the repository's helm-update-chart caller must withhold `SLACK_BOT_SEVERINO` for mainline updates, or every bump is ticketed twice. A legacy patch targets a maintenance line, which auto-merge does not watch, so it keeps the mention. `LerianStudio/helm` does it in its `app-sync.yml`:

```yaml
    secrets:
      SLACK_BOT_SEVERINO: ${{ format('{0}', fromJSON(inputs.payload).is_legacy_patch) == 'true' && secrets.SLACK_BOT_SEVERINO || '' }}
```

A private repository whose base branch ruleset requires status checks has more to set up before auto-merge is turned on (bypass actor, release workflow exception); see [chart-bump-merge](chart-bump-merge.md#private-caller-with-required-status-checks).

## Usage

A caller, `.github/workflows/chart-bump-automerge.yml`. `<bot-login>` is the push bot's login (`<app-slug>[bot]`) and `<ci-committer>` the login its commits carry:

```yaml
name: Chart Bump Auto-merge

on:
  pull_request_target:
    types: [opened, reopened, synchronize]
    branches: [main]

permissions:
  contents: read

concurrency:
  group: chart-bump-automerge-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  automerge:
    if: >-
      github.event.pull_request.user.login == '<bot-login>'
      && (startsWith(github.event.pull_request.head.ref, 'update/')
          || startsWith(github.event.pull_request.head.ref, 'release/upgrade-doc-'))
      && github.event.pull_request.head.repo.full_name == github.repository
    permissions:
      contents: read
      issues: write
      pull-requests: write
    uses: LerianStudio/shared-workflows-public/.github/workflows/chart-bump-automerge.yml@tier-1
    with:
      pr_number: ${{ github.event.pull_request.number }}
      head_sha: ${{ github.event.pull_request.head.sha }}
      automerge_enabled: ${{ vars.AUTOMERGE_ENABLED == 'true' }}
      docs_automerge_enabled: ${{ vars.DOCS_AUTOMERGE_ENABLED == 'true' }}
      ci_committer: <ci-committer>
      slack_channel: ${{ vars.SLACK_CHANNEL }}
    secrets:
      SLACK_BOT_TOKEN_HELM: ${{ secrets.SLACK_BOT_TOKEN }}
      SLACK_BOT_SEVERINO: ${{ secrets.SLACK_BOT_SEVERINO }}
```

Set the variable `AUTOMERGE_ENABLED` to `true` to turn chart-bump auto-merge on, and `DOCS_AUTOMERGE_ENABLED` to `true` for docs pull requests. With one off or unset, its kind takes the manual path. The docs prefix in the `if:` must match `docs_branch_prefix` (pass it when the bot uses another one).

Concurrency belongs in the caller, keyed by the pull request: a new push cancels the run of the previous one. A run that is not cancelled in time and finds the head already moved past `head_sha` judges the bump not routine and tickets it: in doubt, a human looks. Do not give the reusable workflow's run the same group name, or the two cancel each other. The `Notify Severino` job also sits in the job-level group `chart-bump-ticket-<repository>-<pr>` (`cancel-in-progress: false`), shared with chart-bump-merge's sweep ticket jobs, so two senders never ticket the same pull request at once; do not reuse that group name in the caller either.

## Testing

The workflow calls its composites at `@v1`, which does not contain them until they are released. Before release, a branch test must temporarily point every composite `uses:` in this workflow (`src/validate/chart-bump-classify@v1`, `src/notify/severino-ticket@v1`) at the branch, and revert them to `@v1` before merging (`git grep '@feature/' .github/workflows/chart-bump-*.yml` must come out empty).

Then call the workflow at the branch, with nothing sent:

```yaml
    uses: LerianStudio/shared-workflows-public/.github/workflows/chart-bump-automerge.yml@<branch>
    with:
      pr_number: ${{ github.event.pull_request.number }}
      head_sha: ${{ github.event.pull_request.head.sha }}
      ci_committer: <ci-committer>
      slack_channel: ${{ vars.SLACK_CHANNEL }}
      dry_run: true
```

## Dry run

With `dry_run: true` the classification runs as usual and a `::notice::` summary prints the pull request, head SHA, kind, chart, verdict, reason, `automerge_enabled` and `docs_automerge_enabled`. When a ticket would be sent, the severino-ticket composite prints the message instead of posting it and adds no label.
