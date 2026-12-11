<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>chart-bump-merge</h1></td>
  </tr>
</table>

Reusable workflow that merges a routine bot chart bump once its CI is green (`mode: merge`), or closes the bot bumps the base branch has moved past and tickets the ones left open too long (`mode: sweep`). It is the second half of [chart-bump-automerge](chart-bump-automerge.md), which classifies a bump when it is opened and sends the non-routine ones to Severino.

The bot's docs pull requests (head branch starting with `docs_branch_prefix`) take the same path when `docs_automerge_enabled` is `true`, against their own list of checks. See [Docs pull requests](#docs-pull-requests).

Triggers cannot live in a `workflow_call` workflow, so the caller keeps them, together with the event filter, and passes what this workflow needs as inputs (`mode`, `head_sha`). The workflow never reads the triggering event's payload (`runs-on` reads only the repository's visibility, to keep public repositories on public runners), and nothing from the pull request is checked out or executed: the composites carry their own scripts.

## Modes

A first job, `Validate mode`, fails the run unless `mode` is exactly `merge` or `sweep`. Expressions compare strings ignoring case, so without it `MERGE` would run as `merge` and a typo would run nothing, silently.

### `merge`

Nothing waits on CI. The caller runs this mode for a few seconds each time a check on a bot branch completes, and passes the commit whose check completed as `head_sha`. Only the run that finds every check done does the merge.

Every read is pinned to `head_sha`. A push after the triggering completion is judged by the run of the newer commit, never merged on this run's verdict.

1. Finds the open pull request at `head_sha` that targets `base_branch`, was opened by `bot_login` and comes from the same repository, with a head branch starting with `docs_branch_prefix` (kind `docs`, picked only when `docs_automerge_enabled` is `true`) or `branch_prefix` (kind `chart`, picked only when `automerge_enabled` is `true`). The docs prefix is tested first, as the classifier does. None found: the run ends, successfully.
2. Classifies it with [chart-bump-classify](../src/validate/chart-bump-classify/README.md) at `head_sha` (`head-sha` input): the pull request head and its last commit must both be `head_sha`. Not routine, or classified as another kind than the one it was picked for: the run ends (chart-bump-automerge already sent the ticket, or the head moved and a newer run decides). A classification error fails the run.
3. Waits 10 seconds, so the completion that triggered the run shows in the checks API, then reads the checks with [chart-bump-checks](../src/validate/chart-bump-checks/README.md) at `head_sha` (a head other than `head_sha` before or after the read is `pending`), against `required_checks` and `non_blocking_pending` for a chart bump, `docs_required_checks` and `docs_non_blocking_pending` for a docs pull request:
   - `pending`: the run ends; a later completion decides.
   - `failed`: sends the Severino ticket with [severino-ticket](../src/notify/severino-ticket/README.md) (`CI failed on a routine bump: <detail>`, or `checks failed on a bot docs pull request: <detail>`).
   - `green`: goes on.
4. Re-reads the pull request, up to 6 times 5 seconds while GitHub still computes `mergeable`. It carries `review_label`: left to a human. Its head moved, it was retargeted or closed: a newer run decides. Not mergeable: Severino ticket.
5. Mints the push bot app token (`APP_ID` / `APP_PRIVATE_KEY`) for this repository only, with only `contents: write` and `pull-requests: write`. Reads the checks again and classifies again, both at `head_sha`, and re-reads the labels; a label read that fails stops the run without merging. Then runs `gh pr merge --<merge_method> --admin --match-head-commit <head_sha>` with `merge_marker` as the commit body, and posts an audit comment in the bot's name, in place of the approving review it cannot leave.
6. A merge attempt that fails (the last classification or label read included) sends a Severino ticket.

The job runs only when `automerge_enabled` or `docs_automerge_enabled` is `true`, and step 1 only picks a pull request of a kind whose switch is on. Runs for the same `head_sha` queue instead of cancelling each other: each reads the live state, so the last one decides.

