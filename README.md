<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>GitHub Actions Shared Workflows</h1></td>
  </tr>
</table>

Centralized reusable GitHub Actions workflows and composite actions for the Lerian organization.

## How it works

```
Your repository workflow
         ↓
Reusable workflow (.github/workflows/*.yml)   ← orchestrates jobs
         ↓
Composite action  (src/<capability>/<name>/)  ← encapsulates steps
```

Workflows are called via `workflow_call`. Consumers pin a **tier channel** — `@tier-0`, `@tier-1` or `@tier-2` — never a version and never `@main`. The tier a repository pins is its declaration of how fast it wants to receive; releases reach it when that tier is promoted. See **[Tier channels](docs/tiers.md)**.

All YAML files in this repository use the `.yml` extension — never `.yaml`.

## Available workflows

See the [`docs/`](docs/) directory for the full list, inputs, outputs, and usage examples for each workflow.

## Quick Start

```yaml
jobs:
  helm-update:
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-update-chart.yml@tier-1

  release:
    uses: LerianStudio/shared-workflows-public/.github/workflows/release.yml@tier-1

  gitops:
    uses: LerianStudio/shared-workflows-public/.github/workflows/gitops-chart-update.yml@tier-1
```

## Runner variables

Runners are chosen only by organization variables, so moving CI to another runner type is a variable change, not a PR per repository. No workflow holds a literal label or reads a runner input. Step-by-step guide for a repository: [Runner Variables — Agent Guide](instructions/runner-variables.md).

| Job | Resolves |
|---|---|
| With a job variable (`test`, `lint`, `coverage`, `integration_test`, `build`, `security_scan`) | `vars.<JOB>_RUNNERS` → `vars.GENERAL_RUNNERS` → `vars.FALLBACK_RUNNERS` |
| Light job with a job variable (`gate`, `pr_checks_summary`) | `vars.<JOB>_RUNNERS` → `vars.LIGHT_RUNNERS` (private repositories only) → `vars.GENERAL_RUNNERS` → `vars.FALLBACK_RUNNERS` |
| Light job | `vars.LIGHT_RUNNERS` (private repositories only) → `vars.GENERAL_RUNNERS` → `vars.FALLBACK_RUNNERS` |
| Every other job | `vars.GENERAL_RUNNERS` → `vars.FALLBACK_RUNNERS` |
| Signing jobs | `vars.RELEASE_RUNNERS` → `vars.FALLBACK_RUNNERS` |
| GitOps (ArgoCD sync) | `vars.GITOPS_RUNNERS` → `vars.RELEASE_RUNNERS` → `vars.FALLBACK_RUNNERS` |

Light jobs are the ones that need little CPU: notifications, change detection, gates and verdicts, PR metadata checks (title, description, labels, size, breaking-change guard), summaries and reports, and maintenance (stale, labels, branch and run cleanup).

Non-signing jobs need `GENERAL_RUNNERS` or `FALLBACK_RUNNERS`; signing jobs need `RELEASE_RUNNERS` or `FALLBACK_RUNNERS`. A caller with neither variable for its chain gets an empty `runs-on` and the job is refused. The same applies to the examples in the composite READMEs. Keep `RELEASE_RUNNERS` set to a non-Blacksmith runner for every signing caller.

This repository's non-signing CI (`self-*` workflows) reads `vars.PUBLIC_RUNNERS || vars.FALLBACK_RUNNERS`. Its release and tier-promotion signing jobs use `vars.RELEASE_RUNNERS || vars.FALLBACK_RUNNERS`.

**Public repositories.** Every chain except signing jobs and GitOps starts with `(github.event.repository.visibility == 'public' && vars.PUBLIC_RUNNERS)`. When the calling repository is public and `PUBLIC_RUNNERS` is set, the job runs there. Otherwise the chain continues as listed. GitHub-hosted runners are free on public repositories, and a public repository must never run on a self-hosted runner. The check reads `visibility`, not `private`, because a payload without `repository` makes `!private` true and would send private repositories to the public runner.

Signing callers must have `RELEASE_RUNNERS` defined and visible; otherwise they can fall back to Blacksmith. An unset variable falls through to the next one. A repository variable with the same name overrides the organization one, and keeps that repository out of an organization-wide switch.

`runner_type` and every `*_runner_type` input are deprecated and ignored. They stay declared, so a caller that still passes one does not fail; remove them from callers.

In a repository's own workflows:

```yaml
runs-on: ${{ vars.GENERAL_RUNNERS || vars.FALLBACK_RUNNERS }}
runs-on: ${{ vars.LARGE_RUNNERS || vars.FALLBACK_RUNNERS }}
```

