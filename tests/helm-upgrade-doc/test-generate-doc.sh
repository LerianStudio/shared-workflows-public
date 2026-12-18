#!/usr/bin/env bash
# shellcheck disable=SC2016  # fixture text with literal backticks, nothing to expand
# shellcheck disable=SC2317,SC2329  # helpers are called through ok
# Runs src/docs/helm-upgrade-doc/scripts/generate-doc.sh against a fixture chart repository
# with a stub curl first on PATH: the stub records the request body and answers with a canned
# model output. Checks what the model is sent about values.schema.json and what the guard
# adds when the answer leaves a schema change out. Requires bash, git and jq.
set -euo pipefail

SCRIPT="${SCRIPT:-$(cd -- "$(dirname -- "$0")/../.." && pwd)/src/docs/helm-upgrade-doc/scripts/generate-doc.sh}"
[[ -f ${SCRIPT} ]] || { echo "not ok - generate-doc.sh not found at ${SCRIPT}" >&2; exit 1; }

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT

# Stub curl: copies the --data-binary @file body, writes the canned answer to the -o file, reports HTTP 200.
mkdir -p "${WORK}/bin"
cat > "${WORK}/bin/curl" <<'STUB'
#!/usr/bin/env bash
out=""; body=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    --data-binary) body="${2#@}"; shift 2 ;;
    *) shift ;;
  esac
done
cp "${body}" "${STUB_OUT}/request.json"
# The prompt file the script wrote sits next to the request body it sent.
cp "$(dirname "${body}")/prompt.txt" "${STUB_OUT}/prompt-written.txt"
jq -n --rawfile t "${CANNED_DOC}" '{content: [{type: "text", text: $t}]}' > "${out}"
printf '200'
STUB
chmod +x "${WORK}/bin/curl"

# Canned model outputs.
cat > "${WORK}/canned-bad.md" <<'DOC'
# Helm Upgrade from v1.0.0 to v1.1.0

## Topics