### `sweep`

Safety net for the event-driven merge, in two steps: it closes the obsolete bumps, then tickets the stale ones.

**Close obsolete bumps.** A bump can be left open while the base branch moves past it: a newer bump merged, or a version was set by hand (a bump to `3.1.1` while `base_branch` is already on `4.0.2`, a bump to `1.1.1` while it was set to `1.2.0-beta.1`). [chart-bump-classify](../src/validate/chart-bump-classify/README.md) compares a bump with the commit it was opened from, so it never sees this, and the bump would sit there until a human closed it. The `List chart bumps` job lists every open pull request that targets `base_branch`, was opened by `bot_login`, has a head branch starting with `branch_prefix` (never `docs_branch_prefix`: a docs pull request proposes no version, so it is never obsolete) and comes from the same repository, with or without `ticket_label`. One `Close obsolete chart bump #<pr>` matrix job per pull request (at most 256 per sweep; the next sweep takes the rest; `fail-fast: false`) judges it with [chart-bump-obsolete](../src/validate/chart-bump-obsolete/README.md) against the **current tip** of `base_branch`:

- The rule: the bump changes only versions (`appVersion` in `Chart.yaml`, leaves ending in `image.tag` in `values.yaml`, of one chart under `charts_path`), and **every** version it proposes is lower than or equal to the value at the same path on the tip, by SemVer 2.0 precedence. A pre-release is lower than its release, a leading `v` is allowed, and an empty `image.tag` on either side keeps the bump open (not every template reads it as `appVersion`). A close is checked again afterwards: if the branch moved in between, the pull request is reopened and left to the next sweep. The ticket jobs run whatever happened to the close jobs.
- It fails closed. Any of these keeps the bump open: one proposed version higher than the tip's; a value that is not SemVer on either side; a chart, file or path missing on the tip; a file other than `Chart.yaml` and `values.yaml`, or any change besides the versions; a file PyYAML and Helm may read differently; any read error.
- An obsolete bump is closed with `gh pr close` and a comment that lists each proposed version next to the one `base_branch` already has. The job first re-reads the pull request and closes it only while it is still open, on `base_branch`, with the head the verdict was about; a push since then (a newer bump on the same branch) is left to the next sweep.
- The head branch is **not deleted**: the job's token has `contents: read`, and the bot's next bump of the chart usually reuses or replaces it. Delete it by hand if it lingers; the comment says the branch is kept, so the pull request can be reopened.
- With `dry_run: true`, nothing is closed and no comment is posted: the job logs `would close #<pr>` with the reason and prints the comment.

A judgment or close that fails leaves the bump open, and it goes through the stale filter like any other.

**Ticket stale bumps.** An event can be missed: GitHub drops `check_run` for suites tied to Actions, a conflicting pull request runs no CI, an API read fails on the last completion. The `Ticket stale chart bumps` job runs after the close jobs, whatever their result, and lists the bot bumps still open `stale_minutes` after their last push (the head commit's committer date, not the opening date) and without `ticket_label` (with `docs_automerge_enabled` on, the bot's docs pull requests too), and tickets each one in its own matrix job (`fail-fast: false`, so one failed ticket does not stop the others). A bump closed as obsolete in this run (or, in a dry run, one that would have been) is left out, so it is never ticketed. When no bump is stale, the ticket job is skipped. The sweep never merges. Each ticket job shares the per pull request group `chart-bump-ticket-<repository>-<pr>` (`cancel-in-progress: false`) with chart-bump-automerge's `Notify Severino`, so the two never send for the same pull request at once: the later one waits, then finds the dedupe label.

## Docs pull requests

A push bot that also opens docs pull requests (the upgrade guides [helm-upgrade-doc](helm-upgrade-doc.md) pushes to `release/upgrade-doc-<chart>-v<version>`) can have them merged the same way, with `docs_automerge_enabled: true`. Only pull requests opened by `bot_login` are picked, so a docs pull request a human opens keeps its review. The classifier's [docs rule](../src/validate/chart-bump-classify/README.md#docs-pull-requests) accepts only added or modified `<charts_path>/<chart>/<docs_dir>/<name>.md` files of one chart, a `docs:` or `docs(` title, and commits that are all `ci_committer`'s and verified.

