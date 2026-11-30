<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>chart-bump-classify</h1></td>
  </tr>
</table>

Decides whether a pull request opened by a push bot to bump a Helm chart is a **routine bump**: a version raise inside the same major that may merge on green CI with no human review. Anything else is left for a human.

The rule fails closed. Every condition must hold, and a shape the rule does not expect counts as not routine. The script (`classify.py`) reads the pull request, its files, its commits and the base and head contents of the changed chart files through `gh api`, then writes the verdict to the step outputs and the job summary.

## The rule

A pull request is routine only when all of these hold:

| Condition | Not routine when |
|-----------|------------------|
| With `head-sha` set, the pull request's head and its last commit are `head-sha` | Either is another commit: a push landed after the event the caller is acting on |
| Targets `base-branch` | The base is any other branch (a maintenance line, for example) |
| Title starts with `fix(` and carries no `[legacy` | `feat(` (the sender's signal for new environment variables) or a legacy chart line patch |
| Body carries no note | The body mentions `Attention`, `New environment variables` or `Legacy patch`, or any `New Env Vars` cell of the components table is other than `-` |
| Every commit is `ci-committer`'s | A commit is authored or committed by anyone else, or its signature is not verified by GitHub |
| The commit list read is the whole history | The list is shorter than the pull request's commit count (the API lists at most 250 commits), or it does not end at the pull request head |
| Only `<charts-path>/<chart>/Chart.yaml` and `<charts-path>/<chart>/values.yaml` are modified, for one chart | Any other file, an added or removed file, or two charts |
| Every `Chart.yaml` and `values.yaml` read, base and head, means the same to Helm as to the classifier | The file uses a merge key `<<` (quoted or not), a duplicate key (equal once loaded, `true:` beside `1:` included, or one Helm writes as the same JSON key, `1:` beside `"1":`), an explicit tag (`!!int`, `!!str`), a key that is not a string, integer or boolean, or a plain scalar go-yaml v2 resolves differently from PyYAML: base-60 numbers (`12:00`), `y`/`n`, `0o17`, `09`, timestamps and the like, or any float that is not a plain decimal (`1.5` and `-0.25` pass; `1e3`, `.5`, `1.`, `.inf`, `.1e+999` do not). The reason names the file and the form, for example `values.yaml has an ambiguous YAML 1.1 scalar 12:00` |
| `Chart.yaml` changes only `appVersion` and `description` | `version`, dependencies or any other key changes, a change of type alone included (`false` to `0`) |
| `values.yaml` changes only leaves ending in `image.tag`, none added or removed | Any other leaf changes, a change of type alone included (`1` to `true`), or a key (an empty `[]` or `{}` included) is added or removed; a list turned into a map keyed `"0"`, `"1"`... counts as removed and added keys |
| Every changed version is a plain `X.Y.Z`, strictly higher, same major | A pre-release, a downgrade, a major bump, or no version changed at all |

Helm reads both files through `sigs.k8s.io/yaml`, which runs go-yaml v2; the classifier reads them with PyYAML. Both follow YAML 1.1, but not identically: PyYAML loads `12:00` and `720` as the same number where Helm sees a string and a number, and `y` as a string where Helm sees `true`. A comparison is only sound on a document both read alike, so the classifier loads every file with a strict loader that refuses each form where the two can disagree. Forms both resolve the same way (`yes`/`on`/`off`, `017`, `0x1F`, `1.5`, `4.4.1`) are left alone.

Floats are refused by shape rather than case by case: exponents, overflow, a leading or trailing dot and the `inf`/`nan` spellings are where the two resolvers kept disagreeing, so only a plain decimal is accepted. This is deliberately broader than the known differences; a chart that needs another float spelling goes to a human. Any difference between the two resolvers outside these rules is a known limitation.

An empty `image.tag` stands for the chart's `appVersion`: the bot pinning `""` to exactly the new `appVersion` is compared as that upgrade. Pinning it to any other value is not routine, since not every template defaults an empty tag to `appVersion`.

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `github-token` | GitHub token with pull-requests read and contents read permission | Yes | |
| `pr-number` | Pull request to classify | Yes | |
| `base-branch` | Branch a routine bump must target | No | `main` |
| `charts-path` | Directory holding `<chart>/Chart.yaml` and `<chart>/values.yaml`. Leading `./` and trailing `/` are stripped; `.` means charts at the repository root | No | `charts` |
| `ci-committer` | Login every commit of the pull request must be authored and committed by. No default: an empty value fails the step | Yes | |
| `head-sha` | 40-character commit the verdict is pinned to. Pass the commit the caller will act on (for example the one it merges with `--match-head-commit`), so a later push is never judged in its place. Empty judges the live head | No | `""` |

The repository is the one the workflow runs in (`github.repository`).

## Outputs

| Output | Description |
|--------|-------------|
| `routine` | `true` when the pull request is a routine bump, `false` otherwise |
| `reason` | One line naming the first condition that failed. Empty when `routine` is `true` |
| `chart` | The chart the pull request bumps. Empty when the verdict was reached before the files were read |

## Behavior

| Situation | Result |
|-----------|--------|
| Every condition holds | ✅ `routine=true`, the job summary says it merges when CI is green |
| A condition fails | ✅ step succeeds, `routine=false`, `reason` names the condition |
| `ci-committer` empty, `head-sha` not a 40-character SHA, `pr-number` not a number, an API call fails, a file does not parse | ❌ step fails with no outputs |

A failed step is **not** a verdict. The caller must treat it as "needs a human", the same as `routine=false`:

```yaml
if: steps.classify.outcome == 'failure' || steps.classify.outputs.routine != 'true'
```

## Usage as composite step

```yaml
jobs:
  classify:
    name: Classify chart bump
    runs-on: ${{ vars.GENERAL_RUNNERS || vars.FALLBACK_RUNNERS }}
    permissions:
      contents: read
      pull-requests: read
    outputs:
      routine: ${{ steps.classify.outputs.routine }}
      reason: ${{ steps.classify.outputs.reason }}
    steps:
      - name: Classify
        id: classify
        uses: LerianStudio/shared-workflows-public/src/validate/chart-bump-classify@tier-1
        with:
          github-token: ${{ github.token }}
          pr-number: ${{ github.event.pull_request.number }}
          head-sha: ${{ github.event.pull_request.head.sha }}
          ci-committer: my-release-bot
```

No checkout is needed: everything is read through the API. The step needs `python3` and PyYAML, both present on the GitHub-hosted Ubuntu runners; without PyYAML it fails with a message saying so.

## Usage as reusable workflow

Called by the `chart-bump-automerge.yml` reusable workflow, which tickets every non-routine bump for a human review.

## Required permissions

```yaml
permissions:
  contents: read
  pull-requests: read
```

## Tests

```bash
python3 src/validate/chart-bump-classify/test.py -v
```
