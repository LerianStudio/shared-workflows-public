#!/usr/bin/env bash
set -euo pipefail

# Called by the helm-upgrade-doc composite action.
# All inputs come from environment variables set by the action.

NEW_MAJOR=$(echo "$NEW_VERSION" | cut -d. -f1)
NEW_MINOR=$(echo "$NEW_VERSION" | cut -d. -f2)
BASE_MAJOR=$(echo "$BASE_VERSION" | cut -d. -f1)

if [ "$BUMP_TYPE" = "patch" ]; then
  DOC_FILE="${DOCS_PATH}/UPGRADE-${NEW_VERSION}.md"
else
  DOC_FILE="${DOCS_PATH}/UPGRADE-${NEW_MAJOR}.${NEW_MINOR}.md"
fi

echo "📄 Target doc: $DOC_FILE"

if [ -f "$DOC_FILE" ]; then
  echo "✅ $DOC_FILE already exists — skipping generation"
  echo "doc_generated=false" >> "$GITHUB_OUTPUT"
  echo "doc_path="           >> "$GITHUB_OUTPUT"
  exit 0
fi

# Scratch files: the prompt and the request body can pass 128 KiB, the most one argument may hold
# on Linux (E2BIG), so they travel through files, never through argv.
WORK_TMP=$(mktemp -d)
trap 'rm -rf "$WORK_TMP"' EXIT

# Diff between previous tag and current tag
CHART_DIFF=$(git diff "${PREV_TAG}".."${CURRENT_TAG}" -- "${CHART_PATH}/Chart.yaml" 2>/dev/null || true)
VALUES_DIFF=$(git diff "${PREV_TAG}".."${CURRENT_TAG}" -- "${CHART_PATH}/values.yaml" 2>/dev/null | head -400 || true)
TEMPLATE_DIFF=$(git diff "${PREV_TAG}".."${CURRENT_TAG}" -- "${CHART_PATH}/templates/" 2>/dev/null | head -300 || true)
SCHEMA_FILE="${CHART_PATH}/values.schema.json"
SCHEMA_DIFF=$(git diff "${PREV_TAG}".."${CURRENT_TAG}" -- "$SCHEMA_FILE" 2>/dev/null | head -300 || true)

# Helm validates release values against values.schema.json on every install and upgrade, so a
# release that changes only the schema (a key added to a propertyNames allowlist, say) still
# changes what an operator can set. The model gets the raw diff plus this computed summary,
# and the guard after generation adds any line of the summary the guide left out.
SCHEMA_CHANGES=""
if [ -n "$SCHEMA_DIFF" ]; then
  SCHEMA_TMP="${WORK_TMP}/schema"
  mkdir -p "$SCHEMA_TMP"
  git show "${PREV_TAG}:${SCHEMA_FILE}" > "${SCHEMA_TMP}/old.json" 2>/dev/null || : > "${SCHEMA_TMP}/old.json"
  git show "${CURRENT_TAG}:${SCHEMA_FILE}" > "${SCHEMA_TMP}/new.json" 2>/dev/null || : > "${SCHEMA_TMP}/new.json"
  if ! SCHEMA_CHANGES=$(bash "$(dirname "${BASH_SOURCE[0]}")/schema-changes.sh" "${SCHEMA_TMP}/old.json" "${SCHEMA_TMP}/new.json"); then
    echo "::warning::Could not parse ${SCHEMA_FILE} at ${PREV_TAG} or ${CURRENT_TAG}; the guide gets its raw diff only"
    SCHEMA_CHANGES=""
  fi
  if [ -n "$SCHEMA_CHANGES" ]; then
    printf '📐 values.schema.json changes:\n%s\n' "$SCHEMA_CHANGES"
  fi
fi

# What the model is told about the summary: the lines themselves with how to read them and what
# they leave out, "None." only when the schema did not change, and a pointer to the raw diff when
# it changed in ways the summary does not list.
if [ -n "$SCHEMA_CHANGES" ]; then
  # shellcheck disable=SC2016  # literal backticks, nothing to expand
  SCHEMA_NOTE='Reading the paths: `<any>` is an additionalProperties entry (any key the parent accepts), `[]` is an array item. This list covers only key-level changes (keys accepted, declared, required or allowed, and restrictions on them). Type, default, min/max and description changes are not listed: read the raw diff above for them. The list is not complete: changes under a `$ref`, under definitions or `$defs`, or inside conditionals (if/then/else, not, anyOf/oneOf) are not listed and must be read from the raw diff.'
  SCHEMA_SUMMARY="${SCHEMA_CHANGES}"$'\n\n'"${SCHEMA_NOTE}"
