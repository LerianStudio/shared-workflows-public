<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>helm-chart-standard</h1></td>
  </tr>
</table>

Validate every chart under `<root>/charts` of a Helm chart repository against the [Helm Chart Standard](../../../docs/helm-chart-standard.md): static rules (chart type, required files, template naming, README contract, `Chart.lock`, secret and security defaults) or the render gate (`helm dependency build` + `helm template` per chart, with decodable-manifest, dangling-Secret, release-name collapse, ServiceAccount namespace, collapse-host and health-port assertions). The standard lists every rule.

The validator is a Go program in this directory (`validate-helm-charts/`, with its own `go.mod`). The composite sets up Go from that `go.mod` and runs it with `go run`; it holds no chart-specific exception. Exceptions live in the [config file](#config-file) the calling repository owns.

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `root` | Repository root to validate, relative to the workspace; charts are read from `<root>/charts` | No | `.` |
| `mode` | `strict`, `baseline`, `write-baseline` or `render-gate` (see [Modes](#modes)) | No | `strict` |
| `charts` | `render-gate` only. Comma-separated chart names to render; empty renders every chart | No | `` |
| `baseline` | Baseline YAML path, relative to the workspace. Required by `baseline` and `write-baseline`; in `strict`, when set, the baseline must also be empty | No | `` |
| `allow-stale-baseline` | `baseline` only. Pass when baseline entries no longer match a violation (`true`/`false`) | No | `false` |
| `sample-values-dir` | `render-gate` only. Directory, relative to the workspace, holding `<chart>.yaml` CI-only values for charts that need operator input; a missing directory renders every chart with its defaults | No | `.github/configs/helm-render-values` |
| `config` | Chart exceptions [config file](#config-file), relative to the workspace; a missing file means no exceptions | No | `.github/configs/helm-chart-standard.yml` |

An input that does not apply to the chosen mode (`charts` outside `render-gate`, `allow-stale-baseline: true` outside `baseline`) fails the step instead of being ignored.

## Modes

| Mode | Fails when |
|------|------------|
| `strict` | Any chart violates a static rule, or `baseline` is set and not empty |
| `baseline` | A violation is not recorded in `baseline`, or a `baseline` entry no longer matches a violation (unless `allow-stale-baseline: true`) |
| `write-baseline` | Never on violations: writes the current ones to `baseline`. Used to compute a baseline from another tree, for example a maintenance line's base commit |
| `render-gate` | Any selected chart fails to build or render, or a render assertion fails |

## Requirements

- **Helm** on `PATH` for `render-gate`. The composite does not install it; add [`azure/setup-helm`](https://github.com/Azure/setup-helm) before this step. The static modes do not need it.
- **Network** for `render-gate` on charts with remote dependencies (`helm dependency build` fetches them; each fetch is retried with backoff).
- The checkout must contain the charts; `fetch-depth` does not matter to the validator.

The composite runs `actions/setup-go`, which leaves its Go first on `PATH` for the rest of the job. Run this step after any step that needs a different Go.

## Config file

A YAML file the calling repository owns, by default `.github/configs/helm-chart-standard.yml`. Every key is optional and holds a list of strings. **An unknown top-level key, an entry that does not have the expected form, a duplicated entry or a second YAML document fails the run**, so a misspelled list name cannot silently waive nothing. A missing file means no exceptions.

| Key | Entry form | Exempts |
|-----|------------|---------|
| `credential_default_waivers` | `<chart>:<dotted values path>` | A non-empty credential default in `values.yaml` or `values-template.yaml` from the `default-credential` rule |
| `configmap_key_waivers` | `<chart>:<ConfigMap data key>` | A ConfigMap template key whose name reads as a credential but whose value is not one, from the `secret-in-configmap` rule |
| `external_secrets` | `<Secret name>` | A Secret a render references without rendering it (provisioned out of band by the operator or a subchart's controller), from the dangling-secret assertion. The name is as it appears in the render gate's output, where the release name is the chart name |
| `dangling_host_waivers` | `<chart>:<ConfigMap data key or container env name>` | One host-carrying key of one chart from the collapse-host assertion. A queue of known defects, not a permanent exemption: fix the chart and delete the entry |

Every entry carries a comment with its reason:

```yaml
# .github/configs/helm-chart-standard.yml
credential_default_waivers: []

configmap_key_waivers:
  # Selects the secret manager the credentials are read from ("aws" or "vault");
  # the credentials themselves never pass through the chart.
  - my-plugin:SECRETS_BACKEND

external_secrets:
  # The chart README tells the operator to create this Secret before install;
  # the chart only reads it through secretKeyRef.
  - my-collector-api-key

dangling_host_waivers:
  # Builds the host as "<release>-postgresql-primary" by hand; fixed in the chart's
  # own change by resolving the name through the collapse-aware helper.
  - my-service:POSTGRES_HOST
```

## Usage as composite step

```yaml
jobs:
  helm-chart-standard:
    runs-on: blacksmith-4vcpu-ubuntu-2404
    permissions:
      contents: read
    steps:
      - name: Checkout
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false

      - name: Validate chart standard
        uses: LerianStudio/shared-workflows-public/src/lint/helm-chart-standard@tier-1
        with:
          mode: strict
          baseline: .github/configs/helm-chart-standard-baseline.yaml

      - name: Setup Helm
        uses: azure/setup-helm@2f5e7bc67f1f9972ab16657bb795f36d8f04de0e # v5.1.0

      - name: Render chart templates
        uses: LerianStudio/shared-workflows-public/src/lint/helm-chart-standard@tier-1
        with:
          mode: render-gate
          charts: ""   # every chart; or a comma-separated list of the charts a PR touched
```

A maintenance line held to "no new violations" against its base commit:

```yaml
      - name: Checkout base commit
        shell: bash
        env:
          BASE_SHA: ${{ github.event.pull_request.base.sha }}
        run: git worktree add --detach "$RUNNER_TEMP/base" "$BASE_SHA"

      - name: Record base violations
        uses: LerianStudio/shared-workflows-public/src/lint/helm-chart-standard@tier-1
        with:
          root: ${{ runner.temp }}/base
          mode: write-baseline
          baseline: ${{ runner.temp }}/base-baseline.yml

      - name: Validate against the base
        uses: LerianStudio/shared-workflows-public/src/lint/helm-chart-standard@tier-1
        with:
          mode: baseline
          baseline: ${{ runner.temp }}/base-baseline.yml
          allow-stale-baseline: "true"
```

Paths are relative to the workspace; an absolute path (as above) is used as given. Violations are recorded relative to `root`, so two trees compare path for path. To test a change before release, pin the pull request branch instead of `@tier-1`.

## Usage through its reusable workflow

[`helm-chart-standard.yml`](../../../docs/helm-chart-standard.md#reusable-workflow) runs this composite as a pull request gate: strict or "no new violations" on a chart line, then the render gate scoped to the pull request's charts. Prefer it to wiring the modes by hand:

```yaml
jobs:
  standard:
    permissions:
      contents: read
      pull-requests: read
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-chart-standard.yml@tier-1
    with:
      baseline: .github/configs/helm-chart-standard-baseline.yaml
```

## Development

```bash
cd src/lint/helm-chart-standard
go vet ./...
go test ./...      # render-gate tests need helm on PATH; they fail without it when CI is set
bash test.sh       # input handling of run.sh, with go and helm stubbed
```

The tests run against fixture repositories under `validate-helm-charts/testdata/`, never against a real chart repository: `clean/` passes every rule with its `config.yml` and needs every list in it, and `dirty/` breaks every static rule. The render-gate fixtures build offline (a `file://` library dependency and a local stub subchart named like a Bitnami datastore).

## Required permissions

```yaml
permissions:
  contents: read
```
