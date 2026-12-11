<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>Chart Bump Checks</h1></td>
  </tr>
</table>

Reads the CI checks of a pull request and reports one verdict: `green`, `pending` or `failed`.

It is the CI read in front of an automated merge. `chart-bump-merge.yml` runs it twice: once to
decide, and again right before `gh pr merge --admin`, so a check re-run since the first read cannot
be merged over. A ruleset bypass skips the required checks, which leaves this read as the only CI
gate, so every doubtful case comes out `pending` rather than `green`.

## How the verdict is reached

| Situation | Verdict |
|---|---|
| Any check (except an ignored one) failed or was cancelled | `failed` |
| `head-sha` is set and the latest check run of a name at `head-sha` (not ignored) completed with a conclusion other than `success`, `neutral` or `skipped` (`failure`, `cancelled`, `timed_out`, `action_required`, `stale`...), even if `gh pr checks` still shows an older pass of that name | `failed` |
| A required check is absent, skipped, pending or anything other than passed | `pending` |
| `head-sha` is set and the latest check run of a required check's name at `head-sha` is anything but completed as `success` (a `skipped` or `neutral` latest run included), even if `gh pr checks` shows it passed | `pending` |
| A check that is not in `non-blocking-pending` is still pending | `pending` |
| `gh pr checks` failed or returned nothing three times in a row (5 s apart); the warning and `detail` carry the last line `gh` printed on stderr | `pending` |
| `head-sha` is set and the pull request head, read before and after the checks, is not `head-sha` both times | `pending` |
| `head-sha` is set and a check run at `head-sha` that is not ignored or non-blocking is not completed (a queued re-run included), or the check runs cannot be read | `pending` |
| Otherwise | `green` |

- **`ignored-checks`** are left out entirely, before any rule runs. Pass the jobs of the calling
  workflow itself: they are pending while it runs and would otherwise wait on themselves forever.
  A check matches an entry when its name equals the entry or ends with `" / <entry>"`: GitHub names
  the job of a called workflow `<calling job id> / <job name>`, so `Merge routine bump` also covers
  `merge / Merge routine bump`.
- **`head-sha`** pins the verdict to one commit. `gh pr checks` reads the checks of the live head,
  so without it a push between the event and the read would be judged in its place. With it, the
  pull request head is read before and after the checks, and the verdict is `pending` (detail
  `Head of #N moved: ...`) unless both reads are `head-sha`. The latest check run of every name at
  `head-sha` is read too (`check-runs?filter=latest`, the API default, passed explicitly), and that
  read is authoritative for check runs: `gh pr checks` keeps the completed run over a queued re-run
  of the same check ([cli/cli#14371](https://github.com/cli/cli/issues/14371)), and a re-run that
  completes as a failure between the two reads would otherwise lose to the old pass. So a latest run
  that failed or was cancelled is `failed`, one not completed is `pending`, and a required check
  passes only when `gh pr checks` says so and its latest run, if it has one, completed as `success`.
  A required check with no check run at `head-sha` (a commit status) follows `gh pr checks` alone.
  A required check whose latest run is `skipped` or `neutral` stays `pending`, as a required check
  `gh pr checks` reports skipped does: skipping is not passing. The token needs `checks: read`.
- **`non-blocking-pending`** checks may still be pending at `green`, but their failure still blocks.
  Use it for slow advisory checks you do not want to wait for.
- Failure wins over pending: a pull request with one failed and one pending check is `failed`.

## It fails closed

An input that cannot produce a trustworthy verdict stops the step instead of returning one:

- `pr-number` that is not a positive integer;
- `required-checks` that is empty or only whitespace (it would let a pull request whose checks are
  all queued come out `green`);
- `ignored-checks` or `non-blocking-pending` that is not a JSON list of strings;
- `head-sha` that is neither empty nor a 40-character lowercase SHA;
- a script that exits non-zero or ends without one of the three verdicts.

A failed step sets no output. The caller treats that the way it treats `failed` or `pending`: no merge.

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `github-token` | Token that reads the checks. Needs `checks: read`, `actions: read`, `statuses: read` and `pull-requests: read`: without `actions: read` and `statuses: read`, `gh pr checks` fails in a private or internal repository and every read is `pending`. | Yes | — |
| `pr-number` | Pull request whose checks are read. | Yes | — |
| `required-checks` | Newline-separated check names that must exist and pass. | Yes | — |
| `ignored-checks` | JSON list of check names left out entirely. | No | `[]` |
| `non-blocking-pending` | JSON list of check names that may still be pending; a failure still blocks. | No | `[]` |
| `head-sha` | Commit the verdict is pinned to; any other head before or after the read is `pending`. Empty reads the live head. | No | `''` |

The repository read is `github.repository`.

## Outputs

| Output | Description |
|--------|-------------|
| `verdict` | `green`, `pending` or `failed`. |
| `detail` | One line: `Checks failed: a,b`, `Not yet. Required not passed: x; . Pending: y`, `All checks green.`, `Could not read the checks of #N`, or `Head of #N moved: expected <sha>, read <sha> before and <sha> after the checks`. |

## Usage

```yaml
- name: Evaluate checks
  id: checks
  uses: LerianStudio/shared-workflows-public/src/validate/chart-bump-checks@v1
  with:
    github-token: ${{ github.token }}
    pr-number: ${{ steps.pr.outputs.number }}
    head-sha: ${{ inputs.head_sha }}
    required-checks: |
      Lint
      Install test
    ignored-checks: '["Classify chart bump","Notify Severino","Merge routine bump"]'

- name: Escalate a failed bump
  if: steps.checks.outputs.verdict == 'failed'
  env:
    DETAIL: ${{ steps.checks.outputs.detail }}
  run: echo "CI failed: ${DETAIL}"
```

The calling job runs on any runner with `gh` and `jq`; no checkout is needed.

Required checks are matched by name only: any check run or commit status with that name counts,
whichever app or workflow reported it.

## Local test

```bash
python3 src/validate/chart-bump-checks/test.py -v
```

49 cases against a stubbed `gh` and real `jq`: the 11 verdict cases of the original `helm` suite and
2 for the `" / <entry>"` form of an ignored name, run against `checks.sh`; 22 for the `head-sha` pin
(a head that moved before or during the read, an unreadable head, an unpinned read, a queued re-run
of a passed check, a failure beside an unfinished run, unfinished ignored or non-blocking runs,
unreadable or malformed check runs, the `filter=latest` read, a re-run that completed as failure,
cancelled or any other unsuccessful conclusion after a pass, a failure listed once, a failed
non-blocking run, an ignored failing run, a required check whose latest run is skipped or neutral,
and a required check with no run at the head); and 14 that run
the shipped `action.yml` step and read `GITHUB_OUTPUT` (each verdict with its detail, the unreadable
read, the defaults, the pinned and moved head, every refused input, and a script that crashes or
ends without a verdict).