**What green means for a docs pull request.** The chart CI usually does not run on these pull requests (helm-upgrade-doc's commit carries `[skip ci]`, and chart workflows commonly ignore docs paths), so `required_checks` can never pass on them. They are evaluated against `docs_required_checks` and `docs_non_blocking_pending` instead, with the same `ignored_checks`:

- `docs_required_checks` lists the checks that must exist and pass. Choose checks that report on every docs pull request and complete through an event this workflow receives: a third-party app's check (a dependency or supply-chain scanner such as `Socket Security: Pull Request Alerts`) does, through `check_run`. It is required when `docs_automerge_enabled` is on: a docs pull request with an empty list fails its `merge` run with an error and is never merged; the sweep tickets it later. The chart list is never used as a fallback.
- `docs_non_blocking_pending` lists checks that may still be pending at merge time, a failure of which still blocks. Put the `pull_request_target` checks here (a PR title check, a labeler, a second report of the same scanner): no `workflow_run` of theirs reaches this workflow, so the merge cannot wait on them.
- Every other check on the pull request must have completed successfully, and none may have failed: a failure of any check sends the ticket, as for a chart bump.

**Triggers.** A docs pull request gets no `workflow_run` from the chart CI, so its merge runs come from the `check_run` completions of the third-party checks in `docs_required_checks`. The caller's `check_run` filter must accept the docs prefix next to the chart prefix (see [Caller](#caller)). `workflow_run` is not extended to `pull_request_target` workflows: their runs carry the base branch's commit as `head_sha`, not the pull request's, so they cannot point at the pull request and would only add runs that find nothing. That is also why those checks belong in `docs_non_blocking_pending`.

**Same process otherwise.** The merge uses the same push bot app token, `--admin`, `--match-head-commit`, `merge_method` and `merge_marker`; the checks are read again and the pull request classified again right before the merge; `review_label` vetoes it; a failure, a conflict or a merge error sends the same Severino ticket; and the sweep tickets a docs pull request left open `stale_minutes` after its last push. The audit comment says it was a bot docs pull request.

**Merge marker on docs merges.** A docs merge carries `merge_marker` too, so a release workflow that lets the marker through also runs on it. A release workflow that ignores docs paths (`paths-ignore: ['**/docs/**']`) releases nothing for it; one that does not would see a docs-only push.

## Requirements on the caller repository

**Bypass.** `--admin` makes `gh` use the push bot app's bypass. The app must be an **always-bypass** actor on the ruleset of `base_branch`. The bypass skips the review requirement; CI is enforced by this workflow, which reads the checks twice, the second time right before the merge.

**Required status checks.** A ruleset may require status checks: the workflow merges only when every check in `required_checks` passed, and `--admin` lets the bypass actor merge regardless of the ruleset. List in `required_checks` every check the ruleset requires, or the workflow may merge before one of them has passed. Checks are matched by name only (see [Known limitations](#known-limitations)).

**Merge marker.** The bot's push, unlike `GITHUB_TOKEN`'s, triggers workflows. A release workflow that skips the push bot's own pushes (its release commits) has to let this merge through, and matches `merge_marker` in the head commit message to do so:

```yaml
if: >-
  github.event_name == 'push'
  && (github.actor != '<bot-login>'
      || contains(github.event.head_commit.message, 'Auto-merged-by: chart-bump-automerge'))
```

Change `merge_marker` and that condition together, or leave the default. A release workflow that skips every push of the bot releases nothing from an auto-merged bump until it adds this exception.

The marker reaches the pushed commit through `gh pr merge --body`, so `merge_method` accepts only the two methods that write a commit of their own:

- `merge`: `--body` is the body of the merge commit, which is the push's head commit.
- `squash`: `--body` is the body of the squash commit, in place of the list of squashed commit messages GitHub would write. The subject stays the default, the pull request title and number.
- `rebase` is refused when the inputs are validated. A rebase replays the pull request's commits onto the base and writes no commit of its own, so `--body` has nowhere to go: the head commit is the bot's last bump commit, without the marker, and the release workflow above skips it as one of the bot's own pushes.

**One ticket per bump.** [helm-update-chart](helm-update-chart.md) tickets only a legacy patch that lands on a maintenance line, and only when it receives `SLACK_BOT_SEVERINO`; a mainline PR gets no ticket from it. Older helm-update-chart versions posted the mention for every bump they opened. With auto-merge in place that mention comes from chart-bump-automerge and this workflow, and only for bumps that need a human. In the same change that adds the auto-merge callers, the repository's helm-update-chart caller must withhold `SLACK_BOT_SEVERINO` for mainline updates, or every bump is ticketed twice. A legacy patch targets a maintenance line, which auto-merge does not watch, so it keeps the mention. `LerianStudio/helm` does it in its `app-sync.yml`:

```yaml
    secrets:
      SLACK_BOT_SEVERINO: ${{ format('{0}', fromJSON(inputs.payload).is_legacy_patch) == 'true' && secrets.SLACK_BOT_SEVERINO || '' }}
```

**Ignored checks.** The checks of the auto-merge workflows themselves are left out of the evaluation by name. When a reusable workflow is called from a job, GitHub names its checks `<caller job> / <job name>` (for example `automerge / Classify chart bump`). An entry of `ignored_checks` matches both forms, so the default list covers any caller job id.

### Private caller with required status checks

A private repository whose `base_branch` ruleset requires status checks needs, before `AUTOMERGE_ENABLED` is turned on:

1. The push bot app as an **always-bypass** actor on the `base_branch` ruleset, and every check the ruleset requires listed in `required_checks`.
2. The merge marker exception in its release workflow, if that workflow skips the bot's pushes.
3. Its helm-update-chart caller withholding `SLACK_BOT_SEVERINO` for mainline updates (see [One ticket per bump](#requirements-on-the-caller-repository)).

## Known limitations

- **Checks are matched by name only.** `required_checks`, `ignored_checks` and `non_blocking_pending` compare names. Any check run or commit status with a required name counts as that check, whichever app or workflow reported it. Anyone who can report a status on the repository can therefore satisfy a required check; keep the set of apps and tokens with `statuses: write` or `checks: write` small.

- **A CI-failure ticket and a sweep ticket can still race.** The `merge` job keeps its concurrency keyed by `head_sha`, so it is not in the per pull request ticket group. A `merge` run that tickets a failed CI or a merge failure and a sweep ticket job for the same pull request can run at the same time; each reads `ticket_label`, finds it missing, and both post, so the pull request gets two tickets. The `ticket_label` read in [severino-ticket](../src/notify/severino-ticket/README.md) is the only dedupe between them, and it is a read-then-write, not a lock. The window is small (the sweep only picks a bump left open `stale_minutes` after its last push), but it exists.

## Inputs

| Input | Type | Required | Default | Description |
|---|---|---|---|---|
| `mode` | string | yes | — | Exactly `merge` or `sweep` (close obsolete bot bumps, then ticket stale ones). Anything else fails the `Validate mode` job |
| `head_sha` | string | for `merge` | `''` | Commit whose check completed; every read and the merge are pinned to it. `mode: merge` fails without a 40-character SHA |
| `automerge_enabled` | boolean | no | `false` | Kill switch for chart bumps: `mode: merge` merges none unless `true` |
| `docs_automerge_enabled` | boolean | no | `false` | Kill switch for the bot's docs pull requests: `mode: merge` merges none unless `true`, and the sweep tickets stale ones only when `true` |
| `bot_login` | string | yes | — | Login that opens the chart bump pull requests |
| `branch_prefix` | string | no | `update/` | Head branch prefix of the bot's pull requests |
| `docs_branch_prefix` | string | no | `release/upgrade-doc-` | Head branch prefix of the bot's docs pull requests. Empty turns the docs path off |
| `docs_dir` | string | no | `docs` | Directory under `<charts_path>/<chart>/` a docs pull request may add or edit Markdown in |
| `base_branch` | string | no | `main` | Branch the bumps target; the sweep compares each bump with its current tip |
| `charts_path` | string | no | `charts` | Directory holding `<chart>/Chart.yaml` and `<chart>/values.yaml` |
| `ci_committer` | string | yes | — | Login every commit of a routine bump must be authored and committed by |
| `required_checks` | string | yes | — | Newline-separated check names that must exist and pass. A missing or skipped one is not green |
| `ignored_checks` | string | no | `["Classify chart bump","Notify Severino","Validate mode","Merge routine bump"]` | JSON list of check names left out entirely; an entry also matches `<caller job> / <entry>` |
| `non_blocking_pending` | string | no | `[]` | JSON list of check names that may still be pending at merge time; a failure still blocks |
| `docs_required_checks` | string | when `docs_automerge_enabled` | `''` | Newline-separated check names a docs pull request must pass, in place of `required_checks`. Empty fails the run of a docs pull request |
| `docs_non_blocking_pending` | string | no | `[]` | JSON list of check names that may still be pending when a docs pull request merges; a failure still blocks |
| `stale_minutes` | number | no | `90` | Minutes after its last push a bot bump is ticketed by the sweep |
| `merge_method` | string | no | `merge` | `merge` or `squash`; `rebase` is refused: it writes no commit body, so the marker never lands (see **Merge marker** above) |
| `merge_marker` | string | no | `Auto-merged-by: chart-bump-automerge` | Merge commit body, matched by the caller's release workflow |
| `review_label` | string | no | `needs-human-review` | Veto label: a pull request carrying it is never merged |
| `ticket_label` | string | no | `severino-ticket-sent` | Marks a pull request whose ticket was sent; the sweep skips it |
| `ticket_classification` | string | no | `''` | Severino label sent in the ticket thread once the card is confirmed (`@Severino label <it>`); see [severino-ticket](../src/notify/severino-ticket/README.md#follow-up-label-and-review-agent) |
| `ticket_agent` | string | no | `''` | Slack user id of the agent tagged last in the ticket thread to review the pull request (Noro) |
| `slack_channel` | string | yes | — | Slack channel the Severino mention goes to: an ID, or a `#name` for a public channel |
| `dry_run` | boolean | no | `false` | Every read runs and the run logs what it would do: no merge, no comment, no pull request closed, and the tickets print their message without sending it or adding a label |

## Secrets

| Secret | Required | Description |
|---|---|---|
| `APP_ID` | for `merge` | Push bot GitHub App ID. The app must bypass the `base_branch` ruleset |
| `APP_PRIVATE_KEY` | for `merge` | Push bot GitHub App private key |
| `SLACK_BOT_TOKEN_HELM` | yes | Slack bot token that posts the Severino mention |
| `SLACK_BOT_SEVERINO` | yes | Slack user ID of Severino |

`mode: merge` fails at its first step when `APP_ID` or `APP_PRIVATE_KEY` is empty, so a secret the repository was not granted shows as a red run instead of a bump that never merges.

## Outputs

| Output | Description |
|---|---|
| `has_stale` | `mode: sweep`: `true` when the sweep found at least one bot bump still open `stale_minutes` after its last push without `ticket_label`, else `false`. Empty in `mode: merge` |
| `stale` | `mode: sweep`: JSON list of those pull request numbers (`[]` when none), the list the ticket jobs run over. Empty in `mode: merge` |
| `closed_obsolete` | `mode: sweep`: JSON list of the bot bumps closed as obsolete in this run, sorted (`[]` when none). Empty in `mode: merge` |

In a dry run the outputs are set the same way: `closed_obsolete` lists the bumps that would have been closed, and `stale` leaves them out. Nothing is closed, and the ticket jobs print their message and send nothing.

## Permissions

The calling job must grant `contents: read`, `checks: read`, `actions: read`, `statuses: read`, `issues: write` and `pull-requests: write` in both modes. The merge job reads the checks with `gh pr checks`, which also reads the commit statuses (`statuses: read`) and the workflow run behind each check run (`actions: read`); without both that read fails in a private or internal repository, and every run reads the checks as pending. In `mode: sweep`, closing an obsolete bump and commenting on it use `pull-requests: write` and `issues: write`; deleting its branch would need `contents: write`, which is why the sweep leaves the branch in place. GitHub checks the permissions of every job of a called workflow against the caller's grant when the run starts, skipped jobs included, so a sweep caller without `checks: read`, `actions: read` or `statuses: read` is refused even though only the merge job uses them.

The merge itself is made with the push bot app token, not `GITHUB_TOKEN`, scoped to the calling repository and to `contents: write` and `pull-requests: write`.

## Caller

Each caller holds the triggers and the event filter. `workflow_run` and `check_run` run from the default branch with the repository's secrets, and the workflow executes nothing from the pull request, so neither carries untrusted code.

`workflow_run` lists the repository's `pull_request` workflows. `check_run` covers the checks of other apps, whose completion no `workflow_run` reports, and is the only trigger a docs pull request gets (see [Docs pull requests](#docs-pull-requests)); GitHub Actions' own check runs are filtered out, as `workflow_run` already reports them and this workflow's own completion would otherwise trigger it again. Checks of `pull_request_target` workflows (a PR title check, for example) reach no `workflow_run` here, so they go in `non_blocking_pending`: they may still be pending at merge time, and a failure still blocks.

The names below are placeholders: `<bot-login>` is the push bot's login (`<app-slug>[bot]`), `<ci-committer>` the login its commits carry, and the workflow and check names are the repository's own.

```yaml
name: Chart Bump Merge

on:
  workflow_run:
    workflows:
      - Chart Lint
      - Chart Install Test
    types: [completed]
  check_run:
    types: [completed]
  schedule:
    - cron: '23 */2 * * *'
  workflow_dispatch:

permissions:
  contents: read

jobs:
  merge:
    # Filtered here so the many unrelated completions cost no runner.
    # The docs prefix is accepted on check_run only: no pull_request workflow runs on docs
    # pull requests, and the reusable workflow picks each kind only when its switch is on.
    if: >-
      (vars.AUTOMERGE_ENABLED == 'true' || vars.DOCS_AUTOMERGE_ENABLED == 'true')
      && ((github.event_name == 'workflow_run'
           && github.event.workflow_run.event == 'pull_request'
           && startsWith(github.event.workflow_run.head_branch, 'update/'))
          || (github.event_name == 'check_run'
              && github.event.check_run.app.slug != 'github-actions'
              && (startsWith(github.event.check_run.check_suite.head_branch, 'update/')
                  || startsWith(github.event.check_run.check_suite.head_branch, 'release/upgrade-doc-'))))
    permissions:
      contents: read
      checks: read
      actions: read
      statuses: read
      issues: write
      pull-requests: write
    uses: LerianStudio/shared-workflows-public/.github/workflows/chart-bump-merge.yml@tier-1
    with:
      mode: merge
      head_sha: ${{ github.event.workflow_run.head_sha || github.event.check_run.head_sha }}
      automerge_enabled: ${{ vars.AUTOMERGE_ENABLED == 'true' }}
      docs_automerge_enabled: ${{ vars.DOCS_AUTOMERGE_ENABLED == 'true' }}
      bot_login: <bot-login>
      ci_committer: <ci-committer>
      required_checks: |-
        Lint
        Install test
      non_blocking_pending: '["Validate PR title"]'
      docs_required_checks: |-
        Socket Security: Pull Request Alerts
      docs_non_blocking_pending: '["Validate PR title","triage","Socket Security: Project Report"]'
      slack_channel: ${{ vars.SLACK_CHANNEL }}
    secrets:
      APP_ID: ${{ secrets.PUSH_BOT_APP_ID }}
      APP_PRIVATE_KEY: ${{ secrets.PUSH_BOT_PRIVATE_KEY }}
      SLACK_BOT_TOKEN_HELM: ${{ secrets.SLACK_BOT_TOKEN }}
      SLACK_BOT_SEVERINO: ${{ secrets.SLACK_BOT_SEVERINO }}

  sweep:
    if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'
    permissions:
      contents: read
      checks: read
      actions: read
      statuses: read
      issues: write
      pull-requests: write
    uses: LerianStudio/shared-workflows-public/.github/workflows/chart-bump-merge.yml@tier-1
    with:
      mode: sweep
      docs_automerge_enabled: ${{ vars.DOCS_AUTOMERGE_ENABLED == 'true' }}
      bot_login: <bot-login>
      ci_committer: <ci-committer>
      required_checks: |-
        Lint
        Install test
      slack_channel: ${{ vars.SLACK_CHANNEL }}
    secrets:
      SLACK_BOT_TOKEN_HELM: ${{ secrets.SLACK_BOT_TOKEN }}
      SLACK_BOT_SEVERINO: ${{ secrets.SLACK_BOT_SEVERINO }}
```

`required_checks` and `ci_committer` are required inputs, so the sweep passes them too, although it reads neither. The sweep passes `docs_automerge_enabled` so that it tickets stale docs pull requests as well.

`Socket Security: Pull Request Alerts`, `Validate PR title` and `triage` are examples: name the checks your docs pull requests actually carry. A check `docs_non_blocking_pending` lists may never report at all without holding the merge. `ignored_checks` keeps its default: it already covers the auto-merge workflows' own checks under any caller job id.

## Testing

The workflow calls its composites at `@v1`, which does not contain them until they are released. Before release, a branch test must temporarily point every composite `uses:` in this workflow (`src/validate/chart-bump-classify@v1`, `src/validate/chart-bump-checks@v1`, `src/validate/chart-bump-obsolete@v1`, `src/notify/severino-ticket@v1`) at the branch, and revert them to `@v1` before merging (`git grep '@feature/' .github/workflows/chart-bump-*.yml` must come out empty).

Then run with `dry_run: true` from a `workflow_dispatch` caller pinned to the branch. Every read runs; the log says which pull request would be merged or closed as obsolete, and the tickets print their message without sending it:

```yaml
on:
  workflow_dispatch:
    inputs:
      mode:
        type: choice
        options: [merge, sweep]
      head_sha:
        type: string
        default: ''

jobs:
  test:
    permissions:
      contents: read
      checks: read
      actions: read
      statuses: read
      issues: write
      pull-requests: write
    uses: LerianStudio/shared-workflows-public/.github/workflows/chart-bump-merge.yml@<branch>
    with:
      mode: ${{ inputs.mode }}
      head_sha: ${{ inputs.head_sha }}
      automerge_enabled: true
      dry_run: true
      bot_login: <bot-login>
      ci_committer: <ci-committer>
      required_checks: |-
        Lint
        Install test
      slack_channel: ${{ vars.SLACK_CHANNEL }}
    secrets:
      APP_ID: ${{ secrets.PUSH_BOT_APP_ID }}
      APP_PRIVATE_KEY: ${{ secrets.PUSH_BOT_PRIVATE_KEY }}
      SLACK_BOT_TOKEN_HELM: ${{ secrets.SLACK_BOT_TOKEN }}
      SLACK_BOT_SEVERINO: ${{ secrets.SLACK_BOT_SEVERINO }}
```

`dry_run` mints the push bot token too, so the run also proves the app secrets are wired.
