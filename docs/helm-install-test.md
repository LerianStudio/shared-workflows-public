<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>helm-install-test</h1></td>
  </tr>
</table>

Reusable workflow that installs each Helm chart a pull request changes into a throwaway [kind](https://kind.sigs.k8s.io/) cluster, waits for it to become Ready, and exercises the upgrade path: in place, and from the chart as it exists on the base branch. The render gate ([helm-chart-standard](helm-chart-standard.md)) only runs `helm template`; here the API server validates every manifest server-side, so invalid field values, unknown API versions and immutable-field changes on upgrade fail, and so do an image tag nobody published and a probe that never passes.

The per-chart work is [`src/test/helm-install-test`](../src/test/helm-install-test/); this workflow resolves the scope, logs in to the registries, runs the charts' own tests, creates the cluster, and applies the allow-list to each chart and mode.

## How it works

1. **Scope.** [`src/config/changed-charts`](../src/config/changed-charts/) reads the pull request's own file list: the charts it changed, the chart of every values file it changed under `values_dirs`, and the `file://` consumers of a changed library chart. `charts` overrides it (a `workflow_dispatch` rerun). With no chart in scope the job passes without creating a cluster, so it can be a required check with no `paths:` filter.
2. **Registry logins.** Docker Hub (when `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` are set) and GHCR (with `GHCR_TOKEN` when set, otherwise the job token with `packages: read`) write to the runner's docker config. That becomes one image pull Secret per namespace, added to every ServiceAccount there, including the ones the chart creates; a pod created before its ServiceAccount had it, stuck on an image pull, is recreated. A Secret the chart names in `imagePullSecrets` without rendering it (`regcred`, say) is created from the same config.
3. **Chart tests.** For each chart in scope and each fixture chart of a changed library: `<dir>/tests/test_*.py` run with `python3`, `<dir>/tests/*_test.yaml` run with helm-unittest v1.1.2, pinned by commit.
4. **kind.** Downloaded with retries and checked against `kind_sha256` before `helm/kind-action` runs, because the action downloads with `curl -sSL` and no `-f`: an error page from the release download shows up only as "no properly formatted checksum lines found". The action skips its own download when kind is already in its tool-cache path, and it gets the same `kind_version`.
5. **Install + upgrade.** For each chart, the default install and then one install per mode file (`<install_values_dir>/<chart>.<mode>.yaml`): install, Ready, upgrade in place, then install the baseline's chart with the baseline's values and upgrade it to the pull request's chart. The baseline chart is extracted from the base branch together with its `file://` dependencies (recursively, from the base branch's own `Chart.yaml`), in the repository's layout, so `file://../lerian-common` resolves. Only one release is installed at a time.

### Fork pull requests

A pull request from a fork does not run the install test: the job is skipped (`if: !github.event.pull_request.head.repo.fork`) and the check reports as skipped, which a required check accepts. The job runs the pull request's own chart tests (`tests/test_*.py`) on the 8 vCPU pool, which is self-hosted, and a public repository's fork pull requests must never reach a self-hosted runner. To test a fork's change, bring it onto a branch of the repository, or dispatch the caller with `charts` once it is there.

The script's shallow mode (`--no-hooks`, no waiting, manifests still validated server-side) remains for a run without a pull secret, such as a dry run.

### Values

For a chart `<chart>`, every directory in `values_dirs` except `install_values_dir` contributes `<dir>/<chart>.yaml`, layered in order; `<install_values_dir>/<chart>.yaml` goes on top. A mode install uses `<chart>.<mode>.yaml` in place of `<chart>.yaml`. Absent files are skipped; with none the chart installs with its defaults. The install file holds only the delta a single-node cluster needs (reduced requests, `replicaCount: 1`, env the workload reads at boot), never a fix for a chart defect.

A mode name must be a DNS label: it names the release (`<chart>-<mode>`) and the namespace (`it-<chart>-<mode>`). The baseline upgrade runs for a mode only when its file already exists on the base branch.

### Allow-list

`allow_failure_file` names charts with a known, triaged install failure. A missing file means no entries.

```text
# <chart>[.<mode>] [class]   # reason
tracer readiness      # needs a PostgreSQL kind does not run
reporter              # references KEDA CRDs a bare kind cluster lacks
app.multi-tenant any  # one mode only; `app` alone covers the default install, never its modes
```

| Class | Absorbs |
|-------|---------|
| `any` (or none) | every failure |
| `readiness` | only exit 2: helm's wait timed out and every object of the release's stored manifest exists in the cluster, so a workload never became Ready. The script returns it only after every upgrade leg ran: a readiness timeout is recorded and the in-place and baseline upgrades still run, so a render, admission (a webhook timeout included), hook or upgrade error still fails with 1. After the first timeout the remaining legs skip helm's wait, so the chart costs one wait of the timeout, not one per leg |

A failure that is absorbed is a warning and is listed in the `allowed_failures` output. An allow-listed chart that installs and becomes Ready in deep mode gets a notice to remove its line: the list is a queue of work, not a permanent exemption.

