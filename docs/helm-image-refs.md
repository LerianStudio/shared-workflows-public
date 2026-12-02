<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>helm-image-refs</h1></td>
  </tr>
</table>

Pull request gate for a Helm chart repository: blocks a pull request whose chart points at a container image that does not exist in its registry.

`helm lint` and a render gate prove a chart is well-formed; neither checks that the images it renders were ever published. A chart whose migrations tag is inherited from the app tag can bump the app and leave a hook Job pointing at an image nobody built. It renders, lints and publishes clean, then fails on the first pull with `ImagePullBackOff`. This workflow catches that on the pull request.

## Jobs

| Job | Check name | What it does |
|---|---|---|
| `scope` | `Determine chart scope` | Resolves the charts the pull request changes with [`src/config/changed-charts`](../src/config/changed-charts/): from the pull request's file list, not a local diff, with a changed library chart replaced by its `file://` consumers |
| `verify` (matrix) | `images (<chart>)` | Logs in to Docker Hub and GHCR, renders the chart with `<render_values_dir>/<chart>.yaml` and checks every image with [`src/validate/helm-image-refs`](../src/validate/helm-image-refs/). Records a verdict per chart and uploads it as the artifact `image-refs-<chart>` **before** failing |
| `report` | `Report to the pull request` | Downloads every verdict and, with [`src/notify/helm-image-refs-reporter`](../src/notify/helm-image-refs-reporter/), writes the matrix to the run summary and keeps one pull request comment up to date |
| `gate` | `Chart Image Refs` | The stable check for a ruleset. Fails unless both `scope` and `verify` succeeded or were skipped |

Once called, each check is named `<caller job> / <job name>`, where `<caller job>` is the caller job's `name:` or, without one, its id. With the caller below (job id `image-refs`, no `name:`) the checks are:

- `image-refs / Chart Image Refs` — **the one to require**
- `image-refs / images (<chart>)` — one per chart; the name changes per pull request, so it cannot be required
- `image-refs / Determine chart scope`, `image-refs / Report to the pull request`

A repository moving from its own copy of this workflow, where the required check was `Chart Image Refs`, must change the ruleset to the new name in the same change, or the ruleset waits on a check that never reports.

### Properties

- **Run it on every pull request, without a `paths:` filter.** A required check that does not run leaves the pull request pending forever. When no chart changed, `verify` is skipped and the gate still reports success.
- **A dead scope job fails the gate.** It would leave `verify` skipped, which counts as a pass, so the scope result is gated on its own first.
- **The report survives a matrix job that died.** The charts in scope drive the table; a chart whose job never uploaded a verdict is reported as *did not report*, never left out. A run with no artifacts at all still reports.
- **The verdict is uploaded before the job fails.** The verification step runs with `continue-on-error`; the job fails after the upload, from the recorded outcome.
- **Verdicts cannot be planted.** Each verify job writes its verdict under `$RUNNER_TEMP`, outside the pull request's checkout, and uploads that one file. The report refuses a verdict whose file name disagrees with its chart, or a second verdict for the same chart, and reports that chart as not passing.
- **Only verified references read as present.** The report separates present (✅), missing (❌), unverified (⚠️, an inconclusive registry answer) and skipped (⏭️, outside the allowlist), and claims every image exists only when every reference was verified present.
- **The report never blocks.** The gate does not depend on it, and a comment the API refuses becomes a `::warning::`.
- **Forks.** No logins (a fork gets no secrets), and inconclusive registry answers are downgraded to warnings whatever `on_unknown` says: a fork must not be blocked by a credential it was never going to have. No comment either: the table goes to the run summary.
- **Dependabot.** Its pull requests run with a read-only `github.token` and no secrets, and its branch lives in the repository, so the fork check alone would miss it. No comment, summary only.
- **Comment token.** With `APP_ID` and `APP_PRIVATE_KEY`, the comment is posted as that App with a token scoped to this one repository and `pull-requests: write` only. Without them, `github.token` posts it. The sticky comment is updated only when it carries the marker **and** was written by that same identity (`<app-slug>[bot]` or `github-actions[bot]`); otherwise a new one is created.
- **Untrusted values.** Chart names come from directory names in the pull request; they reach shell only through `env:`, and the comment builder renders every field inside a code span.

## Inputs