[`src/lint/runner-labels`](src/lint/runner-labels/) fails on a literal label, an `inputs.*` read or a chain without `vars.FALLBACK_RUNNERS` in `runs-on`, and on a `*_runner_type` value passed under `with:`. Callers of `pr-validation.yml` turn it on with `runner_labels_check: true`.

## Versioning

Releases follow [Semantic Versioning](https://semver.org/) via [semantic-release](https://github.com/semantic-release/semantic-release):

- Pull requests target `main`, the only long-lived branch — there is no `develop` and no beta channel
- Before merging, test a change by pinning the pull request branch: `uses: LerianStudio/shared-workflows-public/.github/workflows/<workflow>.yml@<pr-branch>`. Every pull request gets a comment naming its branch and the modules it changes
- Merges to `main` → stable release (`v1.2.3`), then promoted through `tier-0` → `tier-1` → `tier-2`

## Repository Routines

This repository runs a consolidated weekly routine (`.github/workflows/self-routine.yml`) that keeps issues, pull requests, branches, labels, and workflow runs tidy. All scheduled jobs run in a single workflow run on **Mondays at 03:00 UTC**.

### Schedule

| Trigger | When | What it runs |
|---|---|---|
| `schedule` | Mondays 03:00 UTC | Branch cleanup, stale PRs, stale issues, labels sync, workflow runs cleanup |
| `pull_request: closed` | On every PR merge, except pull requests Dependabot opened (Dependabot removes its own branches; the weekly stale cleanup covers the rest) | Delete the merged feature branch |
| `push` to `main` (`.github/labels.yml`) | On label config change | Sync labels to the repo |
| `issues: opened` | On every issue opened here | Post the issue card (routine `issue-card` only), for members, owners and collaborators |
| `workflow_dispatch` | Manual | Run any single routine or all of them, with a `dry_run` toggle; `issue-card` also takes `issue_number` and `dependabot-card` takes `pr_numbers` |

### Jobs

#### Branch cleanup (`branch_cleanup_stale`)
Deletes branches with no commits for **20 days**. Protected patterns (`main`, `master`, `hotfix/*`, `tier-*`) are never touched. A separate job (`branch_cleanup_merged`) deletes feature branches the moment a PR is merged, except pull requests Dependabot opened (Dependabot removes its own branches; the weekly stale cleanup covers the rest).

#### Stale PRs (`stale_pr`)
- A PR with no activity for **20 days** receives a comment and the `stale` label.
- After **7 more days** of inactivity, it is closed with a closing comment.
- Any new activity (commit, comment, edit) removes the `stale` label and resets the clock.
- Exempt labels: `no-stale`, `security`, `work-in-progress`, `pinned`. Drafts are also exempt.

#### Stale issues (`stale_issue`)
- An issue with no activity for **30 days** receives a comment and the `stale` label.
- After **7 more days** of inactivity, it is closed.
- Exempt labels: `no-stale`, `security`, `pinned`.

#### Labels sync (`labels_sync`)
Reconciles the repository's labels against `.github/labels.yml`. Also fires immediately when that file changes on `main`.

#### Workflow runs cleanup (`workflow_runs_cleanup`)
Deletes old workflow runs from the Actions tab to keep history navigable. Two guards must both be satisfied for a run to be deleted:

- The run is older than **45 days** (`retention_days`).
- After deletion, the workflow still has at least **10 runs** retained (`keep_minimum_runs`).

The minimum-runs floor protects rarely-triggered workflows (e.g. release backmerges) from having their entire history wiped. By default all workflows, all conclusions (`success`, `failure`, `cancelled`), and all states (active, disabled) are eligible — adjust via `delete_workflow_pattern`, `delete_run_by_conclusion_pattern`, and `delete_workflow_by_state_pattern` if you call the reusable workflow directly.

#### Issue card (`issue_card`)
Posts an issue to the DevOps Slack channel so Severino opens a task card for it — see [Issue Cards](#issue-cards). Triggers: an issue opened here (bots excluded), or a dispatch with `routine: issue-card` and `issue_number`. Only issues opened by a member or owner of the organization or a collaborator of this repository are posted; anything else ends with a notice. It never runs on the schedule, on a push, or as part of `all`.

#### Dependabot card (`dependabot_card`)
Posts a pull request opened by Dependabot to the DevOps Slack channel so Severino opens a task card for it. A prep job, `dependabot_card_prs`, parses `pr_numbers` first (digits only, each at most 9 digits and greater than 0, at most 20 numbers, otherwise one error before any Slack call). Trigger: only a dispatch with `routine: dependabot-card` and `pr_numbers`. It never runs on the schedule, on a push, or as part of `all`. See [Dependabot Cards](#dependabot-cards).

### Effective windows

Because the cron runs weekly, items pass through the windows with up to one cron cycle of jitter. The 7-day close window aligns with the cron cadence so items are reliably picked up on the next run.

| Item | Threshold | Effective time to close (best / worst) |
|---|---|---|
| PR | 20 stale + 7 close | 27 / 34 days |
| Issue | 30 stale + 7 close | 37 / 44 days |
| Branch | 20 days inactivity | 20 / 27 days |

### Manual runs and dry_run

```yaml
# Actions → Self — Repository Routines → Run workflow
# Pick a routine and toggle dry_run (default: true)
routine: stale-pr | stale-issue | branch-cleanup-stale | labels-sync | workflow-runs-cleanup | issue-card | dependabot-card | all
dry_run: true | false
issue_number: 123  # issue-card only
pr_numbers: "1423 1424"  # dependabot-card only: one or more, commas or spaces, at most 20
```

In `dry_run: true` mode no labels, comments, branches, or runs are touched — the per-item log under *"actions/stale per-item log"* shows exactly what would happen on a real run.

### Opting out

Add the `no-stale` label to any issue or PR you want to keep open indefinitely. The routine skips it on every scan.

## Issue Cards

The `issue-card` routine of [`routine.yml`](docs/routine.md#issue-card), run by `.github/workflows/self-routine.yml` on `issues: opened`, posts issues opened here to the DevOps Slack channel through [`slack-issue-card`](src/notify/slack-issue-card/README.md), which opens a task card with Severino using the priority and classification from the issue form. This repository is public, so anyone on GitHub can open an issue: only issues whose author is a member or owner of the organization or a collaborator of this repository (`author_association` `MEMBER`, `OWNER` or `COLLABORATOR`) are posted, bots never; any other issue ends with a notice and nothing is sent. It does nothing until the secrets `HOB_BOT_SLACK_TOKEN` and `SLACK_BOT_SEVERINO` and the variable `HOB_BOT_ISSUE_CARD_CHANNEL` (a `#channel` name or an id) are available here. With the variable `HOB_BOT_ISSUE_CARD_AGENT` (an `@name` or a user id, normally `@noro`), Hob-bot then tags that agent in the thread with the repository and the card key: Noro, the DevOps orchestrator, triages the issue and hands the card to the domain agent it picks by repository. A repository variable overrides an organization one of the same name, so a repository can still name its agent directly. Another repository can call the same routine with `routine: issue-card`, its own channel and agent variables and the organization secrets.

## Dependabot Cards

A pull request Dependabot opens here gets a Severino task card only from a manual run of `self-routine.yml` with the `dependabot-card` routine of [`routine.yml`](docs/routine.md#dependabot-card), until the repository-card sweep exists: `self-routine.yml` has no `pull_request: opened` trigger and passes no secret to any `pull_request` run. The routine calls the reusable [`dependabot-card.yml`](docs/dependabot-card.md), which also stays callable directly. The routine is off by default and runs only when named; here it does nothing until the Actions secret `HOB_BOT_SLACK_TOKEN` (a manual run is not triggered by Dependabot, so this repository needs no Dependabot copy of it) and the variable `HOB_BOT_DEPENDABOT_CARD_CHANNEL` exist. The card is the `kind: dependabot-pr` of [`slack-issue-card`](src/notify/slack-issue-card/README.md#kind-dependabot-pr). Hob-bot posts it to the channel of the variable `HOB_BOT_DEPENDABOT_CARD_CHANNEL` and tags the agent of `HOB_BOT_DEPENDABOT_CARD_AGENT` to triage the pull request; a repository variable overrides an organization one, which is how another team routes its own repositories. The workflow never checks out or runs the pull request, uses no third-party action and never reads its body. A manual run, from the default branch: `gh workflow run self-routine.yml --ref main -f routine=dependabot-card -f pr_numbers="1423 1424" -f dry_run=false` (one or more numbers).

## AI Assistant Support

The rules AI assistants follow here live in Lerian's Ring `ring-dev-team` plugin, not in this
repository, so every Lerian repository and both shared-workflow repositories read one copy:

| Skill | Covers |
|---|---|
| `ring-dev-team:authoring-github-actions` | Entry point: where a new workflow lives (shared internal, shared public, or the repository itself) |
| `ring-dev-team:authoring-reusable-workflows` | A new reusable workflow or `self-*` entrypoint |
| `ring-dev-team:authoring-composite-actions` | A new composite under `src/` |
| `ring-dev-team:refactoring-shared-workflows` | Any change to an existing workflow or composite |

With Ring installed, Claude Code loads them automatically; invoke one explicitly with
`/ring-dev-team:refactoring-shared-workflows` and so on. [`AGENTS.md`](AGENTS.md) points agents at them.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) for branch strategy, commit conventions, and the PR process.

## Security

Report vulnerabilities privately — see [SECURITY.md](SECURITY.md). Do not open public issues.

## License

Apache License 2.0 — see [LICENSE](LICENSE).
