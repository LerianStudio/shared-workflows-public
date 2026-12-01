<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>helm-chart-line</h1></td>
  </tr>
</table>

Reusable workflow that seeds a **chart line**: a long-lived `<branch_prefix>/<chart>-<X.Y>.x` branch that publishes patches of a chart for an app version line the mainline chart has moved past. It is the chart-side counterpart of an app repository's `maintenance/vX.Y.x` branch.

Pushing the branch makes the caller's release pipeline cut the line's next chart tag. From then on [`helm-update-chart`](./helm-update-chart.md), with `legacy_patch_enabled`, routes that app line's patches to the branch instead of overwriting the mainline chart.

`workflow_call` only. The manual entrypoint is a `workflow_dispatch` caller in the chart repository.

## The binding is `appVersion`

Which chart line serves app line `X.Y` is answered by the stable chart tags whose `appVersion` is in `X.Y`, never by matching version numbers. The two rarely match: a chart that tracked its app can serve app `1.7.x` from chart line `3.4.x`.

With `chart_line` empty, the workflow scans the stable `<chart>-vX.Y.Z` tags, keeps those whose `Chart.yaml` `appVersion` is in the app line, and takes the line of the newest one. Set `chart_line` when the chart never carried that app line.

## Rules it enforces

Each was learned by breaking it.

| # | Rule | What happens otherwise |
|---|---|---|
| 1 | The branch carries the chart **directory** name | The release pipeline parses the chart out of the branch name; a product alias resolves to no chart and nothing is released |
| 2 | The branch is cut from the newest stable tag **inside** its range | semantic-release refuses it with `EINVALIDMAINTENANCEMERGE`: a branch cut from the mainline carries a release outside the range |
| 3 | The chart line differs from the mainline chart line | `helm-update-chart` treats the patch as a mainline update and writes it to the mainline chart |
| 4 | `.github/` comes from `mainline_branch` | The pipeline is whatever is committed on the branch; an old tag's workflows predate chart lines and publish nothing |
| 5 | `Chart.lock` is committed | An old `.gitignore` may drop it, and the release cannot build the dependencies it pins |
| 6 | With `scope_to_chart`, the tree is pruned to the chart | A chart standard check validates every chart in the tree, and an old snapshot carries every other chart frozen |
| 7 | Chart standard violations are reported, not enforced | An old chart carries violations of standards that postdate it, and fixing them can change deploy behaviour |

The workflow also refuses a branch that already exists.

## What it does

| Step | Behavior |
|---|---|
| Resolve | Validates the inputs, resolves the chart line (from `appVersion` or `chart_line`), the base tag and the branch name; applies rules 1-3 |
| Seed | Checks out the base tag, syncs `.github/` from `mainline_branch`, prunes other charts, their `values_dirs` fixtures and the root `README.md` version matrix (`scope_readme`), commits `Chart.lock`, and sets `appVersion` to `app_version` |
| Validate | `helm lint` (warnings only). When `<scripts_path>/validate-helm-charts` exists, its render gate must pass, and its chart standard report runs against `standard_baseline` without failing |
| Push | Commits as the GPG identity and pushes the branch. Skipped on `dry_run` |
| Summary | Writes the resolved chart line, branch and base tag to the job summary |

Image tags are left alone: the first `helm-update-chart` dispatch on the line updates them through its `values_key` mapping.

## Inputs

| Input | Type | Required | Default | Description |
|---|---|:---:|---|---|
| `chart` | `string` | Yes | | Chart directory name under `charts_path` |
| `app_version` | `string` | Yes | | App version the line serves (`X.Y.Z`); its `X.Y` is the app line |
| `chart_line` | `string` | No | `''` | Chart line `X.Y`; empty resolves it from `appVersion` |
| `scope_to_chart` | `boolean` | No | `true` | Prune the tree to this chart |
| `charts_path` | `string` | No | `charts` | Directory holding the charts |
| `values_dirs` | `string` | No | `''` | Newline-separated directories of per-chart values files pruned to `<chart>.yaml` with `scope_to_chart` |
| `scope_readme` | `boolean` | No | `true` | With `scope_to_chart`, keep only this chart's `### ...` section of the root `README.md`, under a maintenance-line note |
| `mainline_branch` | `string` | No | `main` | Branch `.github/` is synced from and whose chart line is refused |
| `branch_prefix` | `string` | No | `maintenance` | Branch prefix; must be what the release pipeline recognises as a chart line |
| `scripts_path` | `string` | No | `.github/scripts` | Go module holding `validate-helm-charts`; Go is set up from its `go.mod` when present |
| `standard_baseline` | `string` | No | `''` | Chart standard baseline file for the violation report |
| `dry_run` | `boolean` | No | `false` | Resolve, seed and validate without pushing |

Run with `dry_run: true` first: a real run pushes the branch, and the push publishes a chart release.

## Secrets

| Secret | Required | Description |
|---|:---:|---|
| `APP_ID` | Yes | GitHub App ID; the App needs `contents` and `workflows` write on the caller repository (the seed commit replaces `.github/`) |
| `APP_PRIVATE_KEY` | Yes | GitHub App private key |
| `GPG_KEY` | Yes | GPG private key of the committer |
| `GPG_KEY_PASSWORD` | Yes | Passphrase of `GPG_KEY` |
| `GIT_USER_NAME` | Yes | Committer name |
| `GIT_USER_EMAIL` | Yes | Committer email |

## Outputs

| Output | Description |
|---|---|
| `branch` | Chart line branch |
| `base_tag` | Chart tag the branch was cut from |
| `chart_line` | Chart line `X.Y` |
| `pushed` | `true` when the branch was pushed |

## Usage

```yaml
name: Create Chart Line

on:
  workflow_dispatch:
    inputs:
      chart:
        description: Chart DIRECTORY name under charts/
        required: true
        type: string
      app_version:
        description: App version the line serves, e.g. 1.10.6
        required: true
        type: string
      chart_line:
        description: Chart line X.Y; empty resolves it from appVersion
        required: false
        type: string
        default: ''
      dry_run:
        description: Resolve and report only
        required: false
        type: boolean
        default: true

permissions:
  contents: read

jobs:
  create:
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-chart-line.yml@tier-1
    with:
      chart: ${{ inputs.chart }}
      app_version: ${{ inputs.app_version }}
      chart_line: ${{ inputs.chart_line }}
      values_dirs: .github/configs/helm-render-values
      standard_baseline: .github/configs/helm-chart-standard-baseline.yaml
      dry_run: ${{ inputs.dry_run }}
    secrets:
      APP_ID: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_APP_ID }}
      APP_PRIVATE_KEY: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_PRIVATE_KEY }}
      GPG_KEY: ${{ secrets.LERIAN_CI_CD_USER_GPG_KEY }}
      GPG_KEY_PASSWORD: ${{ secrets.LERIAN_CI_CD_USER_GPG_KEY_PASSWORD }}
      GIT_USER_NAME: ${{ secrets.LERIAN_CI_CD_USER_NAME }}
      GIT_USER_EMAIL: ${{ secrets.LERIAN_CI_CD_USER_EMAIL }}
```

Testing a change to this workflow: pin the pull request branch, `uses: LerianStudio/shared-workflows-public/.github/workflows/helm-chart-line.yml@<pr-branch>`, and dispatch with `dry_run: true`.

## Permissions

The job needs only `contents: read` from `GITHUB_TOKEN`; the push uses the App token, scoped to the caller repository.