elif [ -n "$SCHEMA_DIFF" ]; then
  SCHEMA_SUMMARY="Not summarised: read the raw diff above (type, min/max, default and description changes are not listed here)"
else
  SCHEMA_SUMMARY="None."
fi

# Liquid guard: charts.lerian.studio is built by GitHub Pages (Jekyll 3.10), which runs
# Liquid over every .md, so Helm template snippets ({{ ... }}) in a guide warn or, when
# malformed, break the whole site build. Generated guides are wrapped in a raw block
# hidden in HTML comments (Liquid honours it, GitHub's markdown view hides it). Markers
# are stripped from examples and model output first: a nested raw breaks Liquid too.
strip_liquid_raw() {
  { grep -vE '^[[:space:]]*<!--[[:space:]]*\{%-?[[:space:]]*(end)?raw[[:space:]]*-?%\}[[:space:]]*-->[[:space:]]*$' || true; } \
    | sed -E 's/\{%-?[[:space:]]*(end)?raw[[:space:]]*-?%\}//g'
}

# Load 2 most recent existing UPGRADE docs as few-shot examples
EXAMPLES=""
if [ -d "$DOCS_PATH" ]; then
  # shellcheck disable=SC2012
  while IFS= read -r doc_file; do
    DOC_NAME=$(basename "$doc_file")
    # Drop the Liquid raw markers (see "Liquid guard" above) so the model never copies them.
    DOC_CONTENT=$(strip_liquid_raw < "$doc_file")
    EXAMPLES="$(printf '%s\n=== %s ===\n%s\n' "$EXAMPLES" "$DOC_NAME" "$DOC_CONTENT")"
  done < <(ls -t "${DOCS_PATH}"/UPGRADE-*.md 2>/dev/null | head -2)
fi

if [ "$BUMP_TYPE" = "major" ]; then
  TITLE_LINE="# Helm Upgrade from v${BASE_MAJOR}.x to v${NEW_MAJOR}.x"
  SECTION_HINT="Include sections (omit if empty): Topics ToC, Breaking Changes, Features, Deployment Scenarios (if multiple deployment configs exist), Configuration Reference (full YAML for new fields with a Flag/Default/Description table), Preview changes before upgrading, Command to upgrade."
elif [ "$BUMP_TYPE" = "minor" ]; then
  TITLE_LINE="# Helm Upgrade from v${BASE_VERSION} to v${NEW_VERSION}"
  SECTION_HINT="Include sections (omit if empty): Topics ToC, Features, Configuration Reference (if new fields were added), Preview changes before upgrading, Command to upgrade. Add Breaking Changes only if the diff shows any."
else
  TITLE_LINE="# Helm Upgrade from v${BASE_VERSION} to v${NEW_VERSION}"
  SECTION_HINT="Include sections (omit if empty): Topics ToC, Fixes, Preview changes before upgrading, Command to upgrade. Keep it concise — skip sections with no relevant content."
fi

if [ "$CHART_NAME" = "plugin-access-manager" ] || [ "$CHART_NAME" = "otel-collector-lerian" ]; then
  PACKAGE_NAME="$CHART_NAME"
else
  PACKAGE_NAME="${CHART_NAME}-helm"
fi

