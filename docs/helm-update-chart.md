<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>helm-update-chart</h1></td>
  </tr>
</table>

Reusable workflow that consumes the dispatch payload produced by [dispatch-helm](dispatch-helm.md) and opens a PR on the Helm chart repository with the new component versions.

It sets `Chart.yaml` `appVersion` to the highest component version, unless the payload carries `update_app_version: false`: then a release of a secondary component bumps image tags only, and the check that refuses to roll the mainline `appVersion` back is skipped for it.

The Slack notification is two messages: the update card, and a Severino mention that becomes a review ticket. The mention goes to `slack_channel` / `SLACK_CHANNEL_DEVOPS` through the [`severino-ticket`](../src/notify/severino-ticket/README.md) composite: one ticket per PR, the `needs-human-review` and `severino-ticket-sent` labels on the PR and, with `ticket_classification` / `ticket_agent`, the label reply and the agent tag in the ticket thread. A legacy patch carries `Reason: legacy patch for the <branch> maintenance line`. Only a run that resolved to a maintenance line sends the ticket, and only with a bot mention. A mainline PR (`main`, `develop` or any other `base_branch`) gets no ticket here: mainline review tickets belong to [chart-bump-automerge](chart-bump-automerge.md) and [chart-bump-merge](chart-bump-merge.md), which ticket only a bump that needs a human, so the `needs-human-review` label never keeps a routine bump off auto-merge. A caller without those workflows gets no mainline ticket. A failed ticket never fails the run. The card, and the failure card of a run that opened no PR, go to `slack_notification_channel` / `SLACK_CHANNEL_DEVOPS_NOTIFICATIONS` when one is set, and to the same channel as the mention otherwise.

For every component it updates the image tag in `values.yaml` — `<values_key>.image.tag` for the usual nested layout, or the root `image.tag` for a chart annotated `lerian.studio/chart-type: single-service` that keeps its image at the values root (a stray top-level `<values_key>:` block from older runs is removed) — sets `Chart.yaml` `appVersion` to the highest component version, wires newly detected environment variables into the component's ConfigMap or Secret (see below), and optionally refreshes the README compatibility matrix. It does not push chart updates directly to the base branch — the result is always a PR. The one write outside a PR is seeding a new legacy chart line branch (see below).