### Licenses

A license-gated chart puts the quoted placeholder `"IT_LICENSE_KEY"` where it takes its license in its values file, and `"IT_LICENSE_KEY_CARADHRAS"` where it bundles Caradhras. The job writes the license over the placeholder in a temporary copy; the values in the repository are never changed.

`CHART_LICENSE_KEYS` is one JSON object, chart directory name to license:

```json
{"plugin-fees": "<license>", "br-ccs": "<license>"}
```

Every value is masked before anything prints, the log names a chart's key as `set` or `empty` and never shows it, and a secret that is not an object of strings fails the job before any install. `CARADHRAS_LICENSE_KEY` is the shared Caradhras license, given to every chart.

The caller builds the object from its own secrets with `format()` and `toJSON()`, which quotes and escapes each value. In `format()`, `{{` and `}}` are a literal `{` and `}`:

```yaml
    secrets:
      CHART_LICENSE_KEYS: >-
        ${{ format('{{"plugin-fees":{0},"br-ccs":{1}}}',
          toJSON(secrets.HELM_CI_LICENSE_KEY_PLUGIN_FEES),
          toJSON(secrets.HELM_CI_LICENSE_KEY_BR_CCS)) }}
```

An unset secret becomes `""`, which reaches the gateway as an empty license, the same as no key.

### Dry run

`dry_run: true` resolves the scope, the modes, the values files and each key's allow-list class, builds dependencies and lists the kinds and names each render would apply, plus whether the baseline upgrade would run. It never logs in, runs no chart tests and creates no cluster; it prints no manifest.

## Usage

### LerianStudio/helm (public)

```yaml
name: Helm Install Test

on:
  pull_request:
  workflow_dispatch:
    inputs:
      charts:
        description: Space-separated chart names to test
        type: string
        default: ""

concurrency:
  group: helm-install-test-${{ github.ref }}
  cancel-in-progress: true

permissions:
  contents: read

jobs:
  install-test:
    permissions:
      contents: read
      packages: read
      pull-requests: read
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-install-test.yml@tier-1
    with:
      charts: ${{ inputs.charts }}
    secrets:
      DOCKERHUB_USERNAME: ${{ secrets.DOCKER_USERNAME }}
      DOCKERHUB_TOKEN: ${{ secrets.DOCKERHUB_IMAGE_PULL_TOKEN }}
      CARADHRAS_LICENSE_KEY: ${{ secrets.HELM_CI_LICENSE_KEY_CARADHRAS }}
      CHART_LICENSE_KEYS: >-
        ${{ format('{{"br-ccs":{0},"br-sisbajud":{1},"br-sta":{2},"plugin-access-manager":{3},"plugin-bc-correios":{4},"plugin-br-bank-transfer":{5},"plugin-br-pix-jd":{6},"plugin-fees":{7}}}',
          toJSON(secrets.HELM_CI_LICENSE_KEY_BR_CCS),
          toJSON(secrets.HELM_CI_LICENSE_KEY_BR_SISBAJUD),
          toJSON(secrets.HELM_CI_LICENSE_KEY_BR_STA),
          toJSON(secrets.HELM_CI_LICENSE_KEY_PLUGIN_ACCESS_MANAGER),
          toJSON(secrets.HELM_CI_LICENSE_KEY_PLUGIN_BC_CORREIOS),
          toJSON(secrets.HELM_CI_LICENSE_KEY_PLUGIN_BR_BANK_TRANSFER),
          toJSON(secrets.HELM_CI_LICENSE_KEY_PLUGIN_BR_PIX_JD),
          toJSON(secrets.HELM_CI_LICENSE_KEY_PLUGIN_FEES)) }}
```

The check now reports as `install-test / Install + upgrade (kind)`: a called workflow's check is named `<caller job> / <job>`. A merge gate that lists required checks by name (`chart-bump-merge.yml`'s `required_checks`, a ruleset) must name it that way; the bare `Install + upgrade (kind)` of the old in-repo workflow no longer appears.

### LerianStudio/helm-boilerplates (internal)