# The values.yaml at the new version is sent only when a key became required: that is the one
# case where the model must know whether the chart already sets the key. Every other prompt
# stays as it was. The excerpt is the first 400 lines, so the section also states the file's
# length and lists, for each newly required key, the lines of the FULL file whose key name
# matches it (a default can sit past line 400): absence from the excerpt is not evidence. A name
# match is not proof that the key is set under the required block, so each hit carries the path
# resolved from its indentation (block-style YAML only) and says whether it is the required one;
# a key set in flow style, through an alias or a merge key is not found, and the section says so. At most 20 keys per line and
# 120 in all are looked up: the others are listed as not looked up.
NEW_VALUES_SECTION=""
# shellcheck disable=SC2016  # literal backticks, nothing to expand
if grep -q 'now requires' <<< "$SCHEMA_CHANGES"; then
  FULL_VALUES="${WORK_TMP}/new-values.yaml"
  git show "${CURRENT_TAG}:${CHART_PATH}/values.yaml" > "$FULL_VALUES" 2>/dev/null || : > "$FULL_VALUES"
  # awk counts a last line without a newline, which wc -l does not.
  VALUES_LINES=$(awk 'END { print NR }' "$FULL_VALUES")
  NEW_VALUES=$(head -400 "$FULL_VALUES" || true)
  if [ "$VALUES_LINES" -gt 400 ]; then
    VALUES_HEAD="first 400 of ${VALUES_LINES} lines, TRUNCATED"
  else
    VALUES_HEAD="complete file, ${VALUES_LINES} lines"
  fi
  # One block per "now requires" line: the key names come from the backticks after "now requires:".
  REQ_EVIDENCE=""
  REQ_BUDGET=120
  REQ_SKIPPED=""
  REQ_SKIPPED_N=0
  REQ_SKIPPED_NAMES=0
  REQ_UNNAMED=0
  while IFS= read -r req_line; do
    req_block=$(sed -E 's/^- `([^`]*)` now requires: .*$/\1/' <<< "$req_line")
    req_idx=0
    while IFS= read -r req_key; do
      [ -n "$req_key" ] || continue
      req_idx=$((req_idx + 1))
      if [ "$req_idx" -gt 20 ] || [ "$REQ_BUDGET" -le 0 ]; then
        REQ_SKIPPED_N=$((REQ_SKIPPED_N + 1))
        if [ "$REQ_SKIPPED_NAMES" -lt 40 ]; then
          REQ_SKIPPED+="${REQ_SKIPPED:+, }\`${req_key}\`"
          REQ_SKIPPED_NAMES=$((REQ_SKIPPED_NAMES + 1))
        else
          REQ_UNNAMED=$((REQ_UNNAMED + 1))
        fi
        continue
      fi
      req_hits=$(bash "$(dirname "${BASH_SOURCE[0]}")/values-key-hits.sh" "$FULL_VALUES" "$req_block" "$req_key" || true)
      if [ -n "$req_hits" ]; then
        REQ_EVIDENCE+=$(printf 'Lines of the full values.yaml whose key name matches `%s`, at any depth (required under `%s`; block-style YAML only; check each path against the required block, a match under another block does not set it):\n%s\n' "$req_key" "$req_block" "$req_hits")$'\n'
      else
        REQ_EVIDENCE+=$(printf 'No line of the full values.yaml (all %s lines) matches `%s:` in block style (required under `%s`); flow-style forms, YAML aliases (`*anchor`) and merge keys (`<<:`) are not resolved, so this does not prove the key is unset.\n' "$VALUES_LINES" "$req_key" "$req_block")$'\n'
      fi
      REQ_BUDGET=$((REQ_BUDGET - 1))
    done < <(grep 'now requires: ' <<< "$req_line" | sed -E 's/^.* now requires: //; s/ \(a release fails.*$//' | { grep -oE '`[^`]+`' || true; } | tr -d '`')
    # A line the summary itself cut ("and N more") names keys that cannot be looked up here.
    req_cut=$({ grep -oE ', and [0-9]+ more \(a release fails' <<< "$req_line" || true; } | grep -oE '[0-9]+' || true)
    if [ -n "$req_cut" ]; then
      REQ_SKIPPED_N=$((REQ_SKIPPED_N + req_cut))
      REQ_SKIPPED+="${REQ_SKIPPED:+, }and ${req_cut} more required under \`${req_block}\` that the schema summary does not name"
    fi
  done < <(grep -E '^- `[^`]*` now requires: ' <<< "$SCHEMA_CHANGES" || true)
  if [ "$REQ_UNNAMED" -gt 0 ]; then
    REQ_SKIPPED+=", and ${REQ_UNNAMED} more"
  fi
  if [ "$REQ_SKIPPED_N" -gt 0 ]; then
    REQ_EVIDENCE+=$(printf 'Not looked up (cap reached): %s; check them in the raw values.yaml.\n' "$REQ_SKIPPED")$'\n'
  fi
  NEW_VALUES_SECTION=$(printf 'VALUES.YAML AT v%s (%s, sent because a key became required):\n%s' "$NEW_VERSION" "$VALUES_HEAD" "$NEW_VALUES")
  # Added outside the substitution, which would strip the blank line that ends the section.
  NEW_VALUES_SECTION+=$'\n\n'
  NEW_VALUES_SECTION+=$(printf 'EVIDENCE FROM THE FULL values.yaml AT v%s (computed here with awk, for the keys that became required, at most 20 keys per line and 120 in all: a name match is not proof that the key is set under the required block, and an excerpt that does not show a key proves nothing about it):\n%s' "$NEW_VERSION" "$REQ_EVIDENCE")
  NEW_VALUES_SECTION+=$'\n\n'
