<table border="0" cellspacing="0" cellpadding="0">
  <tr>
    <td><img src="https://github.com/LerianStudio.png" width="72" alt="Lerian" /></td>
    <td><h1>helm-upgrade-doc</h1></td>
  </tr>
</table>

Generates an `UPGRADE-X.Y.md` guide for any Helm chart release using OpenRouter or Anthropic AI and opens a PR. Detects the version bump type (patch, minor, major) from the release tag, builds a structured diff of `values.yaml`, templates and `values.schema.json` (with a computed summary of what the schema change lets an operator set), uses existing upgrade docs as few-shot examples, and opens a signed PR with the generated file. Skips generation when the doc already exists — safe to re-run on subsequent pushes.

## Schema changes

Helm validates release values against `values.schema.json` on every install and upgrade, so a release that changes only the schema still changes what an operator can set. `scripts/schema-changes.sh OLD NEW` prints one bullet per change: names added to or removed from a `propertyNames` enum or pattern (the root follows the same rules as a nested block; a `propertyNames` rule whose names cannot be read is reported only as changed, with a pointer to the raw diff: a node with a keyword besides `enum`, `pattern` and `anyOf`, such as `$ref`, `allOf`, `not`, `const`, `maxLength`, `format` or `oneOf`, a node with both `enum` and `pattern`, a top-level `enum` or `pattern` next to `anyOf`, an `anyOf` member that is `true` or an object other than a single `enum` or a single `pattern` (such as `{}`, a `$ref` or an extra keyword; a `false` member matches nothing and is skipped), or more than one `propertyNames` on the same values path, a `propertyNames: false` included, for example in two `allOf` members (one under a conditional is not counted); names and patterns read from an `anyOf` are listed once each; a `$ref` on a block, a parent or the root hides what it holds, so key lines under it are neutral or left out; a name or pattern line, and a rule introduced, is printed only when an added pattern has no other key limit next to it, no removed name matches a new pattern, no added name matches an old pattern, and every added name passes the other key limits of the block (an unconditional `additionalProperties: false` that declares it, and nothing else), otherwise the neutral line; a `propertyNames` inside another `propertyNames` is not read as a rule, and a property named `propertyNames` is a name; `prefixItems`, a tuple position of an `items` array, `additionalItems` and `unevaluatedItems` map to `[]` and `unevaluatedProperties` to `<any>`, and a `required` or `enum` under them is not reported), a key restriction introduced or lifted ("no longer restricts" only when the new block has no `propertyNames`, no `additionalProperties: false` in any position, no `unevaluatedProperties: false`, no `maxProperties: 0` and no other shape that can reject a key (a `not`, a `const` or `enum` on the block, a `then`, `else` or `allOf` member that rejects every value (`false`, `not: {}`, `enum: []`, or `allOf`/`anyOf`/`oneOf` built from those), a non-empty `anyOf` or `oneOf` whose members all do, a `type` without `object`, a subschema that rejects every value (`false`, `not: {}`, `enum: []`, or `allOf`/`anyOf`/`oneOf` built from those) under `properties`, a `false` subschema under `patternProperties` or `dependentSchemas`, an `additionalProperties` or `unevaluatedProperties` that holds a `not`), otherwise the neutral key-rule line), `additionalProperties: false` added or removed on a block both schemas have ("now accepts keys its schema does not declare" only when the new block has no `propertyNames`, no `additionalProperties: false` under a conditional (if/then/else, not, anyOf/oneOf, contains, dependencies/dependentSchemas), no `unevaluatedProperties: false`, no `maxProperties: 0` and none of the other key limits above except a `false` property, which rejects only a declared key, otherwise the neutral line), declared keys added or removed, value enums that changed (an enum added to an existing key reads "now allows only", one removed reads "no longer restricts its values"), keys added to an unconditional `required` list of a block the old schema already had (not under if/then/else, not, anyOf or oneOf), and the schema file added or removed. Values under `default`, `examples`, `const` and `enum` are data and are never read as rules. The list is not complete: changes under a `$ref`, under `definitions`/`$defs` or inside conditionals (if/then/else, not, anyOf/oneOf) are not listed and must be read from the raw diff.