| Input | Type | Default | Description |
|---|---|---|---|
| `charts_path` | `string` | `charts` | Directory holding the charts |
| `values_dirs` | `string` | `.github/configs/helm-render-values`<br>`.github/configs/helm-install-values` | Newline-separated directories of per-chart values files; a change to `<dir>/<chart>.yaml` puts `<chart>` in scope. A directory that does not exist is ignored |
| `render_values_dir` | `string` | `.github/configs/helm-render-values` | Directory of the `<chart>.yaml` each chart is rendered with; a chart without one renders with its defaults. Always part of change detection, added to `values_dirs` when absent |
| `self_path` | `string` | `''` | Path of the caller workflow; a change to it warns that no chart is verified by it instead of widening the scope |
| `on_unknown` | `string` | `fail` | `fail` or `warn` when a registry answer is inconclusive (auth failure, rate limit, network error) rather than a clear absent. Under `warn` a failed Docker Hub or GHCR login is a warning too, not a job failure. Forks always `warn` |
| `include_dependencies` | `boolean` | `true` | Also verify third-party subchart images. `false` checks only `ghcr.io/lerianstudio` and `docker.io/lerianstudio` |
| `comment_on_pr` | `boolean` | `true` | Post the matrix as a pull request comment; the run summary is written either way |
| `dry_run` | `boolean` | `false` | Print the resolved scope and settings, report every reference and its verdict, and never fail on a missing image. The comment says the verdicts are not enforced |

## Secrets

All optional.

| Secret | Without it |
|---|---|
| `DOCKERHUB_USERNAME`, `DOCKERHUB_TOKEN` | No Docker Hub login: Docker Hub is queried anonymously, whose rate limit can make answers inconclusive (see `on_unknown`) |
| `GHCR_TOKEN` (`read:packages`), `GHCR_USERNAME` | GHCR is logged in with `github.token`, which reads public packages and the private packages that granted this repository access. **A private package it cannot read answers `denied`, which is inconclusive and fails the chart under `on_unknown: fail`**, so a repository whose charts point at private images from other repositories must pass a token that can read them |
| `APP_ID`, `APP_PRIVATE_KEY` | The comment is posted with `github.token` |

## Outputs

| Output | Description |
|---|---|
| `has_charts` | Whether any chart was in scope (`true`/`false`) |
| `charts` | JSON array of the charts in scope |
| `missing` | JSON array of every image reference confirmed absent; `[]` when nothing is missing or no chart was in scope |
| `failed_charts` | JSON array of the charts that did not pass, including any whose job never reported |

`missing` and `failed_charts` come from the report job, so they are `[]` when `scope` failed.

## Permissions

The caller job must grant what the jobs use; a called workflow can only narrow them:

```yaml
permissions:
  contents: read
  pull-requests: write # list the pull request's files, comment
  packages: read       # GHCR with github.token
```

## Usage

A public chart repository, commenting as its App and with its Docker Hub read token:

```yaml
name: Chart Image Refs

on:
  pull_request: # no paths filter: the gate is a required check

permissions:
  contents: read

concurrency:
  group: chart-image-refs-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  image-refs:
    permissions:
      contents: read
      pull-requests: write
      packages: read
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-image-refs.yml@tier-1
    with:
      self_path: .github/workflows/chart-image-refs.yml
    secrets:
      DOCKERHUB_USERNAME: ${{ secrets.DOCKER_USERNAME }}
      DOCKERHUB_TOKEN: ${{ secrets.DOCKERHUB_IMAGE_PULL_TOKEN }}
      APP_ID: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_APP_ID }}
      APP_PRIVATE_KEY: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_PRIVATE_KEY }}
```

Require `image-refs / Chart Image Refs` in the ruleset.

A repository whose charts reference private GHCR images from other repositories can instead have each package grant it read access (package settings, "Manage Actions access") and pass no GHCR secret, as helm-boilerplates and helm-internal do. Otherwise, with no Docker Hub token:

```yaml
jobs:
  image-refs:
    permissions:
      contents: read
      pull-requests: write
      packages: read
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-image-refs.yml@tier-1
    with:
      self_path: .github/workflows/chart-image-refs.yml
    secrets:
      GHCR_USERNAME: ${{ secrets.GHCR_SERVICE_USER }}
      GHCR_TOKEN: ${{ secrets.GHCR_SERVICE_TOKEN }}
      APP_ID: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_APP_ID }}
      APP_PRIVATE_KEY: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_PRIVATE_KEY }}
```

To test a change to this workflow before it is released, pin the pull request branch instead of `@tier-1` (`@feature/<name>`).
