<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>helm-chart-release</h1></td>
  </tr>
</table>

Reusable workflow that releases the Helm charts a push changed. For each chart it runs the gates the chart repository asks for, then one semantic-release scoped to that chart's commits, which bumps `Chart.yaml`, packages the chart, pushes it to OCI and cuts the `<chart>-v<version>` tag. It is the common core of the chart repositories' release pipelines, ported from `LerianStudio/helm`'s `release.yml`.

What differs per repository stays in the caller, as jobs gated on the `published_charts` output: GitOps ([gitops-chart-update](gitops-chart-update.md)), Slack, a gh-pages index, the README version matrix, and the skip of the push bot's own commits. Each of them runs only when a chart was published.

## How it works

1. **Detect.** [`src/config/changed-paths`](../src/config/changed-paths/) lists the charts under `charts_path` the push changed.
2. **Chart lines.** On a `maintenance/<chart>-<X>.<Y>.x` or `hotfix/<chart>-<X>.<Y>.x` branch, only that chart releases, inside the `X.Y.x` range. A branch the caller's trigger accepted but whose name does not parse (`maintenance/midaz-5.x`, a leading zero) is refused rather than released without a range. In `committed` mode the branch's own `.releaserc` must declare the branch exactly once with the same range; in `template` mode the range is appended at release time.
3. **Gates**, per chart, one chart at a time:
   - `helm dependency update` and `helm lint` (with `<chart>/ci/*.yaml` when `lint_ci_values`);
   - the chart standard's render gate ([`src/lint/helm-chart-standard`](../src/lint/helm-chart-standard/), `enable_render_gate`);
   - helm-unittest on `<chart>/tests`, installed from its signed release tarball and checked against a pinned key fingerprint (`enable_unittest`);
   - the image refs check ([`src/validate/helm-image-refs`](../src/validate/helm-image-refs/), `enable_image_refs`);
   - the refusal of a prerelease `appVersion` or image tag (`-alpha`, `-beta`, `-rc`) in a stable chart, unless the chart is in `prerelease_allowlist` (`enable_prerelease_refusal`).
