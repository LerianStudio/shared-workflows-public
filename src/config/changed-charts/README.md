<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>changed-charts</h1></td>
  </tr>
</table>

Resolves the Helm charts a pull request changes, for gates that verify one chart at a time (image references, install tests, render checks). A pull request is scoped to the charts it changed, never to the whole repository.

These paths put a chart in scope:

| Changed path | Chart in scope |
|---|---|
| `<charts-path>/<name>/**` | `<name>` |
| `<values-dir>/<name>.yaml`, or a mode variant `<values-dir>/<name>.<mode>.yaml` (`.yml` too), for each directory in `values-dirs` | `<name>` |

A chart's `README.md`, `README.params.md`, `CHANGELOG.md` and `docs/` are left out: they never reach a rendered manifest.

A **library chart** (`type: library`) has no images and cannot be installed, so it is replaced by the charts that consume it from the working tree through a `file://` dependency, and only those, followed through chained libraries until an installable chart is reached. A chart pinning the library from a registry receives the published version whatever the working tree says; it comes into scope when its dependency is bumped, which edits its own `Chart.yaml`. The same applies to a **deleted chart**: its `file://` consumers are the charts most certainly broken. The library's test fixture charts (`<charts-path>/<lib>/tests/*/Chart.yaml`) come back in `fixtures`.

The file list comes from the pull request's API (`pulls/{n}/files`), not from a local diff. `pull_request.base.sha` is the base branch's current head rather than the merge base, so a diff against it also reports whatever landed on the base after the branch was cut, and charts the pull request never touched end up in scope. A renamed file counts under both paths.

Set `charts` to skip the pull request entirely: a `workflow_dispatch` can rerun one chart without pushing a commit that touches it. A library chart in that list fails the step.

The step fails closed when it cannot be sure of the scope: a pull request with more than 3000 changed files (the files API stops there), or a discovered chart name outside `[A-Za-z0-9._-]`, which would otherwise reach `GITHUB_OUTPUT` and the caller's scripts.

Needs `python3` with PyYAML, `jq` and `gh` on the runner (all present on GitHub-hosted Ubuntu images).

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `github-token` | Token used to list the pull request's files (`pull-requests: read`) | Yes | |
| `charts-path` | Directory holding the charts | No | `charts` |
| `values-dirs` | Newline-separated directories of per-chart values files; `<dir>/<chart>.yaml` and `<dir>/<chart>.<mode>.yaml` put `<chart>` in scope | No | `""` |
| `charts` | Space-separated chart directory names. When set, the pull request is not read and these are the scope; a library chart fails the step | No | `""` |
| `pr-number` | Pull request to read. Empty uses the triggering event's pull request | No | `""` |
| `self-path` | A path (usually the calling workflow) whose change warns that no chart is verified by it, instead of widening the scope | No | `""` |

Outside a pull request event, set `charts` or `pr-number`; with neither the step fails rather than report an empty scope.

## Outputs

| Output | Description |
|--------|-------------|
| `charts` | Charts in scope as a JSON array, for a job matrix. `[]` when none |
| `charts-list` | The same charts, space-separated, for a shell loop. Empty when none |
| `has-charts` | `true` when any installable chart is in scope |
| `fixtures` | Space-separated test fixture charts of a changed or deleted library chart |

## Usage as composite step

```yaml
on:
  pull_request:
  workflow_dispatch:
    inputs:
      charts:
        description: Space-separated chart names to verify
        type: string
        default: ""

jobs:
  scope:
    runs-on: blacksmith-4vcpu-ubuntu-2404
    permissions:
      contents: read
      pull-requests: read
    outputs:
      charts: ${{ steps.scope.outputs.charts }}
      has-charts: ${{ steps.scope.outputs.has-charts }}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false

      - name: Determine chart scope
        id: scope
        uses: LerianStudio/shared-workflows-public/src/config/changed-charts@tier-1
        with:
          github-token: ${{ github.token }}
          values-dirs: |
            .github/configs/helm-render-values
            .github/configs/helm-install-values
          charts: ${{ inputs.charts }}
          self-path: .github/workflows/chart-gate.yml

  verify:
    needs: scope
    if: needs.scope.outputs.has-charts == 'true'
    strategy:
      matrix:
        chart: ${{ fromJSON(needs.scope.outputs.charts) }}
    runs-on: blacksmith-4vcpu-ubuntu-2404
    steps:
      - name: Verify
        env:
          CHART: ${{ matrix.chart }}
        run: echo "verifying ${CHART}"
```

A gate that is a required status check should not use a `paths:` filter: a required check that does not run leaves the pull request pending. Run on every pull request and skip the expensive job on `has-charts == 'false'`.

## Usage through a reusable workflow

No reusable workflow wraps this composite yet; call it as a step.

## Required permissions

```yaml
permissions:
  contents: read
  pull-requests: read
```
