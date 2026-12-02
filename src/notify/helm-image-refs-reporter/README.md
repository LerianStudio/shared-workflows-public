<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>helm-image-refs-reporter</h1></td>
  </tr>
</table>

Reports the result of the [`helm-image-refs`](../../../docs/helm-image-refs.md) workflow: reads one verdict file per chart, writes a matrix (chart, images verified, verdict, and every reference checked) to the run summary, and keeps a single pull request comment up to date with it, found by the `<!-- chart-image-refs -->` marker.

It is the report job of that workflow, split out so the builder (`report.js`) is tested (`test.js`, run by `self-pr-validation.yml`). It does not block anything: a comment API failure becomes a `::warning::`, and the gate is a separate job.

## Behavior

- The `expected` list drives the table. A chart in scope with no verdict file (its matrix job died before uploading) is reported as **did not report**, never left out.
- A chart passes only when its verification step succeeded **and** it names nothing missing, so a `dry-run` verification that found absent images still shows them.
- Each reference is shown as present (✅) only when the verdict lists it in `present`; otherwise it is missing (❌), unverified (⚠️) or skipped (⏭️). The "every image exists" line appears only when every reference was verified present.
- A verdict file whose name is not `<chart>.json` for the chart it claims, or a second verdict for the same chart, is refused with a warning and that chart is reported as **conflicting verdicts** (not passing).
- The sticky comment is updated only when it carries the marker **and** its author is `comment-author`; otherwise a new comment is created.
- `can-comment` other than `true` (forks, Dependabot, comments switched off) writes the run summary only.

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `github-token` | Token the comment is posted with (`pull-requests: write`) | No | `${{ github.token }}` |
| `expected` | JSON array of the charts in scope | Yes | — |
| `verdicts-dir` | Directory of `<chart>.json` verdicts | No | `verdicts` |
| `can-comment` | `true` to post or update the comment | No | `true` |
| `comment-author` | Login `github-token` posts as (an App's `<slug>[bot]`); only a marked comment by it is updated | No | `github-actions[bot]` |
| `dry-run` | `true` marks the report as not enforced | No | `false` |

A verdict file is `{"chart", "outcome", "images": [...], "missing": [...], "present": [...], "unknown": [...], "skipped": [...], "has_missing"}`, where `outcome` is the verification step's outcome and the arrays are the `helm-image-refs` composite's outputs.

## Outputs

| Output | Description |
|--------|-------------|
| `missing` | JSON array of every image reference confirmed absent, across all charts |
| `failed-charts` | JSON array of the charts that did not pass, including those that never reported |
| `has-failures` | `true` when at least one chart did not pass |

## Usage as composite step

```yaml
- name: Report
  uses: LerianStudio/shared-workflows-public/src/notify/helm-image-refs-reporter@tier-1
  with:
    github-token: ${{ steps.app-token.outputs.token || github.token }}
    expected: ${{ needs.scope.outputs.charts }}
    can-comment: ${{ github.event.pull_request.head.repo.fork != true }}
```

## Required permissions

```yaml
permissions:
  contents: read
  pull-requests: write
```