4. **The .releaserc.** semantic-release reads its config from the chart directory only, so it is placed there. See [The .releaserc](#the-releaserc).
5. **Catch-up.** The gates take minutes, and semantic-release refuses to publish when the branch moved since the checkout. Right before it runs, the job fast-forwards to the branch tip when the chart and `catch_up_paths` did not change upstream. A leg that still published nothing while behind the branch fails, so the dropped release is seen (`enable_catch_up`).
6. **Release.** [`cycjimmy/semantic-release-action`](https://github.com/cycjimmy/semantic-release-action) with semantic-release `semantic_version` and pinned plugins. The App token (scoped to this repository's contents) pushes the release commit and the tag; the GPG key signs the commit.
7. **Collect.** Each leg that published records `{name, artifact, version}`; the `collect` job returns them as `published_charts`.

### The .releaserc

`releaserc_source` picks one of two modes.

- **`committed`** (LerianStudio/helm). `releaserc_path` is the whole config, copied into the chart byte for byte. It pushes the package itself, from its `@semantic-release/exec` `prepareCmd`, so `oci_registries` must be empty. Everything in it is relative to the chart directory. A chart line branch carries its own copy, edited when the line was cut.
- **`template`** (helm-boilerplates, helm-internal). `releaserc_path` is a template. The workflow sets `tagFormat` to `<chart>-v${version}`, the `semantic-release-helm3` `chartPath` to `.`, and the `@semantic-release/git` assets to `Chart.yaml`. It replaces the template's `@semantic-release/exec` entry with one whose `prepareCmd` packages the chart and pushes it to every `oci_registries` target, placed right after `semantic-release-helm3`. On a chart line branch it appends `{name: <branch>, range: X.Y.x, channel: X.Y.x}` to `branches`. The template must list `semantic-release-helm3` and `@semantic-release/git`.

In both modes the push happens in `prepare`, before the tag exists: a failed push leaves no tag behind. A `.releaserc*` committed inside a chart is refused, because it would win over the placed one. The package is built from a staged copy without `.releaserc.json` and `package.json`.

### Dry run

`dry_run: true` runs every gate, places the `.releaserc`, and runs semantic-release in dry-run mode, which skips `prepare` and `publish`: nothing is tagged, committed or pushed. Each chart's last and next version go to a notice and the job summary. No leg records a publication, so `published_charts` is `[]` and every caller job gated on it is skipped.

semantic-release releases only from a branch its `.releaserc` lists, so a dry run dispatched from another branch reports that and computes no version. Test from the branch you mean to release from.

## Usage

The caller owns the triggers. The release job holds the App token and the GPG key, so the job that calls this workflow skips the push bot's own release commits, except the merges `chart-bump-merge.yml` marks.

### LerianStudio/helm (public)

```yaml
name: Helm Release

on:
  push:
    branches:
      - main
      - 'maintenance/*.x'
      - 'hotfix/*.x'
    paths-ignore:
      - '**/README.md'
      - '**/CHANGELOG.md'
      - '.github/workflows/**'
      - '.github/configs/**'
      - '**/docs/**'

permissions:
  contents: read

jobs:
  release:
    if: >-
      github.actor != 'lerian-studio-midaz-push-bot[bot]'
      || contains(github.event.head_commit.message, 'Auto-merged-by: chart-bump-automerge')
    permissions:
      contents: read
      packages: write
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-chart-release.yml@tier-1
    with:
      releaserc_source: committed
      enable_image_refs: true
      enable_prerelease_refusal: true
    secrets:
      APP_ID: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_APP_ID }}
      APP_PRIVATE_KEY: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_PRIVATE_KEY }}
      GPG_KEY: ${{ secrets.LERIAN_CI_CD_USER_GPG_KEY }}
      GPG_KEY_PASSWORD: ${{ secrets.LERIAN_CI_CD_USER_GPG_KEY_PASSWORD }}
      GIT_USER_NAME: ${{ secrets.LERIAN_CI_CD_USER_NAME }}
      GIT_USER_EMAIL: ${{ secrets.LERIAN_CI_CD_USER_EMAIL }}
      DOCKERHUB_USERNAME: ${{ secrets.DOCKER_USERNAME }}
      DOCKERHUB_TOKEN: ${{ secrets.DOCKERHUB_IMAGE_PUSH_TOKEN }}

  # README version matrix, Slack and GitOps follow, each gated like this one:
  update-gitops:
    needs: release
    if: ${{ !cancelled() && github.ref == 'refs/heads/main' && needs.release.outputs.has_published == 'true' }}
    # ... reads needs.release.outputs.published_charts
```

### LerianStudio/helm-boilerplates (internal)

```yaml
on:
  push:
    branches: [main, develop, 'maintenance/*.x', 'hotfix/*.x']

permissions:
  contents: read

jobs:
  release:
    if: >-
      github.actor != 'lerian-studio-midaz-push-bot[bot]'
      || contains(github.event.head_commit.message, 'Auto-merged-by: chart-bump-automerge')
    permissions:
      contents: read
      packages: write
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-chart-release.yml@tier-1
    with:
      releaserc_source: template
      oci_registries: oci://ghcr.io/lerianstudio/helm-boilerplates
    secrets:
      APP_ID: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_APP_ID }}
      APP_PRIVATE_KEY: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_PRIVATE_KEY }}
      GPG_KEY: ${{ secrets.LERIAN_CI_CD_USER_GPG_KEY }}
      GPG_KEY_PASSWORD: ${{ secrets.LERIAN_CI_CD_USER_GPG_KEY_PASSWORD }}
      GIT_USER_NAME: ${{ secrets.LERIAN_CI_CD_USER_NAME }}
      GIT_USER_EMAIL: ${{ secrets.LERIAN_CI_CD_USER_EMAIL }}

  update-gitops:
    needs: release
    if: ${{ !cancelled() && github.ref == 'refs/heads/main' && needs.release.outputs.has_published == 'true' }}
    # ... gitops-chart-update.yml with needs.release.outputs.published_charts
```

### LerianStudio/helm-internal (internal)

```yaml
on:
  push:
    branches: [main]
    paths: ['charts/**']

permissions:
  contents: read

jobs:
  release:
    if: >-
      github.actor != 'lerian-studio-midaz-push-bot[bot]'
      || contains(github.event.head_commit.message, 'Auto-merged-by: chart-bump-automerge')
    permissions:
      contents: read
      packages: write
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-chart-release.yml@tier-1
    with:
      releaserc_source: template
      oci_registries: oci://ghcr.io/lerianstudio/helm-internal
      helm_version: v4.2.4
      lint_ci_values: true
      enable_unittest: true
      enable_render_gate: false
    secrets:
      APP_ID: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_APP_ID }}
      APP_PRIVATE_KEY: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_PRIVATE_KEY }}
      GPG_KEY: ${{ secrets.LERIAN_CI_CD_USER_GPG_KEY }}
      GPG_KEY_PASSWORD: ${{ secrets.LERIAN_CI_CD_USER_GPG_KEY_PASSWORD }}
      GIT_USER_NAME: ${{ secrets.LERIAN_CI_CD_USER_NAME }}
      GIT_USER_EMAIL: ${{ secrets.LERIAN_CI_CD_USER_EMAIL }}

  publish-gh-pages:
    needs: release
    if: ${{ !cancelled() && needs.release.outputs.has_published == 'true' }}
    # ... packages and indexes the charts on gh-pages
```

### Dry run

```yaml
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-chart-release.yml@<pr-branch>
    with:
      releaserc_source: template
      oci_registries: oci://ghcr.io/lerianstudio/helm-internal
      dry_run: true
```

## Inputs

| Input | Type | Default | Description |
|---|---|---|---|
| `charts_path` | string | `charts` | Directory holding the charts, one directory at the repository root. Anything but `charts` needs `enable_render_gate: false` |
| `releaserc_source` | string | `committed` | `committed` or `template`; see [The .releaserc](#the-releaserc) |
| `releaserc_path` | string | `.github/configs/.releaserc.json` | The committed config or the template |
| `oci_registries` | string | `""` | `template` only: newline-separated `oci://<host>[/<path>]` targets. Must be empty in `committed` mode |
| `helm_version` | string | `latest` | Helm version for `azure/setup-helm`. Homebrew is the fallback only for `latest` |
| `lint_ci_values` | boolean | `false` | Pass every `<chart>/ci/*.yaml` to `helm lint` |
| `enable_render_gate` | boolean | `true` | Run the chart standard's render gate |
| `render_values_dir` | string | `.github/configs/helm-render-values` | `<chart>.yaml` CI values for the render gate and the image refs check |
| `enable_unittest` | boolean | `false` | Run helm-unittest on `<chart>/tests` and a library chart's `tests/fixture` |
| `unittest_version` | string | `1.1.2` | helm-unittest release |
| `enable_image_refs` | boolean | `false` | Refuse the release when a rendered image does not exist |
| `enable_prerelease_refusal` | boolean | `false` | Refuse a prerelease `appVersion` or image tag in a stable chart |
| `prerelease_allowlist` | string | `.github/configs/prerelease-allowlist.txt` | Charts allowed a prerelease app version, one per line; a missing file lists none |
| `enable_catch_up` | boolean | `true` | Fast-forward before semantic-release, and fail a leg dropped because the branch moved |
| `catch_up_paths` | string | `.github/configs`, `.github/scripts` | Paths, besides the chart, whose upstream change blocks the catch-up |
| `semantic_version` | string | `23.0.8` | semantic-release version |
| `charts` | string | `""` | Dry run only: comma- or newline-separated chart directories to run instead of the ones the push changed |
| `dry_run` | boolean | `false` | Gates and a semantic-release dry run; nothing published |

## Secrets

| Secret | Required | Description |
|---|---|---|
| `APP_ID` | yes | GitHub App whose token, scoped to this repository's contents, checks out and pushes the release |
| `APP_PRIVATE_KEY` | yes | The App's private key |
| `GPG_KEY` | yes | Armored GPG key that signs the release commit |
| `GPG_KEY_PASSWORD` | yes | Its passphrase |
| `GIT_USER_NAME` | yes | Author and committer name of the release commit |
| `GIT_USER_EMAIL` | yes | Author and committer email of the release commit |
| `DOCKERHUB_USERNAME` | no | Docker Hub user, for a `docker.io` target and the image refs check |
| `DOCKERHUB_TOKEN` | no | Its token (push, when Docker Hub is a target) |

GHCR uses the job token (`packages: write`).

## Outputs

| Output | Description |
|---|---|
| `has_charts` | Whether any chart was in scope (`true`/`false`) |
| `charts` | Charts in scope, `[{"name","working_dir"}]` |
| `has_published` | Whether any chart was published; always `false` on a dry run |
| `published_charts` | `[{"name","artifact","version"}]`; `artifact` is the `Chart.yaml` name (`charts/midaz` publishes as `midaz-helm`) |

## Required permissions in the caller job

```yaml
permissions:
  contents: read
  packages: write
```

The release commit and tag are pushed with the App token, not the job token.

## Runner

The release job holds the GPG key and an App token that bypasses the branch ruleset, so it runs on `RELEASE_RUNNERS` (GitHub-hosted, never Blacksmith), then `FALLBACK_RUNNERS`. The detect and collect jobs use `PUBLIC_RUNNERS` in a public repository, then `GENERAL_RUNNERS`, then `FALLBACK_RUNNERS`. Only the organization variables move them. The legs run one at a time, and every release of a branch shares one concurrency group, so two pushes never race on the same branch.

## Notes

- **Smoke test from a dispatch.** A dispatch has no push diff, so detection takes the branch's last commit, which is often a release or pipeline commit with no chart. Pass `charts` with `dry_run: true` to run every gate and semantic-release over the charts you name. `charts` without `dry_run` is refused, so a real release always follows what the push changed.

  ```yaml
  on:
    workflow_dispatch:
      inputs:
        dry_run: { type: boolean, default: true }
        charts: { type: string, default: "" }
  # ...
      dry_run: ${{ github.event_name == 'workflow_dispatch' && inputs.dry_run }}
      charts: ${{ github.event_name == 'workflow_dispatch' && inputs.charts || '' }}
  ```

- A leg that fails does not stop the others (`fail-fast: false`), and `collect` still reports what the others published.
- Each leg's record is the artifact `helm-chart-release-published-<call id>-<chart>`, kept one day. The call id is random per invocation, so two calls in one caller run never read each other's records, and a dry run collects nothing.
- The plugin versions are pinned in the workflow: `semantic-release-monorepo@8.0.2`, `@semantic-release/exec@6.0.3`, `conventional-changelog-conventionalcommits@v7.0.2`.

## Related

- [gitops-chart-update](gitops-chart-update.md): the GitOps step a caller runs on `published_charts`
- [helm-chart-standard](helm-chart-standard.md), [helm-image-refs](helm-image-refs.md), [helm-install-test](helm-install-test.md): the pull request gates of the same repositories
- [release-notes](release-notes.md): GitHub Releases from the chart tags