fi
UPGRADE_CMD="helm upgrade ${CHART_NAME} oci://registry-1.docker.io/lerianstudio/${PACKAGE_NAME} --version ${NEW_VERSION} -n ${CHART_NAME}"
DIFF_CMD="helm diff upgrade ${CHART_NAME} oci://registry-1.docker.io/lerianstudio/${PACKAGE_NAME} --version ${NEW_VERSION} -n ${CHART_NAME}"

# The chart README's own install command is the source of truth for registry, package and
# namespace: reuse it as upgrade/diff, swapping only the verb and the version. Continuation
# lines are joined; trailing comments, install-only flags (--create-namespace, --wait,
# --timeout), values flags (-f, --values, --set*: an upgrade without them keeps the stored
# release values) and any --version (placeholders may hold spaces) are dropped.
README_ARGS=$(sed -e ':loop' -e '/\\$/{N;s/\\\n[[:space:]]*/ /;b loop' -e '}' "${CHART_PATH}/README.md" 2>/dev/null \
  | grep -m1 -E '^[[:space:]]*(\$[[:space:]]*)?helm (upgrade --install|install) .*oci://' \
  | sed -E 's/^[[:space:]]*(\$[[:space:]]*)?helm (upgrade --install|install) //; s/[[:space:]]+#.*$//; s/[[:space:]]+--create-namespace//; s/[[:space:]]+--wait([[:space:]]|$)/\1/; s/[[:space:]]+--timeout[[:space:]]+[^[:space:]]+//; s/[[:space:]]+(-f|--values|--set|--set-string|--set-file|--set-json|--set-literal)([[:space:]]+|=)[^[:space:]]+//g; s/[[:space:]]+--version[[:space:]]+(<[^>]*>|[^[:space:]]+)//; s/[[:space:]]+/ /g' || true)
if [ -n "$README_ARGS" ]; then
  UPGRADE_CMD="helm upgrade ${README_ARGS} --version ${NEW_VERSION}"
  DIFF_CMD="helm diff upgrade ${README_ARGS} --version ${NEW_VERSION}"
fi