- **[Preview changes before upgrading](#preview-changes-before-upgrading)**
- **[Command to upgrade](#command-to-upgrade)**

This is a minor release with no configuration changes.

## Preview changes before upgrading

```bash
helm diff upgrade demo
```

## Command to upgrade

```bash
helm upgrade demo
```
DOC
cat > "${WORK}/canned-good.md" <<'DOC'
# Helm Upgrade from v1.0.0 to v1.1.0

## Topics

- **[Configuration Reference](#configuration-reference)**
- **[Preview changes before upgrading](#preview-changes-before-upgrading)**
- **[Command to upgrade](#command-to-upgrade)**

## Configuration Reference

`app.cfg` now accepts `NEW_KEY`.

## Preview changes before upgrading

```bash
helm diff upgrade demo
```

## Command to upgrade

```bash
helm upgrade demo
```
DOC
{ cat "${WORK}/canned-good.md"; printf '\nExample: `{{ .Values.app.cfg }}`\n'; } > "${WORK}/canned-liquid.md"
{ cat "${WORK}/canned-bad.md"; printf '\nExample: `{{ .Values.app.cfg }}`\n'; } > "${WORK}/canned-liquid-bad.md"

# Fixture repository: a chart whose commits change the schema in different ways.
REPO="${WORK}/repo"
git init -q -b main "${REPO}"
g() { git -C "${REPO}" -c tag.gpgSign=false -c commit.gpgSign=false "$@"; }
g config user.email test@example.com
g config user.name test
mkdir -p "${REPO}/charts/demo/docs"
printf 'apiVersion: v2\nname: demo\nversion: 1.0.0\n' > "${REPO}/charts/demo/Chart.yaml"
printf 'app:\n  cfg: {}\n' > "${REPO}/charts/demo/values.yaml"
printf '# Helm Upgrade from v0.9.0 to v1.0.0\n\nExample guide.\n' > "${REPO}/charts/demo/docs/UPGRADE-1.0.md"
schema() { # <enum json> <description>
  jq -n --argjson e "$1" --arg d "$2" \
    '{properties:{app:{type:"object",description:$d,properties:{cfg:{type:"object",propertyNames:{enum:$e}}}}}}' \
    > "${REPO}/charts/demo/values.schema.json"
}
release() { # <tag> <message>
  g add -A
  g commit -qm "$2"
  g tag "$1"
}
schema '["A","B"]' "App settings"
release demo-v1.0.0 "chart 1.0.0"
schema '["A","B","NEW_KEY"]' "App settings"
release demo-v1.1.0 "schema enum gains a key"
printf 'app:\n  cfg: {}\n  extra: true\n' > "${REPO}/charts/demo/values.yaml"
release demo-v1.2.0 "values only"
schema '["A","B","NEW_KEY"]' "App settings, reworded"
release demo-v1.3.0 "schema description only"
printf '{not json\n' > "${REPO}/charts/demo/values.schema.json"
release demo-v1.4.0 "schema broken"
rm "${REPO}/charts/demo/values.schema.json"
release demo-v1.5.0 "schema removed"
schema '["A","B","NEW_KEY"]' "App settings"
release demo-v1.6.0 "schema restored"
jq '.properties.app.required = ["cfg"]' "${REPO}/charts/demo/values.schema.json" > "${WORK}/s.json"
cp "${WORK}/s.json" "${REPO}/charts/demo/values.schema.json"
release demo-v1.7.0 "schema requires a key"
# A release with a large values.yaml and a large template: the prompt passes 140 KB, more than one
# argument may hold on Linux (131072 bytes).
big() { # <lines> <key prefix>
  awk -v n="$1" -v p="$2" 'BEGIN { for (i = 0; i < n; i++) { printf "  %s%d: \"", p, i; for (j = 0; j < 390; j++) printf "x"; print "\"" } }'
}
{ cat "${REPO}/charts/demo/values.yaml"; echo "big:"; big 190 k; } > "${WORK}/v.yaml"
cp "${WORK}/v.yaml" "${REPO}/charts/demo/values.yaml"
mkdir -p "${REPO}/charts/demo/templates"
{ echo "data:"; big 190 t; } > "${REPO}/charts/demo/templates/big.yaml"
release demo-v1.8.0 "large values and template"
# A required key whose chart default sits past line 400 of values.yaml, next to a required key the
# chart does not set at all.
{ cat "${REPO}/charts/demo/values.yaml"; echo "filler:"; awk 'BEGIN { for (i = 0; i < 450; i++) printf "  f%d: 1\n", i }'; echo "late:"; echo "  setting: 7"; } > "${WORK}/v.yaml"
cp "${WORK}/v.yaml" "${REPO}/charts/demo/values.yaml"
jq '.properties.late = {type:"object",properties:{setting:{type:"integer"},ghost:{type:"integer"}}}' "${REPO}/charts/demo/values.schema.json" > "${WORK}/s.json"
cp "${WORK}/s.json" "${REPO}/charts/demo/values.schema.json"
release demo-v1.9.0 "late block declared"
jq '.properties.late.required = ["setting","ghost"]' "${REPO}/charts/demo/values.schema.json" > "${WORK}/s.json"
cp "${WORK}/s.json" "${REPO}/charts/demo/values.schema.json"
release demo-v1.10.0 "late block requires keys"

# Required keys that need evidence beyond a name match. In values.yaml: the same key name under a
# different block (alpha), a "key:" line inside a block scalar (beta), a key set in flow style
# (gamma) and a key set in block style under the required block (delta).
{ cat "${REPO}/charts/demo/values.yaml"; cat <<'YAML'
decoy:
  alpha: 1
notes:
  text: |
    beta: 2
flowblk: {gamma: 3}
mix:
  delta: 1
YAML
} > "${WORK}/v.yaml"
cp "${WORK}/v.yaml" "${REPO}/charts/demo/values.yaml"
jq '.properties.mix = {type:"object",properties:{alpha:{},beta:{},gamma:{},delta:{}}}
  | .properties.many = {type:"object",properties:([range(25) | {key:"k\(.)",value:{}}] | from_entries)}
  | .properties += ([range(7) | {key:"b\(.)",value:{type:"object",properties:([range(20) | {key:"c\(.)",value:{}}] | from_entries)}}] | from_entries)' \
  "${REPO}/charts/demo/values.schema.json" > "${WORK}/s.json"
cp "${WORK}/s.json" "${REPO}/charts/demo/values.schema.json"
release demo-v1.11.0 "evidence blocks declared"
jq '.properties.mix.required = ["alpha","beta","gamma","delta"]
  | .properties.many.required = [range(25) | "k\(.)"]' "${REPO}/charts/demo/values.schema.json" > "${WORK}/s.json"
cp "${WORK}/s.json" "${REPO}/charts/demo/values.schema.json"
release demo-v1.12.0 "mix and many require keys"
jq '.properties |= with_entries(if (.key | test("^b[0-9]$")) then .value.required = [range(20) | "c\(.)"] else . end)' \
  "${REPO}/charts/demo/values.schema.json" > "${WORK}/s.json"
cp "${WORK}/s.json" "${REPO}/charts/demo/values.schema.json"
release demo-v1.13.0 "seven blocks require 20 keys each"

# A values.yaml of 401 lines whose last line has no newline (wc -l reads 400): an entry block with a
# chart default for one entry (services.api.port) and a list with one chart item (hosts[].host).
{
  printf 'services:\n  api:\n    port: 80\nother: 1\nhosts:\n  - host: a\n'
  awk 'BEGIN { for (i = 1; i <= 394; i++) printf "z%d: 1\n", i; printf "zlast: 1" }'
} > "${REPO}/charts/demo/values.yaml"
jq '.properties.services = {type:"object",additionalProperties:{type:"object",properties:{port:{type:"integer"}}}}
  | .properties.hosts = {type:"array",items:{type:"object",properties:{host:{type:"string"}}}}' \
  "${REPO}/charts/demo/values.schema.json" > "${WORK}/s.json"
cp "${WORK}/s.json" "${REPO}/charts/demo/values.schema.json"
release demo-v1.14.0 "entry and list blocks declared"
jq '.properties.services.additionalProperties.required = ["port"] | .properties.hosts.items.required = ["host"]' \
  "${REPO}/charts/demo/values.schema.json" > "${WORK}/s.json"
cp "${WORK}/s.json" "${REPO}/charts/demo/values.schema.json"
release demo-v1.15.0 "entries and list items require a key"

fail=0
n=0
ok() { # <label> <command...>: passes when the command succeeds
  local label="$1"
  shift
  n=$((n + 1))
  if "$@"; then
    echo "ok ${n} - ${label}"
  else
    echo "not ok ${n} - ${label}"
    fail=1
  fi
}

quiet() { "$@" > /dev/null; } # run a command, keep only its exit status
lacks() { ! grep -qF -- "$1" "$2"; } # <text> <file>: the file does not hold the text

run() { # <name> <base version> <new version> <prev tag> <current tag> <canned file>
  OUT="${WORK}/out/$1"
  mkdir -p "${OUT}/docs"
  cp "${REPO}/charts/demo/docs/UPGRADE-1.0.md" "${OUT}/docs/"
  DOC="${OUT}/docs/UPGRADE-${3%.*}.md"
  (cd "${REPO}" && PATH="${WORK}/bin:${PATH}" STUB_OUT="${OUT}" CANNED_DOC="$6" \
    ANTHROPIC_API_KEY=stub OPENROUTER_API_KEY="" OPENAI_MODEL=x \
    CHART_PATH=charts/demo DOCS_PATH="${OUT}/docs" CHART_NAME=demo BUMP_TYPE=minor \
    BASE_VERSION="$2" NEW_VERSION="$3" PREV_TAG="$4" CURRENT_TAG="$5" \
    GITHUB_OUTPUT="${OUT}/github_output" GITHUB_REPOSITORY=example/charts \
    bash "${SCRIPT}") > "${OUT}/log.txt" 2>&1 || { echo "not ok - $1: generate-doc.sh failed"; cat "${OUT}/log.txt"; exit 1; }
  jq -r '.messages[0].content' "${OUT}/request.json" > "${OUT}/prompt.txt"
}
# The line after the summary header in the prompt.
summary_line() { grep -A1 -F 'VALUES.SCHEMA.JSON CHANGES (computed' "${OUT}/prompt.txt" | tail -1; }
line_of() { grep -nF -- "$1" "${DOC}" | head -1 | cut -d: -f1; }
# The line of <pattern> minus the line of <earlier pattern> equals <gap>; false when either is missing.
line_gap() { # <earlier pattern> <pattern> <gap>
  local a b
  a=$(line_of "$1")
  b=$(line_of "$2")
  [[ -n ${a} && -n ${b} ]] && [[ $((b - a)) -eq $3 ]]
}
# <pattern> sits strictly between <low pattern> and <high pattern>; false when any is missing.
line_between() { # <pattern> <low pattern> <high pattern>
  local x lo hi
  x=$(line_of "$1")
  lo=$(line_of "$2")
  hi=$(line_of "$3")
  [[ -n ${x} && -n ${lo} && -n ${hi} ]] && [[ ${x} -gt ${lo} && ${x} -lt ${hi} ]]
}

# 1. Schema enum changed, answer leaves the key out: the guard adds the section.
run bad 1.0.0 1.1.0 demo-v1.0.0 demo-v1.1.0 "${WORK}/canned-bad.md"
ok "prompt carries the raw schema diff" grep -qF 'VALUES.SCHEMA.JSON DIFF (first 300 lines):' "${OUT}/prompt.txt"
ok "raw schema diff has the added enum value" grep -qE '^\+ +"NEW_KEY"' "${OUT}/prompt.txt"
ok "prompt carries the computed summary line" test "$(summary_line)" = '- `app.cfg` now accepts: `NEW_KEY`'
ok "no values.yaml section when no key became required" bash -c '! grep -qF "VALUES.YAML AT" "$1"' _ "${OUT}/prompt.txt"
ok "prompt rule: a required key the chart sets needs no action, unless a release value nulls it" grep -qF 'say no action is needed unless the release values set that key to null' "${OUT}/prompt.txt"
ok "prompt rule: a null override is removed or replaced" grep -qF 'tell an operator with a null override to remove it or replace it with a value' "${OUT}/prompt.txt"
ok "prompt rule: absence from the excerpt is not evidence" grep -qF 'a key missing from the excerpt is not evidence' "${OUT}/prompt.txt"
ok "prompt rule: schema changes are configuration changes" grep -qF 'cover every line in a ## Configuration Reference section' "${OUT}/prompt.txt"
ok "prompt rule: never call it a no-op" grep -qF 'Never call the upgrade a no-op' "${OUT}/prompt.txt"
ok "guard section lands right before the preview section" \
  line_gap '- `app.cfg` now accepts: `NEW_KEY`' '## Preview changes before upgrading' 2
ok "guard section heading comes before its summary" \
  line_between '- `app.cfg` now accepts: `NEW_KEY`' '## Values Schema Changes' '## Preview changes before upgrading'
ok "guard section lists the summary" grep -qF -- '- `app.cfg` now accepts: `NEW_KEY`' "${DOC}"
ok "guard adds a ToC line before the preview entry" \
  line_between '- **[Values Schema Changes](#values-schema-changes)**' '## Topics' '- **[Preview changes before upgrading]'
ok "prompt tells the model the summary lists only key-level changes" grep -qF 'This list covers only key-level changes' "${OUT}/prompt.txt"
ok "prompt says changes under a \$ref, definitions or conditionals are not listed" \
  grep -qF 'The list is not complete: changes under a `$ref`, under definitions or `$defs`, or inside conditionals (if/then/else, not, anyOf/oneOf) are not listed and must be read from the raw diff.' "${OUT}/prompt.txt"
ok "prompt tells the model what the unlisted changes are" grep -qF 'Type, default, min/max and description changes are not listed: read the raw diff above' "${OUT}/prompt.txt"
ok "prompt explains the <any> path notation" grep -qF '`<any>` is an additionalProperties entry' "${OUT}/prompt.txt"
ok "prompt explains the [] path notation" grep -qF '`[]` is an array item' "${OUT}/prompt.txt"
ok "the no-op wording in the answer is flagged" grep -qF '::warning::values.schema.json changed, but the generated guide may describe the upgrade as a no-op' "${OUT}/log.txt"
ok "the model text is not edited by the no-op check" grep -qF 'This is a minor release with no configuration changes.' "${DOC}"
ok "guard emits a warning" grep -qF '::warning::The generated guide left out values.schema.json changes' "${OUT}/log.txt"
ok "doc_generated=true and doc_path in GITHUB_OUTPUT" \
  grep -qxF "doc_path=${DOC}" "${OUT}/github_output"
ok "doc_generated output" grep -qxF 'doc_generated=true' "${OUT}/github_output"

# 2. The answer names the key: written byte for byte, no section.
run good 1.0.0 1.1.0 demo-v1.0.0 demo-v1.1.0 "${WORK}/canned-good.md"
ok "an answer that names the key is written as is" cmp -s "${DOC}" "${WORK}/canned-good.md"
ok "no warning when nothing is left out" bash -c '! grep -qF "::warning::" "$1"' _ "${OUT}/log.txt"

# 3. Schema untouched: "None." and no section.
run none 1.1.0 1.2.0 demo-v1.1.0 demo-v1.2.0 "${WORK}/canned-bad.md"
ok "unchanged schema sends None." test "$(summary_line)" = 'None.'
ok "unchanged schema adds no section" bash -c '! grep -qF "Values Schema Changes" "$1"' _ "${DOC}"
ok "unchanged schema, no-op answer: no no-op warning" bash -c '! grep -qF "::warning::" "$1"' _ "${OUT}/log.txt"

# 4. Schema changed in a way the summary does not list.
run unsummarised 1.2.0 1.3.0 demo-v1.2.0 demo-v1.3.0 "${WORK}/canned-bad.md"
ok "schema changed but not summarised: prompt points to the raw diff" \
  test "$(summary_line)" = 'Not summarised: read the raw diff above (type, min/max, default and description changes are not listed here)'
ok "raw diff holds the description change" grep -qE '^\+ +"description": "App settings, reworded"' "${OUT}/prompt.txt"
ok "no guard section without a summary" bash -c '! grep -qF "Values Schema Changes" "$1"' _ "${DOC}"

# 5. Schema that no longer parses: warning, raw diff only.
run broken 1.3.0 1.4.0 demo-v1.3.0 demo-v1.4.0 "${WORK}/canned-bad.md"
ok "unparsable schema warns" grep -qF '::warning::Could not parse charts/demo/values.schema.json' "${OUT}/log.txt"
ok "unparsable schema is still handed over as a raw diff" \
  test "$(summary_line)" = 'Not summarised: read the raw diff above (type, min/max, default and description changes are not listed here)'

# 6. Schema removed: a summary line without keys, nothing for the guard to look up.
run removed 1.4.0 1.5.0 demo-v1.3.0 demo-v1.5.0 "${WORK}/canned-bad.md"
ok "removed schema is summarised" test "$(summary_line)" = '- The chart no longer ships a values.schema.json file: Helm stops validating release values'
ok "removed schema with no keys does not trip the guard" bash -c '! grep -qF "left out values.schema.json changes" "$1"' _ "${OUT}/log.txt"
ok "removed schema with a no-op answer is flagged" grep -qF 'may describe the upgrade as a no-op' "${OUT}/log.txt"

# 7. A key became required: the values.yaml at the new version is sent, and only then.
run required 1.6.0 1.7.0 demo-v1.6.0 demo-v1.7.0 "${WORK}/canned-bad.md"
ok "required key: summary has the now requires line" grep -qF '`app` now requires: `cfg`' "${OUT}/prompt.txt"
ok "required key: prompt carries the values.yaml at the new version" grep -qF 'VALUES.YAML AT v1.7.0 (complete file, 3 lines, sent because a key became required):' "${OUT}/prompt.txt"
ok "required key: the values.yaml content is in the prompt" grep -qF '  extra: true' "${OUT}/prompt.txt"
ok "required key: evidence section lists the matching lines of the full file" grep -qF -- '2:  cfg: {}' "${OUT}/prompt.txt"
ok "required key: the hit says it sets the key under the required block" grep -qF 'path `app.cfg`: sets `cfg` under `app`' "${OUT}/prompt.txt"
# The header of the next section starts its own line, after a blank line (exact-line match).
header_context() { # <header line>: blank line before it, then the last evidence line
  [[ -n $1 ]] && [[ $1 -gt 2 ]] \
    && [[ "$(sed -n "$(($1 - 1))p" "${OUT}/prompt.txt")" == '' ]] \
    && [[ "$(sed -n "$(($1 - 2))p" "${OUT}/prompt.txt")" == '  -> path `app.cfg`: sets `cfg` under `app`' ]]
}
header='EXISTING UPGRADE DOCS (mandatory reference for format, depth, and writing style):'
header_line=$({ grep -nxF -- "${header}" "${OUT}/prompt.txt" || true; } | head -1 | cut -d: -f1)
ok "required key: EXISTING UPGRADE DOCS header starts its own line" test -n "${header_line}"
ok "required key: the header is preceded by a blank line and the last evidence line" \
  header_context "${header_line}"

# 8. Liquid raw wrapping still applies, around the guard section too.
run liquid 1.0.0 1.1.0 demo-v1.0.0 demo-v1.1.0 "${WORK}/canned-liquid.md"
ok "Liquid raw block opens the file" test "$(head -1 "${DOC}")" = '<!-- {% raw %} -->'
ok "Liquid raw block closes the file" test "$(tail -1 "${DOC}")" = '<!-- {% endraw %} -->'

# 9. The guard fires and the answer holds {{: the raw block covers the guard section as well.
run liquidguard 1.0.0 1.1.0 demo-v1.0.0 demo-v1.1.0 "${WORK}/canned-liquid-bad.md"
ok "Liquid + guard: the guard fired" grep -qF 'left out values.schema.json changes' "${OUT}/log.txt"
ok "Liquid + guard: raw block opens the file" test "$(head -1 "${DOC}")" = '<!-- {% raw %} -->'
ok "Liquid + guard: raw block closes the file" test "$(tail -1 "${DOC}")" = '<!-- {% endraw %} -->'
ok "Liquid + guard: the guard section is inside the raw block" \
  line_between '## Values Schema Changes' '<!-- {% raw %} -->' '<!-- {% endraw %} -->'
ok "Liquid + guard: the model {{ is inside the raw block" \
  line_between '{{ .Values.app.cfg }}' '<!-- {% raw %} -->' '<!-- {% endraw %} -->'

# 10. A prompt over 140 KB (the pieces are each under 128 KiB) still goes out: it travels in files.
run large 1.7.0 1.8.0 demo-v1.7.0 demo-v1.8.0 "${WORK}/canned-bad.md"
ok "large prompt: over 140 KB" test "$(wc -c < "${OUT}/prompt.txt")" -gt 140000
# The request body must carry the prompt the script wrote, not a copy derived from the request itself,
# and the last rule of the prompt (the end of a 140 KB message) must have survived.
ok "large prompt: the script wrote over 140 KB" test "$(wc -c < "${OUT}/prompt-written.txt")" -gt 140000
ok "large prompt: the request body carries all of the written prompt" \
  quiet jq -e --rawfile p "${OUT}/prompt-written.txt" '.messages[0].content == ($p | rtrimstr("\n"))' "${OUT}/request.json"
ok "large prompt: the request body ends with the last prompt rule" \
  quiet jq -e '.messages[0].content | endswith("Do not wrap output in code fences.")' "${OUT}/request.json"
ok "large prompt: the guide was written" test -s "${DOC}"
ok "large prompt: the API key is not printed" bash -c '! grep -qF "stub" "$1"' _ "${OUT}/log.txt"

# 11. A required key whose default sits past line 400, and one the chart never sets: the prompt says
# the excerpt is truncated and carries the matching lines of the full file as evidence.
run late 1.9.0 1.10.0 demo-v1.9.0 demo-v1.10.0 "${WORK}/canned-bad.md"
ok "late key: summary lists both required keys" grep -qF '`late` now requires: `setting`, `ghost`' "${OUT}/prompt.txt"
ok "late key: the header states the total and that the excerpt is truncated" \
  grep -qE '^VALUES\.YAML AT v1\.10\.0 \(first 400 of [0-9]+ lines, TRUNCATED, sent because a key became required\):$' "${OUT}/prompt.txt"
ok "late key: the default is not in the 400-line excerpt" bash -c '! sed -n "/^VALUES.YAML AT/,/^EVIDENCE FROM/p" "$1" | grep -qF "  setting: 7"' _ "${OUT}/prompt.txt"
ok "late key: the evidence carries the default with its line number" grep -qE '^[0-9]+:  setting: 7$' "${OUT}/prompt.txt"
ok "late key: the evidence names the block the key is required under" grep -qF 'key name matches `setting`, at any depth (required under `late`' "${OUT}/prompt.txt"
ok "late key: the hit is marked as setting the key under the block" grep -qF 'path `late.setting`: sets `setting` under `late`' "${OUT}/prompt.txt"
ok "late key: a key with no block-style line says what is not checked" \
  grep -qE '^No line of the full values.yaml \(all [0-9]+ lines\) matches `ghost:` in block style \(required under `late`\); flow-style forms, YAML aliases \(`\*anchor`\) and merge keys \(`<<:`\) are not resolved' "${OUT}/prompt.txt"
ok "late key: the old claim that no line sets the key is gone" lacks 'sets `ghost`' "${OUT}/prompt.txt"
ok "prompt rule: no action only for a hit under the required block" \
  grep -qF 'only a hit marked as setting the key under the required block shows that the chart sets it' "${OUT}/prompt.txt"
ok "prompt rule: otherwise never say no action is needed, check the chart default" \
  grep -qF 'never say no action is needed: tell the operator to make sure the key is set in the release values, and to check the chart default' "${OUT}/prompt.txt"

# 12. Name matches are not proof: same name under another block, a block scalar, a flow-style set.
run mix 1.11.0 1.12.0 demo-v1.11.0 demo-v1.12.0 "${WORK}/canned-bad.md"
ok "mix: the same name under another block is a hit that is not under the required block" \
  grep -qF 'path `decoy.alpha`: not under `mix`, it does not set the required key' "${OUT}/prompt.txt"
ok "mix: the same name under another block is not called set" lacks 'sets `alpha`' "${OUT}/prompt.txt"
ok "mix: a key: line inside a block scalar is not a key" \
  grep -qE '^No line of the full values.yaml \(all [0-9]+ lines\) matches `beta:` in block style \(required under `mix`\)' "${OUT}/prompt.txt"
ok "mix: a key set in flow style gets the conservative wording" \
  grep -qE '^No line of the full values.yaml \(all [0-9]+ lines\) matches `gamma:` in block style \(required under `mix`\); flow-style forms, YAML aliases \(`\*anchor`\) and merge keys \(`<<:`\) are not resolved, so this does not prove the key is unset\.$' "${OUT}/prompt.txt"
ok "mix: a flow-style key is not called set" lacks 'sets `gamma`' "${OUT}/prompt.txt"
ok "mix: a block-style key under the required block is marked as set" \
  grep -qF 'path `mix.delta`: sets `delta` under `mix`' "${OUT}/prompt.txt"
ok "mix: the name matches are labelled as such, with the path check" \
  grep -qF 'whose key name matches `alpha`, at any depth (required under `mix`; block-style YAML only; check each path against the required block' "${OUT}/prompt.txt"
ok "mix: the evidence header says what the evidence is" grep -qF 'a name match is not proof that the key is set under the required block' "${OUT}/prompt.txt"

# 13. 25 required keys under one block: 20 are looked up, the other 5 are named.
ok "many: the first 20 keys have evidence" grep -qF 'whose key name matches `k19`' "${OUT}/prompt.txt"
ok "many: key 21 has no evidence" lacks 'whose key name matches `k20`' "${OUT}/prompt.txt"
ok "many: the keys past the cap are listed as not looked up" \
  grep -qxF 'Not looked up (cap reached): `k20`, `k21`, `k22`, `k23`, `k24`; check them in the raw values.yaml.' "${OUT}/prompt.txt"
ok "no cap notice when every key is looked up" lacks 'Not looked up' "${WORK}/out/required/prompt.txt"

# 14. 140 required keys over seven blocks: the total cap of 120 applies, the rest are named.
run total 1.12.0 1.13.0 demo-v1.12.0 demo-v1.13.0 "${WORK}/canned-bad.md"
ok "total cap: the 120th key has evidence" grep -qF 'matches `c19:` in block style (required under `b5`)' "${OUT}/prompt.txt"
ok "total cap: key 121 has no evidence" lacks 'matches `c0:` in block style (required under `b6`)' "${OUT}/prompt.txt"
ok "total cap: the notice names the first keys past the cap" \
  grep -qxF 'Not looked up (cap reached): '"$(jq -rn '[range(20) | "`c\(.)`"] | join(", ")')"'; check them in the raw values.yaml.' "${OUT}/prompt.txt"

# 15. A block that stands for many entries or list items: a chart default never covers them all.
run entries 1.14.0 1.15.0 demo-v1.14.0 demo-v1.15.0 "${WORK}/canned-bad.md"
ok "entries: summary has both now requires lines" bash -c 'grep -qF "\`services.<any>\` now requires: \`port\`" "$1" && grep -qF "\`hosts[]\` now requires: \`host\`" "$1"' _ "${OUT}/prompt.txt"
ok "entries: a default under one entry is a default for one entry only" \
  grep -qF 'path `services.api.port`: chart default for one entry only; does not cover entries or list items the release values set' "${OUT}/prompt.txt"
ok "entries: a chart list item is a default for one item only" \
  grep -qF 'path `hosts[].host`: chart default for one entry only; does not cover entries or list items the release values set' "${OUT}/prompt.txt"
ok "entries: no hit is called a set" lacks 'sets `' "${OUT}/prompt.txt"
ok "prompt rule: every entry or list item the release sets must carry the key" \
  grep -qF 'every entry or list item they set must carry the key' "${OUT}/prompt.txt"
ok "values.yaml without a final newline: counted by lines, so truncated" \
  grep -qE '^VALUES\.YAML AT v1\.15\.0 \(first 400 of 401 lines, TRUNCATED, sent because a key became required\):$' "${OUT}/prompt.txt"
ok "values.yaml without a final newline: not called a complete file" lacks 'complete file' "${OUT}/prompt.txt"

exit "${fail}"
