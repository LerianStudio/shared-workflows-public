<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>helm-upgrade-doc</h1></td>
  </tr>
</table>

Reusable workflow that automatically generates an `UPGRADE-X.Y.md` operator guide after any Helm chart release. Triggered by stable tag pushes (e.g. `midaz-v6.5.0`, `plugin-br-pix-direct-jd-v2.2.9`), it extracts the chart name and version directly from the tag, diffs the chart between the previous stable tag and the current one, generates a structured upgrade guide via AI, and opens a PR with the guide. Pre-release tags (`-beta`, `-rc`, `-alpha`, `-dev`, `-snapshot`) are automatically skipped.

## Features

- **Tag-driven**: Triggered by Semantic Release tag pushes — no manual configuration per chart
- **Auto-detection**: Extracts chart name and version from the tag (`plugin-br-pix-direct-jd-v2.2.9` → chart `plugin-br-pix-direct-jd`, version `2.2.9`)
- **Multi-provider AI**: Supports Anthropic API (`claude-sonnet-4-6`) or OpenRouter with configurable model
- **Bump-aware content**: Major includes Breaking Changes and Deployment Scenarios; minor includes Features and Configuration Reference; patch includes Fixes only
- **Rich diffs**: `values.yaml` diff (400 lines), `templates/` diff (300 lines) with before/after YAML blocks, and the `values.schema.json` diff (300 lines) with a computed summary of what it changes for the operator
- **Schema-aware**: Helm validates release values against `values.schema.json` on every install and upgrade, so a release that changes only the schema still changes what an operator can set. The guide gets the schema changes: the prompt carries a computed summary and the raw diff and forbids calling the upgrade a no-op when the schema changed, a dedicated `## Values Schema Changes` section is inserted when the model leaves keys out, and a warning flags no-op wording that remains
- **Few-shot consistency**: Loads the 2 most recent existing docs as style and format reference
- **PR with review**: Opens a PR against the default branch. The workflow itself does not merge it: it waits for review unless the caller repository runs [chart-bump-merge](chart-bump-merge.md) with `docs_automerge_enabled: true`
- **Slack notification**: Notifies the ops team in Slack with the PR title and a direct review link
- **Idempotent**: Skips generation if the target doc already exists
- **GPG signing**: All commits are signed
- **Dry run mode**: Generates the doc and prints it to logs without opening a PR

## Naming convention

| Bump | Filename |
|------|----------|
| major (`4.x` → `5.0`) | `UPGRADE-5.0.md` |
| minor (`5.0` → `5.1`) | `UPGRADE-5.1.md` |
| patch (`5.1.0` → `5.1.1`) | `UPGRADE-5.1.1.md` |

## Usage

### Helm chart repository (minimal)

```yaml
name: Helm Upgrade Doc

on:
  push:
    tags:
      - '**-v[0-9]*'

jobs:
  upgrade-doc:
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-upgrade-doc.yml@tier-1
    secrets: inherit
```

### With custom chart structure

```yaml
jobs:
  upgrade-doc:
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-upgrade-doc.yml@tier-1
    with:
      charts_root: helm-charts
      docs_subdir: upgrade-guides
    secrets: inherit
```

### Dry run (preview without opening a PR)

```yaml
jobs:
  upgrade-doc:
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-upgrade-doc.yml@tier-1
    with:
      dry_run: true
    secrets: inherit
```

### Custom AI model via OpenRouter

```yaml
jobs:
  upgrade-doc:
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-upgrade-doc.yml@tier-1
    with:
      openai_model: anthropic/claude-opus-4
    secrets: inherit
```

## Inputs