# Build the full prompt via jq to handle special characters safely. The large pieces go in as
# files (printf is a builtin, so no argument limit applies), byte for byte what the variables hold.
printf '%s' "$CHART_DIFF"         > "${WORK_TMP}/CHART_DIFF.txt"
printf '%s' "$VALUES_DIFF"        > "${WORK_TMP}/VALUES_DIFF.txt"
printf '%s' "$TEMPLATE_DIFF"      > "${WORK_TMP}/TEMPLATE_DIFF.txt"
printf '%s' "$SCHEMA_DIFF"        > "${WORK_TMP}/SCHEMA_DIFF.txt"
printf '%s' "$SCHEMA_SUMMARY"     > "${WORK_TMP}/SCHEMA_SUMMARY.txt"
printf '%s' "$NEW_VALUES_SECTION" > "${WORK_TMP}/NEW_VALUES_SECTION.txt"
printf '%s' "$EXAMPLES"           > "${WORK_TMP}/EXAMPLES.txt"
PROMPT_FILE="${WORK_TMP}/prompt.txt"
REQUEST_FILE="${WORK_TMP}/request.json"
jq -jn \
  --arg cn    "$CHART_NAME" \
  --arg bv    "$BASE_VERSION" \
  --arg nv    "$NEW_VERSION" \
  --arg bt    "$BUMP_TYPE" \
  --rawfile cdiff "${WORK_TMP}/CHART_DIFF.txt" \
  --rawfile vdiff "${WORK_TMP}/VALUES_DIFF.txt" \
  --rawfile tdiff "${WORK_TMP}/TEMPLATE_DIFF.txt" \
  --rawfile sdiff "${WORK_TMP}/SCHEMA_DIFF.txt" \
  --rawfile schg  "${WORK_TMP}/SCHEMA_SUMMARY.txt" \
  --rawfile nvals "${WORK_TMP}/NEW_VALUES_SECTION.txt" \
  --rawfile ex    "${WORK_TMP}/EXAMPLES.txt" \
  --arg tl    "$TITLE_LINE" \
  --arg sh    "$SECTION_HINT" \
  --arg cmd   "$UPGRADE_CMD" \
  --arg diff  "$DIFF_CMD" \
  '"You are writing a Helm upgrade GUIDE for operators who need to upgrade the \($cn) chart from v\($bv) to v\($nv).\n" +
   "This is NOT a changelog. It is a practical operator guide that explains WHAT changed, WHY it matters, and HOW to handle it.\n\n" +
   "CONTEXT:\n- Chart: \($cn)\n- Previous version: \($bv)\n- New version: \($nv)\n- Bump type: \($bt)\n\n" +
   "CHART.YAML DIFF:\n\($cdiff)\n\n" +
   "VALUES.YAML DIFF (first 400 lines):\n\($vdiff)\n\n" +
   "TEMPLATE FILE CHANGES:\n\($tdiff)\n\n" +
   "VALUES.SCHEMA.JSON DIFF (first 300 lines):\n\($sdiff)\n\n" +
   "VALUES.SCHEMA.JSON CHANGES (computed from the schema at both versions):\n\($schg)\n\n" +
   "\($nvals)" +
   "EXISTING UPGRADE DOCS (mandatory reference for format, depth, and writing style):\n\($ex)\n\n" +
   "INSTRUCTIONS:\n" +
   "1. The first line must be exactly: \($tl)\n" +
   "2. \($sh)\n" +
   "3. Match the depth and style of the existing docs exactly:\n" +
   "   - For every changed value: show a before/after table (| Setting | v\($bv) | v\($nv) |)\n" +
   "   - For every new or modified config block: show a concrete YAML example inside a ```yaml code block with the exact keys and values — never inline as plain text\n" +
   "   - For removed fields: show what was removed and what operators should do instead\n" +
   "   - For template changes: show a before/after using two labeled ```yaml code blocks (**Before (v\($bv)):** and **After (v\($nv)):**), then explain the operational impact\n" +
   "   - Use callout blocks (> **Note:**, > **Warning:**, > **Important:**) for important migration caveats\n" +
   "   - Include numbered migration steps when action is required from the operator\n" +
   "   - When a section has multiple options or scenarios, use #### for each option (e.g. #### Option 1: Keep existing, #### Option 2: Migrate)\n" +
   "   - For new configuration flags or fields, include a | Flag | Default | Description | table\n" +
   "   - Number feature subsections sequentially: ### 1. Feature name, ### 2. Feature name, etc.\n" +
   "   - Every bash, helm, or kubectl command (including examples, migration steps, and suggestions) must be inside a ```bash code block — never inline as plain text\n" +
   "   - Every YAML snippet (values overrides, configmap data, secret data, resource specs) must be inside a ```yaml code block — never inline as plain text\n" +
   "   - For every new environment variable added (in values.yaml, ConfigMap, or Deployment templates): list it with its key, default value, and a brief description of what it controls\n" +
   "   - Helm validates values against values.schema.json on every install and upgrade, so each line of VALUES.SCHEMA.JSON CHANGES is a configuration change even when values.yaml and the templates did not change: cover every line in a ## Configuration Reference section, naming every key exactly as listed. A key from a \"now accepts\" line that appears only in the schema changes (not in the values.yaml or template diffs) has no value set by the chart: say so and show where to set it. A key from a \"Keys the schema now declares\" line may already be set in values.yaml: do not state a default or call it new unless the values.yaml diff shows it. Never invent a default or a description. A \"now requires\" key fails an upgrade unless the merged values set it: the values.yaml at v\($nv) or the release values must set it, and a release value of null removes the chart default (Helm validates the values after merging). Decide from the EVIDENCE FROM THE FULL values.yaml section: the values.yaml excerpt can be truncated, and a key missing from the excerpt is not evidence that the chart does not set it. Each evidence hit carries the path resolved from its indentation: only a hit marked as setting the key under the required block shows that the chart sets it. If one does, say no action is needed unless the release values set that key to null, and tell an operator with a null override to remove it or replace it with a value. A hit marked as a chart default for one entry only (the required block is an additionalProperties entry or an array item) never shows that the chart covers the entries or list items the release values set: tell the operator that every entry or list item they set must carry the key (a list in the release values replaces the chart list wholesale). In every other case (no hit, hits only under other blocks, a key listed as not looked up, or a set that could be in flow style, behind a YAML alias or a merge key, which the evidence does not resolve) never say no action is needed: tell the operator to make sure the key is set in the release values, and to check the chart default in the values.yaml at v\($nv). A \"rejects keys its schema does not declare\" line means a key the schema does not list now fails validation: tell the operator to check the release values for such keys. A \"changed the rule for which key names it accepts\" line has no key list: read the rule in the raw diff\n" +
   "4. The second-to-last section must always be:\n## Preview changes before upgrading\n```bash\n\($diff)\n```\n> **Note:** Requires the [helm-diff plugin](https://github.com/databus23/helm-diff). Install with: `helm plugin install https://github.com/databus23/helm-diff`\n\n" +
   "5. The final section must always be:\n## Command to upgrade\n```bash\n\($cmd)\n```\n" +
   "6. Heading and ToC rules:\n" +
   "   - Use ## for top-level sections and ### for subsections — never skip levels\n" +
   "   - Section names must be short and consistent: prefer nouns (e.g. Resource Changes, New Variables, Migration Steps) over long descriptive phrases\n" +
   "   - The ToC must use bold links for top-level sections and plain links for subsections, exactly like: - **[Section Title](#section-title)** with indented   - [Subsection](#subsection) entries below each\n" +
   "   - Group related changes under one ## section with ### subsections instead of creating a separate ## per field\n" +
   "7. This is a Helm chart upgrade guide — all operator instructions must use Helm (values overrides, helm upgrade flags). Never suggest kubectl commands to apply, patch, or create resources directly. If a new secret or config value is required, instruct the operator to set it via values.yaml or --set, not via kubectl.\n" +
   "8. The entire document must be written in English — no exceptions.\n" +
   "9. Base content ONLY on what the diffs show. Do not invent changes not in the diff. Never call the upgrade a no-op, or say it has no configuration changes, when VALUES.SCHEMA.JSON DIFF is not empty.\n" +
   "10. Output ONLY the markdown content. Do not wrap output in code fences."' > "$PROMPT_FILE"

