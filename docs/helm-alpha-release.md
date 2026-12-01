<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>helm-alpha-release</h1></td>
  </tr>
</table>

Reusable workflow that publishes a **disposable alpha prerelease** of a Helm chart to an isolated OCI namespace, for testing a chart before it goes through the normal `develop`/`main` pipeline. Each chart becomes its own package under `ghcr.io/lerianstudio/alpha/<chart>`. Alphas have a short TTL enforced by [`helm-alpha-cleanup`](./helm-alpha-cleanup.md).

Authenticates with the built-in `GITHUB_TOKEN` (same org, `packages: write`) — no App token, no static secret. Does **not** run semantic-release: no git tag, CHANGELOG, version bump or notifications.

## What it does

| Step | Behavior |
|---|---|
| Resolve version | `<chart-version>-alpha.<UTC-timestamp>.<short-sha>` from the checked-out ref |
| Validate | `helm dependency update` + `helm lint`; fails with the chart list if `chart` is not found |
| Publish | `helm package` + `helm push` to `registry` (default `oci://ghcr.io/lerianstudio/alpha`) |

Because the checkout uses the caller's ref, **a chart that only exists on a work branch is published as long as the caller is dispatched from that branch**.

`workflow_call` only — the manual entrypoint is a caller workflow in the consuming repo.

## Inputs

| Input | Type | Required | Default | Description |
|---|---|:---:|---|---|
| `chart` | `string` | No | `""` | Chart directory name under `charts_path`. Empty resolves it from the branch (see below) |
| `branch_prefixes` | `string` | No | `feature fix chore` | Space-separated prefixes accepted when the chart comes from the branch name |
| `charts_path` | `string` | No | `charts` | Path to the charts directory |
| `registry` | `string` | No | `oci://ghcr.io/lerianstudio/alpha` | OCI namespace to push to |
| `dry_run` | `boolean` | No | `false` | Package/validate but do not push |

## Chart from the branch name

With `chart` empty, a `resolve` job reads the chart from the branch: `<prefix>-<chart>/<goal>`, with one prefix from `branch_prefixes` stripped and everything before the first `/` taken as the chart directory (chart names may contain `-`). The chart must exist under `charts_path`.

The branch's changes against the default branch's merge base must touch that chart and no other. A branch named after one chart that edits another fails instead of publishing an alpha without the change under review, and a branch touching several charts fails too. A branch with no chart change (a reverted one) publishes.

A run that is not on a branch (a tag) with `chart` empty fails.

## Secrets

None — the job's `GITHUB_TOKEN` (`packages: write`) is used for the push.

## Usage

### Manual dispatch caller (per repo)

```yaml
# .github/workflows/helm-alpha.yml
name: Helm Alpha Release

on:
  workflow_dispatch:
    inputs:
      chart:
        description: "Chart (dir under charts/) — may be a new chart on your branch"
        required: true
        type: string
      dry_run:
        type: boolean
        default: false

permissions:
  contents: read
  packages: write

jobs:
  alpha:
    # Testing: @<pr-branch>. Production: a tier channel (@tier-N).
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-alpha-release.yml@<pr-branch>
    with:
      chart: ${{ inputs.chart }}
      dry_run: ${{ inputs.dry_run }}
```

> Dispatch from your work branch (the branch selector in **Run workflow**) so the checkout uses that ref and picks up new charts.

### Push and dispatch caller

A push to a `<feature|fix|chore>-<chart>/<goal>` branch publishes that chart's alpha on every commit; a dispatch publishes the chart it is given.

```yaml
on:
  workflow_dispatch:
    inputs:
      chart:
        description: "Chart (dir under charts/)"
        required: true
        type: string
      dry_run:
        type: boolean
        default: false
  push:
    branches: ['feature-*/**', 'fix-*/**', 'chore-*/**']
    paths: ['charts/*/**']

permissions:
  contents: read

jobs:
  alpha:
    permissions:
      contents: read
      packages: write
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-alpha-release.yml@tier-1
    with:
      # Empty on push: resolved from the branch name.
      chart: ${{ inputs.chart }}
      dry_run: ${{ inputs.dry_run || false }}
```

## Permissions required

```yaml
permissions:
  contents: read
  packages: write
```