| Input | Type | Default | Description |
|-------|------|---------|-------------|
| `runner_type` | string | `''` | Deprecated, ignored. Runner comes from org variables, see [Runner variables](../README.md#runner-variables). |
| `charts_root` | string | `charts` | Root directory containing all charts |
| `docs_subdir` | string | `docs` | Subdirectory inside each chart where `UPGRADE-*.md` docs are stored |
| `openai_model` | string | `anthropic/claude-sonnet-4-5` | OpenRouter model for doc generation (ignored when `ANTHROPIC_API_KEY` is set) |
| `dry_run` | boolean | `false` | Generate the doc but skip opening the PR |

## Secrets

All secrets are passed via `secrets: inherit`. The caller repository must have the following secrets configured:

| Secret | Required | Description |
|--------|----------|-------------|
| `LERIAN_STUDIO_MIDAZ_PUSH_BOT_APP_ID` | Yes | GitHub App client ID for token generation |
| `LERIAN_STUDIO_MIDAZ_PUSH_BOT_PRIVATE_KEY` | Yes | GitHub App private key |
| `LERIAN_CI_CD_USER_GPG_KEY` | Yes | GPG private key for signing commits |
| `LERIAN_CI_CD_USER_GPG_KEY_PASSWORD` | Yes | GPG key passphrase |
| `LERIAN_CI_CD_USER_NAME` | Yes | Git committer name |
| `LERIAN_CI_CD_USER_EMAIL` | Yes | Git committer email |
| `ANTHROPIC_API_KEY` | No | Anthropic API key. When set, takes priority over OpenRouter |
| `OPENROUTER_API_KEY` | No | OpenRouter API key. Used when `ANTHROPIC_API_KEY` is not set |
| `SLACK_BOT_TOKEN_HELM` | No | Slack bot token for PR review notifications |
| `SLACK_CHANNEL` | No | Slack channel ID to send notifications. Generic — map any channel secret to it in the caller (e.g. `SLACK_CHANNEL: ${{ secrets.SLACK_CHANNEL_OPS }}`) |
| `SLACK_GROUP_TECH_SUPPORT` | No | Slack group ID to mention in notifications (e.g. ops team) |

> **Slack channel with `secrets: inherit`:** `inherit` matches by name — it does **not**
> rename `SLACK_CHANNEL_OPS` to `SLACK_CHANNEL`. The caller must have a secret named
> exactly `SLACK_CHANNEL`, otherwise `slack-channel` is empty and the Slack step is
> skipped. To target a channel whose secret has a different name, replace
> `secrets: inherit` with an explicit mapping listing every required secret plus
> `SLACK_CHANNEL: ${{ secrets.SLACK_CHANNEL_OPS }}` (you cannot combine `inherit`
> with an explicit `secrets:` block).

> **Note:** At least one of `ANTHROPIC_API_KEY` or `OPENROUTER_API_KEY` must be provided.

## Outputs

| Output | Description |
|--------|-------------|
| `doc-generated` | `"true"` when a new upgrade doc was generated, `"false"` if skipped |
| `doc-path` | Path to the generated file (empty when skipped) |
| `bump-type` | Version bump detected: `patch`, `minor`, `major`, or `none` |
| `new-version` | New chart version extracted from the tag (e.g. `2.2.9`) |
| `chart-name` | Chart name extracted from the tag (e.g. `plugin-br-pix-direct-jd`) |

## Required permissions in the caller job

```yaml
permissions:
  contents: write
  pull-requests: write
```

## How it works

1. **Create app token** — Generates a GitHub App token with `contents: write` and `pull-requests: write` permissions
2. **Detect version** — Parses the tag (`<chart-name>-v<version>`) to extract chart name and version; resolves the previous stable tag by scanning git history (skipping pre-release tags); computes bump type (major/minor/patch)
3. **Skip pre-releases** — Tags matching `-beta`, `-rc`, `-alpha`, `-dev`, or `-snapshot` exit immediately with `bump_type=none`
4. **Check idempotency** — Skips generation if `UPGRADE-X.Y.md` already exists in `<charts_root>/<chart>/<docs_subdir>/`
5. **Build diffs** — Runs `git diff <prev_tag>..<current_tag>` for `Chart.yaml` (full), `values.yaml` (first 400 lines), `templates/` (first 300 lines) and `values.schema.json` (first 300 lines). When the schema changed, `schema-changes.sh` also computes a summary at both tags: names added to or removed from a `propertyNames` enum or pattern (the root follows the same rules as a nested block; a rule whose names cannot be read is reported only as changed: a node with a keyword besides `enum`, `pattern` and `anyOf`, such as `$ref`, `allOf`, `not`, `const`, `maxLength`, `format` or `oneOf`, a node with both `enum` and `pattern`, a top-level `enum` or `pattern` next to `anyOf`, an `anyOf` member that is `true` or an object other than a single `enum` or a single `pattern` (such as `{}`, a `$ref` or an extra keyword; a `false` member matches nothing and is skipped), or more than one `propertyNames` on the same values path, a `propertyNames: false` included, for example in two `allOf` members (one under a conditional is not counted); names and patterns read from an `anyOf` are listed once each; a `$ref` on a block, a parent or the root hides what it holds, so key lines under it are neutral or left out; a name or pattern line, and a rule introduced, is printed only when an added pattern has no other key limit next to it, no removed name matches a new pattern, no added name matches an old pattern, and every added name passes the other key limits of the block (an unconditional `additionalProperties: false` that declares it, and nothing else), otherwise the neutral line; a `propertyNames` inside another `propertyNames` is not read as a rule, and a property named `propertyNames` is a name; `prefixItems`, a tuple position of an `items` array, `additionalItems` and `unevaluatedItems` map to `[]` and `unevaluatedProperties` to `<any>`, and a `required` or `enum` under them is not reported), a key restriction introduced or lifted ("no longer restricts" is printed only when the new block has no `propertyNames`, no `additionalProperties: false` in any position, no `unevaluatedProperties: false`, no `maxProperties: 0` and no other shape that can reject a key (a `not`, a `const` or `enum` on the block, a `then`, `else` or `allOf` member that rejects every value (`false`, `not: {}`, `enum: []`, or `allOf`/`anyOf`/`oneOf` built from those), a non-empty `anyOf` or `oneOf` whose members all do, a `type` without `object`, a subschema that rejects every value (`false`, `not: {}`, `enum: []`, or `allOf`/`anyOf`/`oneOf` built from those) under `properties`, a `false` subschema under `patternProperties` or `dependentSchemas`, an `additionalProperties` or `unevaluatedProperties` that holds a `not`), otherwise the neutral key-rule line), `additionalProperties: false` added or removed on a block both schemas have ("now accepts keys its schema does not declare" only when the new block has no `propertyNames`, no `additionalProperties: false` under a conditional (if/then/else, not, anyOf/oneOf, contains, dependencies/dependentSchemas), no `unevaluatedProperties: false`, no `maxProperties: 0` and none of the other key limits above except a `false` property, which rejects only a declared key, otherwise the neutral line), declared keys added or removed, value enums that changed (an enum added to an existing key reads "now allows only", one removed reads "no longer restricts its values"; an enum rewritten as `const` or as anyOf/oneOf alternatives, an empty enum, or a change to or from a `const` reads "changed which values it accepts"), keys added to an unconditional `required` list of a block the old schema already had (not under if/then/else, not, anyOf or oneOf), and the schema file added or removed. Values under `default`, `examples`, `const` and `enum` are data and are not read as rules. The summary lists only key-level changes and is not complete: type, min/max, default and description changes, and anything under a `$ref`, under `definitions`/`$defs` or inside conditionals (if/then/else, not, anyOf/oneOf), reach the model through the raw diff only, and the prompt says so; when the schema changed but the summary is empty, the prompt says "Not summarised" and points to the raw diff. When a key was added to a `required` list, the `values.yaml` at the new version (first 400 lines, with its total length and a truncation notice) is also sent, plus, for each newly required key, the lines of the full file whose key name matches it (found with `awk`, block-style YAML only, at most 5 shown, each with its parent path resolved from the indentation and whether it is under the required block; flow-style sets, block scalars, YAML aliases (`*anchor`) and merge keys (`<<:`) are not found or resolved, and the evidence says so; under an `<any>` or `[]` block a chart default counts for one entry or item only, and the guide tells the operator that every entry or item they set must carry the key; at most 20 keys per line and 120 in all, the rest listed as not looked up), so the model can tell whether the chart already sets it; a release value of `null` removes the chart default, so the guide tells the operator to remove or replace it, and an unconfirmed key is never called set. No other prompt carries it
6. **Load few-shot examples** — Reads the 2 most recent `UPGRADE-*.md` files from the docs directory as format and style reference
7. **Call AI** — Sends a structured prompt to Anthropic or OpenRouter (the prompt and the request body go through temporary files, so a large diff does not hit the Linux limit on one command-line argument); parses the response and strips any outer markdown wrapper. The prompt explains the summary paths (`<any>` is an `additionalProperties` entry, `[]` an array item), asks for every line of the schema summary to be covered in a Configuration Reference section and forbids calling the upgrade a no-op when the schema diff is not empty
   After the response, a guard looks up the last path segment of every key in the summary, and every value in a "now allows" or "no longer allows" line, in the guide (not the full path and not the sentence around it). If one segment is missing, it inserts a `## Values Schema Changes` section (and its ToC line) before `## Preview changes before upgrading` and emits a `::warning::`. A second check emits a `::warning::` when the schema diff is not empty and the guide says "no-op", "no configuration changes", "no new configuration" or "no config changes"; it does not edit the text
8. **Write doc** — Saves the file to `<charts_root>/<chart>/<docs_subdir>/UPGRADE-X.Y.md`, creating the directory if needed
9. **Open PR** — Commits (GPG-signed) and pushes to a new branch `release/upgrade-doc-<chart>-v<version>`, then opens a PR against the default branch for review
10. **Notify Slack** — Sends a message to the ops channel with the PR title and a direct review link (skipped if Slack secrets are not set)

## Generated doc structure

The AI prompt enforces a consistent structure based on the bump type:

### Major
- Topics (ToC with bold links)
- Breaking Changes
- Features (numbered subsections)
- Deployment Scenarios
- Configuration Reference (full YAML + Flag/Default/Description table)
- Preview changes before upgrading
- Command to upgrade

### Minor
- Topics (ToC with bold links)
- Features (numbered subsections)
- Configuration Reference (if new fields added)
- Breaking Changes (only if detected)
- Preview changes before upgrading
- Command to upgrade

### Patch
- Topics (ToC with bold links)
- Fixes
- Preview changes before upgrading
- Command to upgrade

All YAML snippets use ` ```yaml ` code blocks, all commands use ` ```bash ` code blocks, and before/after comparisons use labeled pairs.

## Notes

- The workflow integrates with Semantic Release: `release.yml` bumps `Chart.yaml`, creates the tag, which triggers `helm-upgrade-doc.yml`
- The `paths-ignore` in `release.yml` must include `**/docs/**` to prevent upgrade doc commits from triggering a new release cycle
- Tag format must be `<chart-name>-v<semver>` (e.g. `midaz-v6.5.0`, `plugin-access-manager-v1.2.0`)
- Charts named `plugin-access-manager` or `otel-collector-lerian` use their own name as the OCI package name; all others append `-helm` (e.g. `midaz-helm`)
- The PR branch is named `release/upgrade-doc-<chart>-v<version>` and is deleted after merge
- These pull requests can merge without a human review once their checks are green: [chart-bump-automerge](chart-bump-automerge.md) and [chart-bump-merge](chart-bump-merge.md) with `docs_automerge_enabled: true` (see [Docs pull requests](chart-bump-merge.md#docs-pull-requests)). The branch prefix above is their default `docs_branch_prefix`

## Related

- [release-notes](release-notes.md) — AI-generated release notes and CHANGELOG.md after release
- [helm-upgrade-doc composite](../src/docs/helm-upgrade-doc/README.md) — Composite action reference
- [chart-bump-merge](chart-bump-merge.md) — Auto-merge of the bot's chart bumps and, optionally, of these docs pull requests
