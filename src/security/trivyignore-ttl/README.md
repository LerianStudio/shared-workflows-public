<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>trivyignore-ttl</h1></td>
  </tr>
</table>

Composite action that reports the expiry state of every entry in a Trivy ignore file. It reports only and never fails the step. The caller decides whether overdue entries block or warn: [`pr-security-scan`](../../../docs/pr-security-scan.md#ignore-file-ttl) blocks when the `TRIVYIGNORE_TTL_ENFORCE` variable is `true`.

Trivy stops applying an entry on its expiry date and says nothing. The finding comes back if it is still there, and an entry whose finding is gone stays in the file for good. This check lists each entry with its expiry date and how long ago it passed.

Both formats Trivy reads are supported:

```text
# .trivyignore
CVE-2024-12345 exp:2026-12-31
```

```yaml
# .trivyignore.yaml
vulnerabilities:
  - id: CVE-2024-12345
    paths:
      - "go.mod"
    statement: no fixed version upstream
    expired_at: 2026-12-31
```

| Status | Meaning |
|---|---|
| `active` | Expires in the future |
| `expired` | Expired fewer than `grace-days` days ago. A `::warning::` on the entry's line |
| `overdue` | Expired `grace-days` days ago or more, or an expiry not in the canonical form (below). A `::warning::` on the entry's line; `has-overdue` is `true` |
| `no-ttl` | No expiry date (or a YAML `null`): the exemption never ends. Counted only |

An entry counts as expired from the instant Trivy stops applying it (`ExpiredAt.Before(now)`): a date at midnight UTC that day, a timestamp at the moment it names, so a timestamp later today is still active. Days overdue are counted in UTC days.

**Canonical expiry form.** The check reads one spelling per format: `exp:YYYY-MM-DD` in `.trivyignore`, and in `.trivyignore.yaml` an unquoted, untagged `expired_at` that is either `YYYY-MM-DD` or a full RFC 3339 timestamp (`2027-01-31T10:00:00Z`, `2027-01-31T10:00:00+02:00`). Any other spelling — quoted (`"2027-01-31"`), tagged (`!!str`, `!!timestamp`), a block scalar, one-digit fields, a space before the time — is reported as an unreadable date, so overdue, even where Trivy's Go decoder would read it. This is deliberate: it fails closed instead of tracking every form the decoder accepts, and the fix is to write the date as `YYYY-MM-DD`.

## Inputs

| Input | Description | Required | Default |
|---|---|:---:|---|
| `ignore-file` | Ignore file, relative to the workspace — the same value given to the Trivy scans. Empty checks `.trivyignore` at the repository root when present, the file Trivy reads by default | No | `''` |
| `grace-days` | Days an entry may stay expired before it is overdue. Empty or not a whole number uses `30`; `0` makes every expired entry overdue | No | `30` |
| `app-name` | Names the findings file `trivyignore-ttl-<app-name>.json` | No | `app` |

## Outputs

| Output | Description |
|---|---|
| `has-overdue` | `true` when any entry is overdue |
| `overdue-count` | Number of overdue entries |
| `expired-count` | Number of entries expired within the grace period |
| `invalid-count` | Overdue entries counted because their expiry is not in the canonical form, not because it passed (included in `overdue-count`); the fix is to rewrite the date |
| `no-ttl-count` | Number of entries without an expiry date |
| `grace-days` | Grace period applied, after validation |
| `checked-file` | Ignore file that was checked; empty when there was none |
| `findings-file` | JSON findings file, written to a fresh directory under `RUNNER_TEMP` (never the workspace), read by [`pr-security-reporter`](../pr-security-reporter/) |

## Usage as a composite step

```yaml
jobs:
  ttl:
    runs-on: blacksmith-4vcpu-ubuntu-2404
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false

      - name: Ignore-file TTL
        id: ttl
        uses: LerianStudio/shared-workflows-public/src/security/trivyignore-ttl@tier-1
        with:
          ignore-file: .trivyignore.yaml
          grace-days: ${{ vars.TRIVYIGNORE_TTL_GRACE_DAYS }}

      - name: Block on overdue entries
        if: steps.ttl.outputs.has-overdue == 'true'
        run: exit 1
```

## Usage through its reusable workflow

The check already runs inside [`pr-security-scan`](../../../docs/pr-security-scan.md#ignore-file-ttl) (and the PR validation workflows that call it). It reads the same `ignore_file` the scans use:

```yaml
jobs:
  security:
    uses: LerianStudio/shared-workflows-public/.github/workflows/pr-security-scan.yml@tier-1
    with:
      ignore_file: .trivyignore.yaml
    secrets: inherit
```

Set `TRIVYIGNORE_TTL_ENFORCE=true` and, optionally, `TRIVYIGNORE_TTL_GRACE_DAYS` as repository or organisation Actions variables to block the merge on overdue entries.

## Required permissions

```yaml
permissions:
  contents: read
```

## Testing

```bash
python3 -I src/security/trivyignore-ttl/test.py
```

The YAML format is read with PyYAML (`yaml.compose`), so every layout Trivy's decoder accepts is read the same way and each entry keeps its own line. The composite installs the distribution package `python3-yaml` when the runner image lacks it; if it cannot, or the file is not valid YAML, the check reports the file as unreadable (`status: error` in the findings file), and `pr-security-scan` shows the stage as a scan error that never blocks.
