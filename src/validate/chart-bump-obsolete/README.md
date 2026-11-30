<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>chart-bump-obsolete</h1></td>
  </tr>
</table>

Decides whether an open pull request opened by a push bot to bump a Helm chart is **obsolete**: the base branch has moved past it, so every version it proposes is already at or behind the branch's current tip. A bump to `3.1.1` left open while the base moved to `4.0.2`, or a bump to `1.1.1` while the base was set to `1.2.0-beta.1` by hand, is obsolete; merging it would only take the chart back.

[chart-bump-classify](../chart-bump-classify/README.md) cannot see this: it compares a bump with the commit it was opened from, where the bump is still an upgrade. This composite compares it with the tip of `base-branch` as it is now.

The rule fails closed. A bump is obsolete only when every condition below holds; anything unexpected, and any read error, keeps it open (`obsolete=false`). The script (`obsolete.py`) reads the pull request, its files and the chart files at three commits through `gh api`: the merge base of the pull request, its head, and the tip of `base-branch`.

## The rule

A pull request is obsolete only when all of these hold:

| Condition | Kept open when |
|-----------|----------------|
| The pull request is open and targets `base-branch` | It is closed, or targets any other branch |
| Only `<charts-path>/<chart>/Chart.yaml` and `<charts-path>/<chart>/values.yaml` are modified, for one chart | Any other file, an added or removed file, or two charts |
| Every file read means the same to Helm as to the script | A file uses a form PyYAML and Helm may read differently, or does not parse (the strict loader of chart-bump-classify, see its README) |
| Against the merge base, `Chart.yaml` changes only `appVersion` and `description`, and `values.yaml` changes only leaves ending in `image.tag`, none added or removed | Any other change: the bump carries something besides versions, and closing it could lose it |
| The bump proposes at least one version: a changed `appVersion`, or a changed `image.tag` | No version changed |
| Each proposed version exists at the same path on the tip of `base-branch` | The chart, `Chart.yaml`, `values.yaml`, `appVersion` or the `image.tag` path is missing on the tip |
| Both values are SemVer 2.0 (a leading `v` allowed) | Either is not (`latest`, `1.2`, a number) |
| **Every** proposed version is lower than or equal to the tip's, by SemVer precedence | Any one is higher: the bump still brings something |

An empty `image.tag` on either side keeps the bump open: not every template reads an empty tag as the chart's `appVersion` (a migrations image may follow another component's tag), so the version it deploys is not known.

SemVer precedence follows [semver.org](https://semver.org/#spec-item-11): major, minor and patch compare numerically; a pre-release is lower than its release (`1.2.0-beta.1` < `1.2.0`) but higher than any earlier release (`1.1.1` < `1.2.0-beta.1`); pre-release identifiers compare numerically when numeric and lexically otherwise; build metadata is ignored, so `1.2.3+a` equals `1.2.3` (and an equal version is obsolete).

The YAML loader, the leaf walk and the file-shape check are imported from `../chart-bump-classify/classify.py`, so the two composites read a chart the same way. A composite referenced as `LerianStudio/shared-workflows-public/src/validate/chart-bump-obsolete@<ref>` gets the whole repository at that ref, so the sibling composite is always there at the same version.

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `github-token` | GitHub token with pull-requests read and contents read permission | Yes | |
| `pr-number` | Pull request to judge | Yes | |
| `base-branch` | Branch whose current tip the bump is compared with | No | `main` |
| `charts-path` | Directory holding `<chart>/Chart.yaml` and `<chart>/values.yaml`. Leading `./` and trailing `/` are stripped; `.` means charts at the repository root | No | `charts` |

The repository is the one the workflow runs in (`github.repository`).

## Outputs

| Output | Description |
|--------|-------------|
| `obsolete` | `true` when every version the bump proposes is already at or behind the tip of `base-branch`; `false` otherwise, and on any doubt or read error |
| `reason` | One line: the versions and what the base has when obsolete, the first condition that kept it open otherwise |
| `chart` | The chart the pull request bumps. Empty when the verdict was reached before the files were read |
| `head-sha` | The pull request head the verdict is about. Act on the verdict only while the head is still this commit |
| `versions` | JSON list of `{"path", "proposed", "base"}` for an obsolete bump, `[]` otherwise. Example: `[{"path":"Chart.yaml appVersion","proposed":"3.1.1","base":"4.0.2"}]` |

## Behavior

| Situation | Result |
|-----------|--------|
| Every condition holds | ✅ `obsolete=true`, `versions` lists each proposed version and the tip's |
| A condition fails | ✅ `obsolete=false`, `reason` names it |
| An API call fails (other than a file missing on the tip), a file does not parse | ✅ `obsolete=false` with a warning annotation; the step succeeds so a sweep over many bumps goes on |
| `pr-number` is not a number | ❌ step fails with no outputs |

The composite only judges; closing is left to the caller. Between the verdict and the close, the bot may push a newer bump to the same branch: re-read the pull request and act only when its head is still `head-sha`, as [chart-bump-merge](../../../docs/chart-bump-merge.md) does.

## Usage as composite step

```yaml
jobs:
  obsolete:
    name: Close obsolete chart bump
    runs-on: blacksmith-4vcpu-ubuntu-2404
    permissions:
      contents: read
      pull-requests: write
    steps:
      - name: Judge obsolescence
        id: obsolete
        uses: LerianStudio/shared-workflows-public/src/validate/chart-bump-obsolete@tier-1
        with:
          github-token: ${{ github.token }}
          pr-number: ${{ inputs.pr_number }}

      - name: Close
        if: steps.obsolete.outputs.obsolete == 'true'
        env:
          GH_TOKEN: ${{ github.token }}
          PR_NUMBER: ${{ inputs.pr_number }}
          HEAD_SHA: ${{ steps.obsolete.outputs.head-sha }}
          REASON: ${{ steps.obsolete.outputs.reason }}
        run: |
          head=$(gh pr view "$PR_NUMBER" --repo "$GITHUB_REPOSITORY" --json headRefOid --jq .headRefOid)
          [ "$head" = "$HEAD_SHA" ] || exit 0
          gh pr close "$PR_NUMBER" --repo "$GITHUB_REPOSITORY" --comment "Closed as obsolete: $REASON"
```

No checkout is needed: everything is read through the API. The step needs `python3` and PyYAML, both present on the GitHub-hosted Ubuntu runners.

## Usage as reusable workflow

Called by the `chart-bump-merge.yml` reusable workflow in `mode: sweep`, which closes every obsolete bot bump before ticketing the stale ones. The sweep runs it only on `branch_prefix` pull requests, never on the bot's docs pull requests: they propose no version, and this rule keeps any of them open anyway (a `.md` file is outside `Chart.yaml`/`values.yaml`).

## Required permissions

```yaml
permissions:
  contents: read
  pull-requests: read
```

Closing the pull request, which the caller does, needs `pull-requests: write`.

## Tests

```bash
python3 src/validate/chart-bump-obsolete/test.py -v
```
