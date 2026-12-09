<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>helm-install-test</h1></td>
  </tr>
</table>

Installs one Helm chart into the current kube context, waits for it to become Ready, upgrades it in place, then installs the chart as it exists on a baseline ref and upgrades that release to the working tree's chart. The API server validates every manifest server-side, so this catches what `helm template` renders happily: invalid field values, unknown API versions, immutable-field changes on upgrade, an image tag nobody published, a probe that never passes.

The work is [`install-test.sh`](install-test.sh). The [`helm-install-test.yml`](../../../docs/helm-install-test.md) reusable workflow calls this composite with no `chart-dir` to get the script's path, then runs it once per chart and mode so it can apply the allow-list to each.

## Modes

| Mode | When | What it proves |
|------|------|----------------|
| deep | `pull-secret` is set and the runner's docker config exists | Hooks run and `--wait` holds until every pod is Ready |
| shallow | otherwise (a fork pull request never logs in) | `--no-hooks`, no waiting; manifests are still validated server-side |

The pull secret is built from the runner's docker config, so one Secret covers every registry the job logged in to. It is added to the `imagePullSecrets` of every ServiceAccount in the namespaces the chart renders, so no chart has to expose a value for it. A watcher keeps doing that while helm runs, for the ServiceAccounts the chart itself creates, and recreates a controller-owned pod with no pull secrets that is stuck on an image pull because it was created first. A Secret the chart names in `imagePullSecrets` but does not render (`regcred`, say) is created from the same config. Failures are warnings, never silent.

## Values

Without an explicit values file, each `base-values-dirs` entry's `<chart>.yaml` is layered first, in order, then `<install-values-dir>/<chart>.yaml`, or `<chart>.<mode>.yaml` in its place for a mode. Absent files are skipped. A mode name must be a DNS label, since it names the release (`<chart>-<mode>`) and the namespace (`it-<chart>-<mode>`).

The baseline chart is extracted from `base-ref` with its `file://` dependencies, recursively and in the repository's layout, so `file://../lib` resolves. It is installed with the values files as they exist on `base-ref`, read from git, so a file the pull request added or changed never reaches the old chart. A chart absent on `base-ref` skips the baseline upgrade, and so does a mode whose file is absent there.

A values file may hold the quoted placeholders `"IT_LICENSE_KEY"` and `"IT_LICENSE_KEY_CARADHRAS"`; the script writes `license-key` and `license-key-caradhras` over them in a temporary copy, an explicit values file included.

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | Installed, Ready, upgraded in place and from the baseline (or a library chart, skipped) |
| 1 | Any other failure: render, admission, hook, immutable field, dependency build, or an install that left no object of the release's stored manifest in the cluster (namespaced or cluster-scoped) |
| 2 | Helm's wait timed out and every object of the release's stored manifest exists in the cluster: a workload never became Ready. A webhook or API timeout before that is 1. The only failure an allow-list entry of class `readiness` absorbs |

The script also answers two questions without a cluster: `install-test.sh --variants <chart>` lists the chart's modes and `install-test.sh --allow-class <chart>[.<mode>]` prints its allow-list class.

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `chart-dir` | Chart directory relative to the repository root. Empty only outputs the script path | No | `""` |
| `mode` | Mode variant to install | No | `""` |
| `install-values-dir` | Per-chart install values, layered last | No | `.github/configs/helm-install-values` |
| `base-values-dirs` | Newline-separated directories whose `<chart>.yaml` is layered first | No | `.github/configs/helm-render-values` |
| `base-ref` | Git ref of the upgrade baseline, present locally | No | `origin/main` |
| `allow-failure-file` | Allow-list file the failure hint points at | No | `.github/configs/helm-install-test-allow-failure.txt` |
| `pull-secret` | Image pull Secret name; empty runs shallow | No | `""` |
| `license-key` | Value for the `"IT_LICENSE_KEY"` placeholder (a secret) | No | `""` |
| `license-key-caradhras` | Value for the `"IT_LICENSE_KEY_CARADHRAS"` placeholder (a secret) | No | `""` |
| `dry-run` | Resolve values, build dependencies and list what a render would apply; no cluster | No | `"false"` |

## Outputs

| Output | Description |
|--------|-------------|
| `script` | Absolute path of `install-test.sh` |

## Usage as composite step

Needs `helm`, `kubectl`, `git` with the baseline ref fetched, and a cluster in the current kube context.

```yaml
jobs:
  install:
    runs-on: blacksmith-4vcpu-ubuntu-2404
    permissions:
      contents: read
      packages: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
          persist-credentials: false

      - uses: azure/setup-helm@2f5e7bc67f1f9972ab16657bb795f36d8f04de0e # v5.1.0

      - uses: helm/kind-action@a1b0e391336a6ee6713a0583f8c6240d70863de3 # v1.12.0

      - name: Install + upgrade
        uses: LerianStudio/shared-workflows-public/src/test/helm-install-test@tier-1
        with:
          chart-dir: charts/my-chart
          base-ref: origin/main
```

## Usage through its reusable workflow

```yaml
jobs:
  install-test:
    permissions:
      contents: read
      packages: read
      pull-requests: read
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-install-test.yml@tier-1
    secrets:
      DOCKERHUB_USERNAME: ${{ secrets.DOCKER_USERNAME }}
      DOCKERHUB_TOKEN: ${{ secrets.DOCKERHUB_IMAGE_PULL_TOKEN }}
```

The reusable workflow declares its secrets, so map them by name rather than `secrets: inherit`. [`docs/helm-install-test.md`](../../../docs/helm-install-test.md) has the full caller, the license secret and the allow-list.

## Required permissions

```yaml
permissions:
  contents: read
  packages: read # only to pull private GHCR images
```

## Tests

`test.sh` covers what needs no cluster: argument handling, mode discovery, allow-list parsing, values layering, license placeholders, mode selection, the readiness exit class, the object count from the release manifest, the pull-credential helpers, the baseline plan and the baseline tree with its `file://` dependencies.

```bash
bash src/test/helm-install-test/test.sh
```