The payload's `env_vars` list what is new to the app release, not to the chart, so a variable the chart already renders for that component is skipped: one named in the component's templates (`templates/<values_key>/`, or the chart's top-level manifests when there is no such directory; for a component wired through a root `templates/configmap.yaml` (below), every template of the chart except the subdirectories named after another component's values key, such as flowker's `templates/worker/`, so a workload under `templates/all/` counts), or in a named template they include, directly or through other helpers, from the chart or from a library chart it depends on that lives in the same `charts_path` (e.g. `lerian-common`). This is judged on the chart as it was before the run, so a line the run wrote earlier for one component never makes another component look wired. The same variable is also never written twice into one template file: a component that would repeat a line this run already added there, or allowlist that key in the same root ConfigMap, logs `this run already added it` and is not listed. Comments don't count, and neither does a helper the component never includes, so a variable only such a helper mentions is still added and flagged. Only the variables actually added as a template line reach the PR's "New Env Vars" column; the ones made settable through an allowlist are listed apart (below). A sensitive variable gets no generated `secret.yaml` when the component already has a `secrets.yaml`, or when the chart does not define `<chart name>.fullname` and `<chart name>.labels`, which that template includes; the run warns instead, and the variable is wired by hand.

### Where a new env var goes

The workflow resolves one target per component, from its values key, and only then looks at the file:

| Scope | When | What it does |
|---|---|---|
| `dir` | `templates/<values_key>/` exists | The path the workflow has always used: `templates/<values_key>/configmap.yaml` (or `secret.yaml` for a sensitive variable) above the `# Extra Env Vars` (`# Extra Secret Vars`) marker. A root file is never looked at, even when this directory has no ConfigMap. |
| `root` | no such directory, and `templates/configmap.yaml` reads the component: `.Values.<values_key>` followed by a character that cannot continue the key, or `index .Values "<values_key>"` (comments do not count) | One of the two root modes below. |
| `none` | anything else | The variable is not wired (below). |

The values reference follows the key: `.Values.<key>` for an identifier (`flowker`, `a.b`), `(index .Values "<key>")` for a hyphenated one (`system-facts`, `bc-correios`; `.Values.system-facts` does not parse). A key neither form can express (`a.b-c`, say) cannot be referenced from a template: root marker mode refuses it, no `secret.yaml` line is written for it (the run warns that the key cannot be referenced, and the variable is reported as not wired), and a directory-path ConfigMap line keeps the plain `.Values.<key>` form it always had. On the directory path a hyphenated key now gets the index form in both the ConfigMap and the Secret line: the `.Values.bc-correios.configmap.KEY` line this path wrote before does not parse, so this is an intentional fix, not a change a working chart can observe.

**Root marker mode.** The root ConfigMap has no range over `<values_key>.configmap` and exactly one `  # Extra Env Vars` line (two-space indent; text after the marker is kept, as in `# Extra Env Vars (must be a map of key: value pairs)`). The line goes directly above it, the same line the directory path writes:

```yaml
  NEW_FLAG: {{ .Values.flowker.configmap.NEW_FLAG | default "on" | quote }}
  NEW_FLAG: {{ (index .Values "system-facts").configmap.NEW_FLAG | default "on" | quote }}
```

It is refused, with a `::warning::` naming the file and the reason, when the file has no marker or several, when `values.yaml` has no `<values_key>.configmap` map (the line would be a nil-pointer error), when the file ranges over or writes out the whole `<values_key>.configmap` (the key would render twice), when the marker sits inside a `with`, `range`, `define` or `block` (the dot is no longer the chart context; `if` and `else` keep it), when the YAML document (between `---` separators) that holds the marker does not read the component, when the name is not a plain identifier, or when it looks like a credential (the chart-standard lint's rule for a ConfigMap key; reported with target `secret`, as in passthrough mode). Ranging over the map covers a `range` over it, a `with` on it whose body ranges over or `toYaml`s the dot, a `.configmap` inside a `with` on the component (`with .Values.<key>`, `with $.Values.<key>`, or a variable bound to it) that is ranged over or `toYaml`ed, `toYaml` of it as an argument or a pipeline stage, the `(.Values.<key>).configmap` and `dig` forms, and a range clause split over lines; passing the map to `include` or `dict` for a single-key lookup is not ranging. The default is written as a Go string literal, so `"` and `\` in a value survive. If `values.schema.json` allowlists the ConfigMap keys, the key is added there too; if the allowlist cannot be extended safely (below), the variable is refused rather than left unsettable.

**Root passthrough allowlist mode.** The root ConfigMap renders every key of `<values_key>.configmap` through a two-variable `range` that emits `{{ $key }}:` (an "escape hatch" after the explicit lines). The workflow never writes a template line there: it would render the key a second time as soon as an operator sets it. Instead the key is added to the `values.schema.json` allowlist (`properties.<values_key>.properties.configmap.propertyNames`), so `--set <values_key>.configmap.KEY=...` is accepted and the escape hatch renders the key when it is set. There is no chart default and nothing renders until it is. The PR body says so on a plain line under the components table (`Settable through ...`), the job summary and the Slack card list them apart (`Settable through <values_key>.configmap (no chart default)`), and they are not in the "New Env Vars" column or under "Added to the chart". A variable is not wired when its name looks like a credential, when a negated literal guard of the range (`not (hasPrefix "X_" $key)`, `not (hasSuffix ...)`) excludes it, when the schema has no allowlist to extend, or when the key has to be added to an allowlist in a schema file that is not in the canonical `jq --indent 2` form (the file would be rewritten wholesale). A schema with no allowlist for the ConfigMap, in any formatting, is not a passthrough either: there is nothing to extend, so the variable is reported. A key the schema already accepts is skipped like a variable the chart already renders. A range whose body uses a regex function, that does not emit `{{ $key }}:` (a copy loop into another dict), or that puts any other condition on the key variable (a positive `hasPrefix` / `hasSuffix`, `has`, `eq`, `ne`, `contains`, `or`, a variable derived from the key, an `else` branch after a condition on it) is not a passthrough: the name alone does not say what it renders. The range must be over the map itself: the exact map expression (`.Values.<key>.configmap`, the `index` or parenthesised form, optionally `| default dict`), a variable bound to exactly that, the dot of a `with` on the map, `.configmap` inside a `with` on the component, or the `dig` / `get` forms. A sub-key (`.configmap.annotations`) or a value derived from the map is not a passthrough, and a derived value still counts as ranging. A `not (hasKey $dict $key)` omit-dict guard is fine: a key in the dict is rendered by the template lines (and skipped as already rendered), any other key reaches the range.

**Schema allowlist on the directory path.** After the line is written to `templates/<values_key>/configmap.yaml`, the key is also appended to the `propertyNames.enum` (or the single enum branch of a `propertyNames.anyOf`) of `<values_key>.configmap` in `values.schema.json`, so the key can be overridden without `invalid propertyName`. The enum stays sorted if it was, and nothing else in the file changes. A template that also ranges over `<values_key>.configmap` (reporter-style) keeps the line but not the schema change: an allowed key would render twice, so the run warns that the key cannot be overridden. A schema this run cannot extend (an allowlist in a file that is not in the canonical `jq --indent 2` form, or one shaped otherwise) is left alone with a warning, and the line stays. A schema that does not list the ConfigMap keys at all needs no change. A `values.schema.json` that is not valid JSON is never read as open: no write is attempted, the run warns, the directory path keeps its line, and a root passthrough or marker variable is not wired.

### Env vars not wired

A new variable the chart does not render and the run could not write is skipped and reported apart from the ones added: no marked ConfigMap at `templates/<values_key>/configmap.yaml` or in a root `templates/configmap.yaml` that reads the component, or one of the refusals above. A chart whose ConfigMap is generated from a spec (a loop that copies the map into another dict) stays here.

- the run warns once per variable, naming the file and the reason, and once with the count;
- the PR body gets an **Env Vars Not Wired (N)** section, a table of component, variable and target (`configmap` or `secret`);
- the Slack card's warning lists the variables added as a template line and, apart, the ones made settable through the allowlist and the ones that need manual wiring;
- the job summary lists them too.

A skipped variable is still new to the chart, so it keeps the `feat` commit type and title and the `Attention` note: chart-bump-automerge does not treat the PR as a routine bump, and a person wires the variables in that PR before the merge. A sensitive variable is never written into a ConfigMap, and no `secret.yaml` is generated for a chart that keeps its manifests at the templates root (that directory would switch the next run to the `dir` scope).

A new key renders from `<values_key>.configmap`. One an operator also sets through `<values_key>.extraEnvVars` renders twice (strict YAML rejects the duplicate); move it to `<values_key>.configmap`. The PR body carries that note whenever the run wrote a ConfigMap template line; a Secret line or a name only allowlisted in `values.schema.json` does not get it.

**For chart authors.** To let this workflow wire a root ConfigMap, either keep one `  # Extra Env Vars` marker line in `templates/configmap.yaml`, read the component as `.Values.<key>` or `index .Values "<key>"`, and declare `<key>.configmap: {}` in `values.yaml`; or render `<key>.configmap` through a `range $key, $value := ...` that emits `{{ $key }}:`, with a `values.schema.json` that lists the allowed keys in `propertyNames.enum` in the `jq --indent 2` form. Do both and a marker line would duplicate the range, so use one.

When the payload is flagged as a legacy patch, the PR is routed to a **chart line branch** instead of the mainline branch.

## Inputs

| Input | Description | Required | Default |
|---|---|---|---|
| `payload` | JSON payload with chart, components, and metadata | yes | — |
| `base_branch` | Target branch for the PR. Allowed: `main`, `develop`, `master`, `staging`. Legacy patches are routed to a derived chart line branch instead. | no | `main` |
| `scripts_path` | Path to the scripts directory | no | `.github/scripts` |
| `charts_path` | Path to the charts directory | no | `charts` |
| `update_readme` | Update the README compatibility matrix | no | `true` |
| `legacy_patch_enabled` | Honor `is_legacy_patch` and route to the matching chart line branch | no | `true` |
| `legacy_branch_prefix` | Branch prefix for chart line patches | no | `hotfix` |
| `legacy_branch_source` | Branch a chart line branch is created from when it does not exist yet | no | `main` |
| `legacy_update_readme` | Update the README matrix on legacy patches | no | `false` |
| `runner_type` | Deprecated, ignored. Runner comes from org variables, see [Runner variables](../README.md#runner-variables). | no | `''` |
| `gpg_sign_commits` | Sign commits with GPG | no | `true` |
| `slack_notification` | Send a Slack notification: when the PR is opened, and when the run fails | no | `false` |
| `slack_channel` | Slack channel ID for the Severino mention, and for the update and failure cards when no notification channel is set | no | — |
| `slack_notification_channel` | Slack channel ID for the update and failure cards. Falls back to `SLACK_CHANNEL_DEVOPS_NOTIFICATIONS`, then to the Severino channel. | no | — |
| `slack_mention_group` | Slack user group to mention. Falls back to `SLACK_GROUP_DEVOPS_SRE`. | no | — |
| `slack_bot_mention` | Slack bot user ID for the review ticket of a legacy patch; a mainline PR gets no ticket here. Falls back to `SLACK_BOT_SEVERINO`. | no | — |
| `ticket_classification` | Severino label the ticket thread asks for (e.g. `operational-excellence`); empty skips the label reply. | no | `''` |
| `ticket_agent` | Slack user ID of the agent tagged in the ticket thread to review the PR (e.g. Noro); empty tags nobody. | no | `''` |

## Secrets

| Secret | Description | Required |
|---|---|---|
| `APP_ID` | GitHub App client ID used to mint the push token | yes |
| `APP_PRIVATE_KEY` | GitHub App private key | yes |
| `GIT_USER_NAME` | Git committer name | yes |
| `GIT_USER_EMAIL` | Git committer email | yes |
| `GPG_KEY` | GPG private key for signing | no |
| `GPG_KEY_PASSWORD` | GPG key passphrase | no |
| `SLACK_BOT_TOKEN_HELM` | Slack bot token | no |
| `SLACK_CHANNEL_DEVOPS` | Fallback Slack channel | no |
| `SLACK_CHANNEL_DEVOPS_NOTIFICATIONS` | Fallback channel for the update and failure cards | no |
| `SLACK_GROUP_DEVOPS_SRE` | Fallback mention group | no |
| `SLACK_BOT_SEVERINO` | Fallback bot mention | no |

## Superseding older update PRs

Older open update PRs for the same chart and the same major version line (`update/<chart>/v<major>.…`, the `v` is optional) are handled in two moments. Before the new PR is created, one GraphQL listing of the open PRs of the repository that receives the PR (number, branch, title and commit count only) is read and each older PR is classified, and the Attention note for kept PRs is added to the new PR body; nothing is changed on GitHub yet. After the new PR exists, the comments are posted and the superseded PRs are closed, so if creating the PR fails nothing is closed. The new branch itself is excluded.

- A PR is closed with a "Superseded by" comment and its branch is deleted when its title is not `feat(` (normally `fix(`) and it has a single commit.
- A PR is **kept open** when its title starts with `feat(` or it has more than one commit. A `feat(` PR carries new environment variable work (variables wired into a ConfigMap, or an "Env Vars Not Wired" table), and the sender only diffs the previous stable tag, so the newer update may lack those variables. More than one commit means someone added work to a bot PR (a bot update PR has exactly one commit). Using GitHub's "Update branch" on a bot PR adds a merge commit, so that PR is kept too; this is accepted as fail-safe.
- Duplicate exception: an older `feat(` PR whose branch, minus the `-<timestamp>` suffix, equals the source ref (a re-dispatch) is closed only when the new PR title also starts with `feat(` and the older PR has exactly one commit. Otherwise it is kept.
- A kept PR gets a comment pointing to the newer one, and the new PR body gets an **Attention** note (above the footer separator) naming it (`#N`). That note makes the new PR non-routine, so it is reviewed and not merged unattended: port the changes or merge in order.
- helm-update-chart never closes a kept PR. A repository's own cleanup automation (for example a sweep of obsolete PRs) may still close one whose diff is only the version-bump shape. To clear a kept PR otherwise, close it by hand once its changes are on the base branch; until then later updates on that line keep the Attention note.

PRs for other charts or other major lines are never touched. The step fails closed: when the major cannot be derived from the source ref, or the listing fails, returns no output or cannot be parsed, a warning is printed, nothing is closed, no note is added and the PR is still created. A listing with no open PRs is not a failure and prints no warning. Legacy patches list only PRs on their own chart line branch, under the same rules; legacy titles are never `feat(`, so only the extra-commits rule can keep one open.

## Legacy patch routing

A chart repository holds a single directory per chart, always at the mainline version. A patch released from an application maintenance branch belongs to an older chart line, so applying it to the mainline directory would downgrade `appVersion` and the image tags of the current chart.

When the payload carries `is_legacy_patch: true` and `version_line: "<X.Y>"`, the workflow instead:

1. Scans stable chart tags `<chart>-vX.Y.Z` and reads `appVersion` from `Chart.yaml` at each one.
2. Picks the **highest** chart version whose `appVersion` belongs to the application version line.
3. Compares that chart line with the mainline chart line on `base_branch`. If they are the same, the update is not actually legacy — it falls back to the normal flow with a warning.
4. Derives the branch name `<legacy_branch_prefix>/<chart>-<chartMajor>.<chartMinor>.x` and validates it against a strict pattern.
5. Reuses the branch if it already exists. Otherwise it creates the branch from `legacy_branch_source`, restores only `charts/<chart>` from the resolved chart tag, and pushes it. The branch therefore carries current CI and scripts with a legacy chart subtree.
6. Opens the component update PR against that branch.

Two guarantees matter here:

- **Fails closed.** If no chart tag matches the application version line, the run fails with an error instead of falling back to the mainline branch.
- **Always `fix:`.** A legacy patch commit is always `fix(<chart>): …` even when new environment variables were detected. A `feat:` would resolve to a minor bump, which falls outside the maintenance range of the chart line branch and breaks its release.

Worked example for a chart whose application line `3.5.x` last shipped as chart `5.7.0`, while the mainline chart is `8.7.0`:

```
app tag v3.5.5 on maintenance/v3.5.x
  → is_legacy_patch: true, version_line: "3.5"
  → resolves midaz-v5.7.0   (appVersion 3.5.3)
  → base branch hotfix/midaz-5.7.x   (created from main, charts/midaz from midaz-v5.7.0)
  → PR: fix(midaz): update … [legacy 3.5.x]
```

The README compatibility matrix is skipped by default on legacy patches because the root README tracks the mainline. Set `legacy_update_readme: true` to opt in.

> The chart line branch only becomes a chart release if the chart repository releases from it. Its own release workflow must trigger on the branch and configure a matching semantic-release maintenance range.

## Keeping appVersion (`update_app_version`)

dispatch-helm sends `update_app_version` in the payload, from its own `update_app_version` input. It decides whether this run rewrites `Chart.yaml` `appVersion`:

| Payload field | `appVersion` | Image tags | Rollback check | README matrix and update card |
|---|---|---|---|---|
| `true` | set to the highest component version | updated | applies | the new `appVersion` |
| absent or `null` (an older sender) | set to the highest component version | updated | applies | the new `appVersion` |
| `false` | kept; the run logs `Keeping appVersion at <version>` | updated | skipped | the chart's current `appVersion` |

`false` is for a chart whose `appVersion` follows a different application than the one releasing: a secondary component bumps its image tag without overwriting the version the chart reports. The rollback check is skipped because it compares the payload version with `appVersion`, and a payload that does not write `appVersion` cannot roll it back; a secondary component on its own, lower version line would otherwise be refused.

Only an absent or `null` field defaults to `true`. jq's `//` operator treats `false` as missing, so the workflow tests for `null` explicitly; `tests/helm-update-chart/test-update-app-version.sh` covers all four cases.

## Downgrades are not applied

A chart bump never lowers a version. Before writing a component, the workflow compares the requested version with the image tag already in `values.yaml`. When both are semver and the requested one is lower, the component is left as it is (environment variables included), the run logs a warning, and the rest of the payload still ships. `appVersion` follows the same rule: when the highest updated version is below the current `appVersion`, it is kept. The run does not fail for either.

The PR body lists what was kept in a **Downgrade Requested but Not Applied** section (component, version kept, version requested), so the reviewer sees that a downgrade was asked for and decides whether to apply it by hand. The Slack update card reports the `appVersion` the run left in `Chart.yaml`. On a legacy patch whose components would all go down, nothing changes and no PR is opened; the warnings stay in the run log.

The usual case is an app release that carries several components while a chart line runs some of them on a newer line: midaz `maintenance/v3.8.x` releases crm and ledger as 3.8.x, and the 9.1.x chart line runs ledger 4.0.x ([LerianStudio/helm#3451](https://github.com/LerianStudio/helm/pull/3451)). The mainline check above still refuses a payload not flagged as legacy whose highest requested version is below `appVersion`, including one whose components were all skipped as downgrades. `tests/helm-update-chart/test-skip-downgrades.sh` covers these cases.

## Missing values keys

A chart bump only updates keys the chart already has. Each component is written to `.<values_key>.image.tag`, where `values_key` comes from the caller's `helm_values_key_mappings` and falls back to the component (image) name. If `.<values_key>` does not exist in the chart's `values.yaml`, the component is not written — its environment variables are skipped too — and after every component has been processed the step fails with one error per missing component:

```text
::error::Component plugin-br-pix-indirect-btg-worker-inbound maps to .plugin-br-pix-indirect-btg-worker-inbound, which does not exist in charts/plugin-br-pix-indirect-btg/values.yaml
```

Before this check, yq created the missing path: an unmapped component became a new top-level `<image-name>: {image: {tag: ...}}` block that no template reads, while the chart's real key kept the old version and the PR still looked like a full patch (LerianStudio/helm#3093, #3095).

To fix the failure, map the component in the caller's `helm_values_key_mappings` to its key in `values.yaml`, or map it to `null` if it is not part of the chart (a component mapped to `null` is dropped by dispatch-helm and never reaches this workflow). A single-service chart that keeps its image at the root `.image.tag` is not affected.

With `slack_notification: true`, a failed run posts a failure message (chart, source, target branch, run link) to the same channel and mention group as the success message. dispatch-helm does not follow the run it starts, and a failure opens no PR, so without it this check would turn a wrong PR into a red run nobody sees. A legacy patch (`is_legacy_patch: true`) is not announced here: Severino replies in the Slack thread of the maintenance line it opened.

## Usage

As a reusable workflow in the chart repository, driven by the dispatch:

```yaml
name: Update Helm Chart from Dispatch

on:
  workflow_dispatch:
    inputs:
      payload:
        description: 'JSON payload with chart, components, and metadata'
        required: true
        type: string

jobs:
  update:
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-update-chart.yml@tier-1
    with:
      payload: ${{ inputs.payload }}
      base_branch: develop
      slack_notification: true
    secrets: inherit
```

Testing against a branch:

```yaml
uses: LerianStudio/shared-workflows-public/.github/workflows/helm-update-chart.yml@<pr-branch>
```

Legacy routing disabled — every payload lands on `base_branch`:

```yaml
    with:
      payload: ${{ inputs.payload }}
      base_branch: develop
      legacy_patch_enabled: false
```

## Required permissions

All writes are authenticated by the GitHub App token, so the job itself needs only:

```yaml
permissions:
  contents: read
```

The GitHub App must be able to write contents and open pull requests on the chart repository.