if [ -n "${ANTHROPIC_API_KEY:-}" ]; then
  echo "🤖 Using Anthropic API (claude-sonnet-4-6)"
  jq -n \
    --rawfile prompt "$PROMPT_FILE" \
    '{model: "claude-sonnet-4-6", max_tokens: 8000, messages: [{role: "user", content: $prompt}]}' > "$REQUEST_FILE"

  HTTP_CODE=$(curl -s -w "%{http_code}" --max-time 180 --connect-timeout 10 \
    -o /tmp/upgrade_doc_response.json \
    https://api.anthropic.com/v1/messages \
    -H "content-type: application/json" \
    -H "x-api-key: $ANTHROPIC_API_KEY" \
    -H "anthropic-version: 2023-06-01" \
    --data-binary "@${REQUEST_FILE}")

  PROVIDER="Anthropic"
  CONTENT_EXPR='.content[0].text // empty'

elif [ -n "${OPENROUTER_API_KEY:-}" ]; then
  echo "🤖 Using OpenRouter ($OPENAI_MODEL)"
  jq -n \
    --arg model  "$OPENAI_MODEL" \
    --rawfile prompt "$PROMPT_FILE" \
    '{model: $model, messages: [{role: "user", content: $prompt}], temperature: 0.3, max_tokens: 8000}' > "$REQUEST_FILE"

  HTTP_CODE=$(curl -s -w "%{http_code}" --max-time 180 --connect-timeout 10 \
    -o /tmp/upgrade_doc_response.json \
    https://openrouter.ai/api/v1/chat/completions \
    -H "Content-Type: application/json" \
    -H "Authorization: Bearer $OPENROUTER_API_KEY" \
    -H "HTTP-Referer: https://github.com/${GITHUB_REPOSITORY}" \
    -H "X-Title: Helm Upgrade Doc" \
    --data-binary "@${REQUEST_FILE}")

  PROVIDER="OpenRouter"
  CONTENT_EXPR='.choices[0].message.content // empty'