The repository has no Docker Hub pull token and no license secrets, so Docker Hub is pulled anonymously. Its charts' images are private GHCR packages, read with the job token: each package grants the repository read access under its settings' "Manage Actions access". A package that has not answers `denied`, and its pods sit in ImagePullBackOff. (The org secret `HELM_INTERNAL_READ_PACKAGES` is refused by GHCR's login; do not pass it.)

```yaml
name: Helm Install Test

on:
  pull_request:
  workflow_dispatch:
    inputs:
      charts:
        description: Space-separated chart names to test
        type: string
        default: ""

concurrency:
  group: helm-install-test-${{ github.ref }}
  cancel-in-progress: true

permissions:
  contents: read

jobs:
  install-test:
    permissions:
      contents: read
      packages: read
      pull-requests: read
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-install-test.yml@tier-1
    with:
      charts: ${{ inputs.charts }}
```

### LerianStudio/helm-internal (internal)

Same setup as helm-boilerplates: GHCR through the job token, with every private package granting the repository read access, and Docker Hub anonymous. Its charts are many small internal services; start with an allow-list for the ones that need backing services kind does not run.

```yaml
name: Helm Install Test

on:
  pull_request:
  workflow_dispatch:
    inputs:
      charts:
        description: Space-separated chart names to test
        type: string
        default: ""

concurrency:
  group: helm-install-test-${{ github.ref }}
  cancel-in-progress: true

permissions:
  contents: read

jobs:
  install-test:
    permissions:
      contents: read
      packages: read
      pull-requests: read
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-install-test.yml@tier-1
    with:
      charts: ${{ inputs.charts }}
```

### Dry run

```yaml
jobs:
  install-test:
    permissions:
      contents: read
      packages: read
      pull-requests: read
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-install-test.yml@tier-1
    with:
      charts: my-chart
      dry_run: true
```

## Inputs

| Input | Type | Default | Description |
|-------|------|---------|-------------|
| `charts` | string | `""` | Space-separated chart directory names to test instead of the pull request's scope |
| `charts_path` | string | `charts` | Directory holding the charts |
| `values_dirs` | string | `.github/configs/helm-render-values` and `.github/configs/helm-install-values` (newline-separated) | Per-chart values directories: a change there puts the chart in scope; all but `install_values_dir` are layered under the install values, in order |
| `install_values_dir` | string | `.github/configs/helm-install-values` | Per-chart install values (`<chart>.yaml`, `<chart>.<mode>.yaml`), layered last |
| `allow_failure_file` | string | `.github/configs/helm-install-test-allow-failure.txt` | Allow-list of known failures; missing file means none |
| `base_ref` | string | `""` (the repository's default branch) | Branch the upgrade baseline is read from |
| `kind_version` | string | `v0.26.0` | kind release, linux-amd64 |
| `kind_sha256` | string | `d445b44c…835829b` | SHA-256 of `kind-linux-amd64` for `kind_version`; change both together |
| `timeout_minutes` | number | `60` | Job timeout; charts install sequentially |
| `dry_run` | boolean | `false` | Plan and render only: no logins, no chart tests, no cluster |

## Secrets

All optional. The workflow declares them, so map them by name; do not use `secrets: inherit`.

| Secret | Description |
|--------|-------------|
| `DOCKERHUB_USERNAME` | Docker Hub user the cluster pulls with. Without it and `DOCKERHUB_TOKEN`, Docker Hub is pulled anonymously |
| `DOCKERHUB_TOKEN` | Docker Hub read token for that user |
| `GHCR_USERNAME` | GHCR user for `GHCR_TOKEN`. Defaults to the workflow actor |
| `GHCR_TOKEN` | GHCR token with `read:packages`. Without it the job token is used, which reads only the packages this repository was granted. The internal chart repositories pass none: their packages grant them read access instead |
| `CHART_LICENSE_KEYS` | JSON object, chart directory name to CI license, written over `"IT_LICENSE_KEY"` |
| `CARADHRAS_LICENSE_KEY` | CI license written over `"IT_LICENSE_KEY_CARADHRAS"`, for charts that bundle Caradhras |

## Outputs

| Output | Description |
|--------|-------------|
| `has_charts` | `true` when any installable chart was in scope |
| `charts` | Charts in scope, space-separated |
| `allowed_failures` | `<chart>[.<mode>]` keys that failed but are allow-listed, space-separated |

## Required permissions in the caller job

```yaml
permissions:
  contents: read
  packages: read # pull private GHCR images into the cluster
  pull-requests: read # list the pull request's files
```

## Runner

`vars.INSTALL_TEST_RUNNERS || vars.LARGE_RUNNERS || vars.FALLBACK_RUNNERS`. The job needs 8 vCPU: a product chart with its bundled datastores requests about 5.6 CPU, and on a 4 vCPU node its database never schedules, a resource ceiling that reads as a chart defect. Set `INSTALL_TEST_RUNNERS` to move the pool without editing callers. The kind checksum pins linux-amd64; another runner architecture fails the kind step.

## Notes

- **Triggers.** `pull_request` and `workflow_dispatch` (with `charts`). `pull_request_target` is refused: its checkout is the base branch, so the gate would pass without reading the proposal. Outside a pull request, `charts` is required.
- **Credentials.** Checkout uses `persist-credentials: false`, because the chart tests run code the pull request can change. `fetch-depth: 0` fetches every branch during checkout, so the baseline needs no later authenticated fetch, which an internal repository would require.
- **No full sweep.** A change to the workflow, the script or a fixture outside `values_dirs` tests nothing; rerun the charts you care about with `charts`.

## Related

- [`src/test/helm-install-test`](../src/test/helm-install-test/) — the install script and its exit codes
- [`src/config/changed-charts`](../src/config/changed-charts/) — the scope
- [helm-chart-standard](helm-chart-standard.md) — the render gate
- [chart-bump-merge](chart-bump-merge.md) — merges bot chart bumps once required checks pass