The prompt carries that summary and the raw schema diff (first 300 lines). With the summary it says how to read the paths (`<any>` is an `additionalProperties` entry, `[]` an array item) and that the list covers only key-level changes: type, default, min/max and description changes are not listed, so the model reads them in the raw diff. When the diff is not empty but the summary is, the prompt says it was not summarised and points to the raw diff. The `values.yaml` at the new version is sent only when a key became required: the first 400 lines (the prompt states the file's total length and that the excerpt is truncated), plus, for each newly required key, the lines of the full file whose key name matches it (found with `awk`, block-style YAML only, at most 5 shown), so a default past line 400 is not missed. A name match is not proof: each hit carries the parent path resolved from its indentation and says whether it sits under the required block, and a key set in flow style (`block: {key: 1}`), inside a block scalar, or through a YAML alias (`*anchor`) or merge key (`<<:`) is not found, which the evidence states. When the required block is an `additionalProperties` entry (`<any>`) or an array item (`[]`), a chart default shows one entry or item at most, so it is reported as a default for one entry only and the guide tells the operator that every entry or item they set must carry the key. At most 20 keys per `now requires` line and 120 in all are looked up; the others are listed as "Not looked up (cap reached)". A required key needs no action only when a hit sits under the required block, unless a release value sets it to `null` (Helm removes the chart default before validating), which the guide tells the operator to remove or replace; in every other case the guide tells the operator to make sure the key is set and to check the chart default.

After generation, a guard looks up the last path segment of every key in the summary, and every value in a "now allows" or "no longer allows" line, in the guide (not the full path and not the sentence around it). When a segment is missing it inserts a `## Values Schema Changes` section before `## Preview changes before upgrading` and emits a `::warning::`. The prompt forbids calling the upgrade a no-op when the schema diff is not empty; if the guide still says "no-op", "no configuration changes", "no new configuration" or "no config changes", a `::warning::` flags it for review and the text is left as the model wrote it. The prompt and the request body are passed to the model client through temporary files, so a large diff does not hit the Linux limit on the size of one command-line argument.

## Inputs

| Input | Description | Required | Default |
|---|---|---|---|
| `github-token` | GitHub token with `contents: write` and `pull-requests: write` | yes | — |
| `gpg-private-key` | GPG private key for signing commits | yes | — |
| `gpg-passphrase` | Passphrase for the GPG private key | yes | — |
| `git-committer-name` | Git committer name for signed commits | yes | — |
| `git-committer-email` | Git committer email for signed commits | yes | — |
| `openrouter-api-key` | OpenRouter API key (required if `anthropic-api-key` is not set) | no | — |
| `anthropic-api-key` | Anthropic API key (used instead of OpenRouter when provided) | no | — |
| `charts-root` | Root directory containing all charts | no | `charts` |
| `docs-subdir` | Subdirectory inside each chart where UPGRADE docs are stored | no | `docs` |
| `openai-model` | OpenRouter model to use for generation | no | `anthropic/claude-sonnet-4-5` |
| `dry-run` | Generate the doc but skip opening the PR | no | `false` |
| `slack-bot-token` | Slack bot token for PR review notification | no | — |
| `slack-channel` | Slack channel ID for the PR review notification | no | — |
| `slack-group-ops` | Slack group ID to mention in the notification | no | — |

## Outputs

| Output | Description |
|---|---|
| `doc-generated` | `'true'` if a new upgrade doc was generated and committed |
| `doc-path` | Path to the generated doc (empty if not generated) |
| `bump-type` | Version bump detected: `patch`, `minor`, `major`, or `none` |
| `new-version` | New chart version from the release tag |
| `chart-name` | Chart name extracted from the release tag |

## Usage as composite step

```yaml
jobs:
  upgrade-doc:
    runs-on: ${{ vars.RELEASE_RUNNERS || vars.FALLBACK_RUNNERS }}
    steps:
      - name: Create GitHub App Token
        uses: actions/create-github-app-token@1b10c78c7865c340bc4f6099eb2f838309f1e8c3 # v3.1.1
        id: app-token
        with:
          client-id: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_APP_ID }}
          private-key: ${{ secrets.LERIAN_STUDIO_MIDAZ_PUSH_BOT_PRIVATE_KEY }}

      - name: Generate Helm Upgrade Doc
        uses: LerianStudio/shared-workflows-public/src/docs/helm-upgrade-doc@v1
        with:
          github-token: ${{ steps.app-token.outputs.token }}
          gpg-private-key: ${{ secrets.LERIAN_CI_CD_USER_GPG_KEY }}
          gpg-passphrase: ${{ secrets.LERIAN_CI_CD_USER_GPG_KEY_PASSWORD }}
          git-committer-name: ${{ secrets.LERIAN_CI_CD_USER_NAME }}
          git-committer-email: ${{ secrets.LERIAN_CI_CD_USER_EMAIL }}
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          openrouter-api-key: ${{ secrets.OPENROUTER_API_KEY }}
```

## Usage via reusable workflow

```yaml
jobs:
  upgrade-doc:
    uses: LerianStudio/shared-workflows-public/.github/workflows/helm-upgrade-doc.yml@v1
    secrets: inherit
```

## Required permissions

```yaml
permissions:
  contents: write
  pull-requests: write
```