else
  echo "❌ Neither anthropic-api-key nor openrouter-api-key is set"
  exit 1
fi

if [ "$HTTP_CODE" -ge 400 ]; then
  echo "❌ ${PROVIDER} API returned HTTP $HTTP_CODE"
  cat /tmp/upgrade_doc_response.json 2>/dev/null || true
  rm -f /tmp/upgrade_doc_response.json
  exit 1
fi

CONTENT=$(jq -r "$CONTENT_EXPR" /tmp/upgrade_doc_response.json)
rm -f /tmp/upgrade_doc_response.json

if [ -z "$CONTENT" ]; then
  echo "❌ No content returned by the API"
  exit 1
fi

FIRST_LINE=$(echo "$CONTENT" | head -1)
if echo "$FIRST_LINE" | grep -q '^```'; then
  CONTENT=$(echo "$CONTENT" | sed '1d; $d')
fi

CONTENT=$(printf '%s\n' "$CONTENT" | strip_liquid_raw)

# Schema guard: a values.schema.json change the guide left out is added in a section written
# here, above the preview section. Each backticked key in the summary is looked up by its last
# dotted segment, so a path the model wrote as YAML (streamingHub:/configmap:) still counts.
# Regex patterns and the (root) marker are not keys and are skipped.
if [ -n "$SCHEMA_CHANGES" ]; then
  SCHEMA_MISSING=false
  # shellcheck disable=SC2016  # literal backticks, nothing to expand
  SCHEMA_NAMES=$({ grep -oE '`[^`]+`' <<< "$SCHEMA_CHANGES" || true; } | tr -d '`"' | sort -u)
  while IFS= read -r name; do
    name=${name//\[\]/}
    if [ -z "$name" ] || [ "$name" = "(root)" ]; then continue; fi
    if grep -qE '[][^$\\()*+?|{}]' <<< "$name"; then continue; fi
    segment=${name##*.}
    if [ "$segment" = "<any>" ] && [ "$name" != "$segment" ]; then
      name=${name%.*}
      segment=${name##*.}
    fi
    if ! grep -qF -- "$segment" <<< "$CONTENT"; then
      SCHEMA_MISSING=true
      break
    fi
  done <<< "$SCHEMA_NAMES"
  if [ "$SCHEMA_MISSING" = true ]; then
    echo "::warning::The generated guide left out values.schema.json changes; adding them"
    # shellcheck disable=SC2016  # literal backticks, nothing to expand
    SCHEMA_SECTION=$(printf '## Values Schema Changes\n\nHelm validates release values against `values.schema.json` on every install and upgrade. Between v%s and v%s it changed:\n\n%s' "$BASE_VERSION" "$NEW_VERSION" "$SCHEMA_CHANGES")
    CONTENT=$(SCHEMA_SECTION="$SCHEMA_SECTION" awk '
      !toc && /^- \*\*\[Preview changes before upgrading\]/ { print "- **[Values Schema Changes](#values-schema-changes)**"; toc = 1 }
      !done && /^## Preview changes before upgrading/ { print ENVIRON["SCHEMA_SECTION"]; print ""; done = 1 }
      { print }
      END { if (!done) { print ""; print ENVIRON["SCHEMA_SECTION"] } }' <<< "$CONTENT")
  fi
fi

# The prompt forbids calling a schema change a no-op, but the model can still do it: flag the
# wording for review, the text itself is left as the model wrote it.
if [ -n "$SCHEMA_DIFF" ] && grep -qiE 'no-op|no configuration changes|no new configuration|no config changes' <<< "$CONTENT"; then
  echo "::warning::values.schema.json changed, but the generated guide may describe the upgrade as a no-op or as having no configuration changes; review it before merging"
fi

if printf '%s' "$CONTENT" | grep -qE '\{\{|\{%'; then
  CONTENT=$(printf '<!-- {%% raw %%} -->\n%s\n<!-- {%% endraw %%} -->' "$CONTENT")
fi

mkdir -p "$DOCS_PATH"
printf '%s\n' "$CONTENT" > "$DOC_FILE"

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "📄 Generated: $DOC_FILE"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
head -30 "$DOC_FILE"
echo "..."
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

echo "doc_generated=true" >> "$GITHUB_OUTPUT"
echo "doc_path=$DOC_FILE" >> "$GITHUB_OUTPUT"
