#!/usr/bin/env bash
# shellcheck disable=SC2016 # fixtures are Helm template text and must stay unexpanded
# Runs the "Process all components" and "Build PR body" steps of helm-update-chart.yml as
# written against fixture charts whose ConfigMap is not at templates/<values_key>/:
#  - a root templates/configmap.yaml with the "# Extra Env Vars" marker gets the new line above
#    the marker, with the values reference in the form the key allows (index form for a
#    hyphenated key);
#  - a root ConfigMap that renders <key>.configmap through a range gets no template line at
#    all: the name goes into the values.schema.json allowlist, because a line would render the
#    key twice as soon as an operator sets it;
#  - templates/<values_key>/ keeps its path, and its schema allowlist gets the new key unless
#    the template also ranges over the ConfigMap;
# and everything else is refused with a reason. Also covers the helpers on their own. With
# helm on PATH the fixtures are rendered before and after. Requires bash, jq and mikefarah/yq v4.
set -euo pipefail

WORKFLOW="${WORKFLOW:-$(cd -- "$(dirname -- "$0")/../.." && pwd)/.github/workflows/helm-update-chart.yml}"
PROCESS=$(yq '.jobs.update-chart.steps[] | select(.name == "Process all components") | .run' "${WORKFLOW}")
BODY=$(yq '.jobs.update-chart.steps[] | select(.name == "Build PR body") | .run' "${WORKFLOW}")
[[ -n ${PROCESS} && ${PROCESS} != null ]] || { echo "not ok - Process all components step not found" >&2; exit 1; }
[[ -n ${BODY} && ${BODY} != null ]] || { echo "not ok - Build PR body step not found" >&2; exit 1; }

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT
PROCESS="${PROCESS//\/tmp\/components.json/${WORK}/components.json}"
BODY="${BODY//\/tmp\/components.json/${WORK}/components.json}"
BODY="${BODY//\/tmp\/pr_body.md/${WORK}/pr_body.md}"
printf '%s\n' "${PROCESS}" > "${WORK}/process.sh"
printf '%s\n' "${BODY}" > "${WORK}/body.sh"

fail=0
pass() { echo "ok - $1"; }
flunk() { echo "not ok - $1"; fail=1; }
# check <description> <command...>: ok when the command succeeds.
check() { local d="$1"; shift; if "$@"; then pass "$d"; else flunk "$d"; fi; }
# expect <description> <want> <got>
expect() { if [[ $2 == "$3" ]]; then pass "$1"; else flunk "$1 (want ${2}, got ${3})"; fi; }

output() { grep -E "^$1=" "${WORK}/github_output" | tail -n1 | cut -d= -f2-; }

# run_steps <chart> <components json>; sets RC and OUT. Runs the way Actions runs a bash step.
run_steps() {
  printf '%s\n' "$2" > "${WORK}/components.json"
  : > "${WORK}/github_output"
  rm -f "${WORK}/pr_body.md"
  set +e
  OUT=$(CHART="$1" CHARTS_PATH="${WORK}/charts" IS_LEGACY=false UPDATE_APP_VERSION=true \
    GITHUB_OUTPUT="${WORK}/github_output" bash -e "${WORK}/process.sh" 2>&1)
  RC=$?
  if [[ ${RC} -eq 0 ]]; then
    OUT+=$(CHART="$1" BASE_BRANCH=main IS_LEGACY=false SOURCE_BRANCH=main VERSION_LINE="" CHART_TAG="" \
      HAS_NEW_ENV_VARS="$(output has_new_env_vars)" \
      HAS_SKIPPED_ENV_VARS="$(output has_skipped_env_vars)" \
      SKIPPED_COUNT="$(output skipped_env_vars_count)" \
      UPDATED_COMPONENTS="$(output updated_components)" \
      GITHUB_OUTPUT="${WORK}/github_output" bash -e "${WORK}/body.sh" 2>&1)
    RC=$?
  fi
  set -e
}

env_keys() { jq -r --arg n "$1" '.[] | select(.name == $n) | .env_vars | keys | join(",")' "${WORK}/components.json"; }
skipped() { jq -cS --arg n "$1" '.[] | select(.name == $n) | .skipped_env_vars' "${WORK}/components.json"; }
passthrough() { jq -r --arg n "$1" '.[] | select(.name == $n) | .passthrough_env_vars | join(",")' "${WORK}/components.json"; }
pr_body() { cat "${WORK}/pr_body.md" 2>/dev/null || true; }

# ---------------------------------------------------------------------------------------------
# Helpers, cut out of the workflow as written (each ends at a "}" indented ten spaces).
# ---------------------------------------------------------------------------------------------
extract_fn() {
  local fn
  fn=$(awk -v n="$1" '$0 ~ "^ {10}" n "\\(\\) \\{" {f=1} f{print} f&&/^ {10}\}/{exit}' "${WORKFLOW}")
  [[ -n ${fn} ]] || { echo "not ok - $1 not found in the workflow" >&2; exit 1; }
  printf '%s\n' "${fn}"
}
for fn in strip_comments join_actions values_ref re_escape is_credential_like configmap_scan configmap_ranges_values \
  configmap_passthrough key_excluded_by_guard schema_state schema_allow root_reads_component marker_in_block marker_document; do
  eval "$(extract_fn "${fn}")"
done

# 1. values_ref
expect "values_ref flowker" ".Values.flowker" "$(values_ref flowker)"
expect "values_ref system-facts" '(index .Values "system-facts")' "$(values_ref system-facts)"
expect "values_ref a.b" ".Values.a.b" "$(values_ref a.b)"
if values_ref a.b-c > /dev/null; then flunk "values_ref a.b-c is refused"; else pass "values_ref a.b-c is refused"; fi
if values_ref 'a b' > /dev/null; then flunk "values_ref with a space is refused"; else pass "values_ref with a space is refused"; fi

# 2. is_credential_like mirrors the lint's isTemplateSecretKey
for k in FOO_PASS FOO_ACCESS_KEY_ID FOO_API_KEY DB_PASSWORD CLIENT_SECRET SERVICE_TOKEN MY_COOKIE; do
  check "${k} is credential-like" is_credential_like "${k}"
done
for k in TRUSTED_PROXIES REFRESH_TOKEN_LIFETIME AUTH_CACHE_TTL COMPASS_URL SECRET_NAME EXISTING_SECRET LOG_LEVEL; do
  if is_credential_like "${k}"; then flunk "${k} is not credential-like"; else pass "${k} is not credential-like"; fi
done

# 3. configmap_scan / passthrough / ranges on small templates
scan_dir="${WORK}/scan"
mkdir -p "${scan_dir}"
# shellcheck disable=SC2016 # Helm template text, written verbatim
{
  printf '%s\n' \
    '{{- $cm := .Values.hub.configmap | default dict -}}' \
    'data:' \
    '  {{- range $key, $value := $cm }}' \
    '  {{- if and (not (hasKey $enumerated $key)) (not (hasPrefix "MULTI_TENANT_" $key)) (not (hasSuffix "_INTERNAL" $key)) }}' \
    '  {{ $key }}: {{ $value | quote }}' \
    '  {{- end }}' \
    '  {{- end }}' > "${scan_dir}/hatch.yaml"
  printf '%s\n' \
    'data:' \
    '  {{- range $k, $v := (index .Values "system-facts").configmap }}' \
    '  {{ $k }}: {{ $v | quote }}' \
    '  {{- end }}' > "${scan_dir}/index.yaml"
  printf '%s\n' \
    'data:' \
    '  {{- range $k, $v := .Values.hub.configmap }}' \
    '  {{- if regexMatch "^X_" $k }}' \
    '  {{ $k }}: {{ $v | quote }}' \
    '  {{- end }}' \
    '  {{- end }}' > "${scan_dir}/regex.yaml"
  printf '%s\n' \
    '{{- $cm := dict -}}' \
    '{{- range $k, $v := (.Values.hub.configmap | default dict) -}}' \
    '{{- $_ := set $cm $k $v -}}' \
    '{{- end -}}' \
    'data:' \
    '  {{- range $key := list "A" "B" }}' \
    '  {{ $key }}: {{ index $cm $key | quote }}' \
    '  {{- end }}' > "${scan_dir}/copy.yaml"
  printf '%s\n' \
    'data:' \
    '  A: {{ .Values.hub.configmap.A | quote }}' \
    '  {{- range $k, $v := .Values.hub.extraEnvVars }}' \
    '  {{ $k }}: {{ $v | quote }}' \
    '  {{- end }}' \
    '  {{- /* range $k, $v := .Values.hub.configmap */}}' > "${scan_dir}/other.yaml"
  printf '%s\n' \
    '{{- $component := index .Values "bc-correios" -}}' \
    '{{- $extra := $component.configmap -}}' \
    'data:' \
    '  {{- range $k, $v := $extra }}' \
    '  {{ $k }}: {{ $v | quote }}' \
    '  {{- end }}' > "${scan_dir}/bound.yaml"
  printf '%s\n' \
    '{{- with $.Values.hub }}' \
    'data:' \
    '  {{- toYaml .configmap | nindent 2 }}' \
    '{{- end }}' > "${scan_dir}/root-with.yaml"
  printf '%s\n' \
    'data:' \
    '  {{- range $k, $v := (index $.Values "hub").configmap }}' \
    '  {{ $k }}: {{ $v | quote }}' \
    '  {{- end }}' > "${scan_dir}/root-index.yaml"
  printf '%s\n' \
    '{{- $c := .Values.hub -}}' \
    '{{- with $c }}' \
    'data:' \
    '  {{- range $k, $v := .configmap }}' \
    '  {{ $k }}: {{ $v | quote }}' \
    '  {{- end }}' \
    '{{- end }}' > "${scan_dir}/var-with.yaml"
}
guards=$(configmap_passthrough "${scan_dir}/hatch.yaml" hub || true)
expect "hatch is a passthrough" "prefix:MULTI_TENANT_"$'\n'"suffix:_INTERNAL" "$(sort <<< "${guards}" | sed '/^$/d')"
check "hatch also counts as ranging" configmap_ranges_values "${scan_dir}/hatch.yaml" hub
check "index form range is a passthrough" configmap_passthrough "${scan_dir}/index.yaml" system-facts
if configmap_passthrough "${scan_dir}/index.yaml" hub > /dev/null; then flunk "index.yaml does not range over hub"; else pass "index.yaml does not range over hub"; fi
if configmap_passthrough "${scan_dir}/regex.yaml" hub > /dev/null; then flunk "a regex body is not a passthrough"; else pass "a regex body is not a passthrough"; fi
check "a regex range still counts as ranging" configmap_ranges_values "${scan_dir}/regex.yaml" hub
if configmap_passthrough "${scan_dir}/copy.yaml" hub > /dev/null; then flunk "a copy loop is not a passthrough"; else pass "a copy loop is not a passthrough"; fi
check "a copy loop counts as ranging" configmap_ranges_values "${scan_dir}/copy.yaml" hub
if configmap_ranges_values "${scan_dir}/other.yaml" hub; then flunk "ranging over extraEnvVars or a comment is not ranging over configmap"; else pass "ranging over extraEnvVars or a comment is not ranging over configmap"; fi
check "a range over a variable bound to the component's configmap is found" configmap_passthrough "${scan_dir}/bound.yaml" bc-correios
check "a with on \$.Values.<key> and toYaml .configmap counts as ranging" configmap_ranges_values "${scan_dir}/root-with.yaml" hub
check "a range over (index \$.Values \"<key>\").configmap counts as ranging" configmap_ranges_values "${scan_dir}/root-index.yaml" hub
check "a with on a variable bound to the component and a range over .configmap counts as ranging" configmap_ranges_values "${scan_dir}/var-with.yaml" hub

# 4. schema_state / schema_allow
SCHEMA_FILE="${WORK}/schema.json"
write_schema() { # <values key> <propertyNames json>
  jq -n --arg vk "$1" --argjson property_names "$2" \
    '{"$schema": "http://json-schema.org/draft-07/schema#", type: "object", properties: {($vk): {type: "object", properties: {image: {type: "object"}, configmap: {type: "object", description: "env", propertyNames: $property_names, additionalProperties: {type: "string"}}}}, global: {type: "object"}}}' \
    | jq --indent 2 . > "${SCHEMA_FILE}"
}
rm -f "${SCHEMA_FILE}"
expect "no schema file is open" open "$(schema_state hub X)"
write_schema hub '{"enum":["ZED","ALPHA"]}'
expect "listed key is allowed" allowed "$(schema_state hub ZED)"
expect "unlisted key with an enum is enum" enum "$(schema_state hub NEW)"
write_schema hub '{"anyOf":[{"enum":["A","B"]},{"pattern":"^X_"}]}'
expect "anyOf: key matching the pattern is allowed" allowed "$(schema_state hub X_ONE)"
expect "anyOf: key in the enum is allowed" allowed "$(schema_state hub A)"
expect "anyOf with one enum branch" anyof-single-enum "$(schema_state hub NEW)"
write_schema hub '{"anyOf":[{"enum":["A"]},{"enum":["B"]}]}'
expect "anyOf with two enum branches is unknown" unknown "$(schema_state hub NEW)"
write_schema hub '{"type":"string"}'
expect "propertyNames without an enum is unknown" unknown "$(schema_state hub NEW)"
write_schema hub '{"enum":["A"]}'
jq -c . "${SCHEMA_FILE}" > "${SCHEMA_FILE}.min" && mv "${SCHEMA_FILE}.min" "${SCHEMA_FILE}"
expect "a minified schema is unknown" unknown "$(schema_state hub NEW)"
expect "a minified schema is read as it is when no write is needed" allowed "$(schema_state hub A)"
jq -n '{type: "object", properties: {hub: {type: "object", properties: {configmap: {type: "object"}}}}}' | jq --indent 2 . > "${SCHEMA_FILE}"
expect "a ConfigMap node without propertyNames is open" open "$(schema_state hub NEW)"
jq -c . "${SCHEMA_FILE}" > "${SCHEMA_FILE}.min" && mv "${SCHEMA_FILE}.min" "${SCHEMA_FILE}"
expect "a minified schema with no allowlist is still open" open "$(schema_state hub NEW)"

write_schema hub '{"enum":["ALPHA","BETA"]}'
cp "${SCHEMA_FILE}" "${WORK}/schema.before"
schema_allow hub GAMMA
expect "a sorted enum stays sorted" '["ALPHA","BETA","GAMMA"]' "$(jq -c '.properties.hub.properties.configmap.propertyNames.enum' "${SCHEMA_FILE}")"
schema_allow hub AAA
expect "a sorted enum takes a key in order" '["AAA","ALPHA","BETA","GAMMA"]' "$(jq -c '.properties.hub.properties.configmap.propertyNames.enum' "${SCHEMA_FILE}")"
schema_allow hub BETA
expect "an existing key is not added twice" '["AAA","ALPHA","BETA","GAMMA"]' "$(jq -c '.properties.hub.properties.configmap.propertyNames.enum' "${SCHEMA_FILE}")"
check "the rest of the schema is byte-identical" cmp -s <(jq -S 'del(.properties.hub.properties.configmap.propertyNames.enum)' "${SCHEMA_FILE}") \
  <(jq -S 'del(.properties.hub.properties.configmap.propertyNames.enum)' "${WORK}/schema.before")
check "the schema stays canonical" bash -c "jq --indent 2 . '${SCHEMA_FILE}' | cmp -s - '${SCHEMA_FILE}'"
write_schema hub '{"enum":["ZED","ALPHA"]}'
schema_allow hub MID
expect "an unsorted enum gets the key last" '["ZED","ALPHA","MID"]' "$(jq -c '.properties.hub.properties.configmap.propertyNames.enum' "${SCHEMA_FILE}")"
write_schema hub '{"anyOf":[{"enum":["A"]},{"pattern":"^X_"}]}'
schema_allow hub B
expect "anyOf: the enum branch gets the key, the pattern stays" '[{"enum":["A","B"]},{"pattern":"^X_"}]' "$(jq -c '.properties.hub.properties.configmap.propertyNames.anyOf' "${SCHEMA_FILE}")"
check "a guard excludes a prefix" key_excluded_by_guard MULTI_TENANT_X "prefix:MULTI_TENANT_"
check "a guard excludes a suffix" key_excluded_by_guard FOO_INTERNAL "suffix:_INTERNAL"
if key_excluded_by_guard FOO "prefix:MULTI_TENANT_"$'\n'"suffix:_INTERNAL"; then flunk "an unrelated key is not excluded"; else pass "an unrelated key is not excluded"; fi

# ---------------------------------------------------------------------------------------------
# Fixture charts
# ---------------------------------------------------------------------------------------------
CHARTS="${WORK}/charts"
new_chart() { # <chart dir name> <chart name>
  rm -rf "${CHARTS}"
  CH="${CHARTS}/$1"
  mkdir -p "${CH}/templates"
  printf '%s\n' 'apiVersion: v2' "name: $2" 'version: 1.0.0' 'appVersion: "1.0.0"' > "${CH}/Chart.yaml"
}
# A schema in canonical form with the configmap enum of <values key>.
schema_for() { # <values key> <enum json>
  SCHEMA_FILE="${CH}/values.schema.json"
  write_schema "$1" "{\"enum\":$2}"
}

# streaming-hub shape: one root ConfigMap, explicit lines, then a range that renders every other key
# shellcheck disable=SC2016 # Helm template text, written verbatim
hub_chart() {
  new_chart streaming-hub streaming-hub-helm
  printf '%s\n' 'streamingHub:' '  image:' '    tag: "1.0.0"' '  configmap: {}' > "${CH}/values.yaml"
  printf '%s\n' \
    '{{- $cm := .Values.streamingHub.configmap | default dict -}}' \
    'apiVersion: v1' \
    'kind: ConfigMap' \
    'metadata:' \
    '  name: streaming-hub' \
    'data:' \
    '  LOG_LEVEL: {{ $cm.LOG_LEVEL | default "info" | quote }}' \
    '  {{- /* Un-enumerated keys: every key above is skipped */ -}}' \
    '  {{- $enumerated := dict "LOG_LEVEL" 1 "LICENSE_KEY" 1 -}}' \
    '  {{- range $key, $value := $cm }}' \
    '  {{- if and (not (hasKey $enumerated $key)) (not (hasPrefix "MULTI_TENANT_" $key)) }}' \
    '  {{ $key }}: {{ $value | quote }}' \
    '  {{- end }}' \
    '  {{- end }}' > "${CH}/templates/configmap.yaml"
  schema_for streamingHub '["LOG_LEVEL","ZED","ALREADY_ALLOWED","MID"]'
}
HUB_CM="${CHARTS}/streaming-hub/templates/configmap.yaml"
HUB_SCHEMA="${CHARTS}/streaming-hub/values.schema.json"
hub_enum() { jq -c '.properties.streamingHub.properties.configmap.propertyNames.enum' "${HUB_SCHEMA}"; }
hub_rest() { jq -S 'del(.properties.streamingHub.properties.configmap.propertyNames.enum)' "${HUB_SCHEMA}"; }

# 5. A: streaming-hub shape
hub_chart
cp "${HUB_CM}" "${WORK}/hub.cm.before"
hub_rest > "${WORK}/hub.rest.before"
HUB_PAYLOAD='[{"name":"streaming-hub","version":"1.1.0","values_key":"streamingHub","env_vars":{
  "TRUSTED_PROXIES":"10.0.0.0/8","AUTH_CACHE_TTL":"5m","ALREADY_ALLOWED":"x","MULTI_TENANT_NEW":"1",
  "FOO_ACCESS_KEY_ID":"","LOG_LEVEL":"debug"}}]'
run_steps streaming-hub "${HUB_PAYLOAD}"
expect "A: payload passes" 0 "${RC}"
check "A: the ConfigMap template is byte-identical" cmp -s "${HUB_CM}" "${WORK}/hub.cm.before"
expect "A: the enum gains exactly the two new keys, last" '["LOG_LEVEL","ZED","ALREADY_ALLOWED","MID","TRUSTED_PROXIES","AUTH_CACHE_TTL"]' "$(hub_enum)"
check "A: the rest of the schema is identical" cmp -s <(hub_rest) "${WORK}/hub.rest.before"
check "A: the schema is still canonical" bash -c "jq --indent 2 . '${HUB_SCHEMA}' | cmp -s - '${HUB_SCHEMA}'"
expect "A: env_vars are the two new keys" "AUTH_CACHE_TTL,TRUSTED_PROXIES" "$(env_keys streaming-hub)"
expect "A: passthrough_env_vars are the two new keys" "TRUSTED_PROXIES,AUTH_CACHE_TTL" "$(passthrough streaming-hub)"
expect "A: the rest is not wired" '{"FOO_ACCESS_KEY_ID":"secret","MULTI_TENANT_NEW":"configmap"}' "$(skipped streaming-hub)"
expect "A: feat title" "feat(streaming-hub): update streaming-hub@1.1.0" "$(output pr_title)"
body=$(pr_body)
# shellcheck disable=SC2016 # the backticks are literal Markdown
check "A: the body says the keys are settable through the allowlist" grep -qF 'Settable through `streamingHub.configmap` (added to the values.schema.json allowlist; no chart default, rendered only when set): TRUSTED_PROXIES, AUTH_CACHE_TTL' <<< "${body}"
check "A: the body lists the two refused vars" grep -qF "## ⚠️ Env Vars Not Wired (2)" <<< "${body}"
if grep -qF "ALREADY_ALLOWED" <<< "${body}"; then flunk "A: an already-settable key is not reported"; else pass "A: an already-settable key is not reported"; fi
cp "${HUB_SCHEMA}" "${WORK}/hub.schema.after1"
run_steps streaming-hub "${HUB_PAYLOAD}"
expect "A: a second run passes" 0 "${RC}"
check "A: a second run leaves the schema alone" cmp -s "${HUB_SCHEMA}" "${WORK}/hub.schema.after1"
check "A: a second run leaves the ConfigMap alone" cmp -s "${HUB_CM}" "${WORK}/hub.cm.before"
expect "A: a second run adds nothing" "" "$(env_keys streaming-hub)"

# 6. B: only a key the schema already accepts
hub_chart
cp "${HUB_SCHEMA}" "${WORK}/hub.schema.before"
run_steps streaming-hub '[{"name":"streaming-hub","version":"1.1.0","values_key":"streamingHub","env_vars":{"ALREADY_ALLOWED":"x"}}]'
expect "B: payload passes" 0 "${RC}"
check "B: schema untouched" cmp -s "${HUB_SCHEMA}" "${WORK}/hub.schema.before"
expect "B: fix title" "fix(streaming-hub): update streaming-hub@1.1.0" "$(output pr_title)"
if grep -qF "Attention" <<< "$(pr_body)"; then flunk "B: no Attention note"; else pass "B: no Attention note"; fi
check "B: the run says the key is already settable" grep -qF "Skipping ALREADY_ALLOWED: already settable through streamingHub.configmap" <<< "${OUT}"

# 7. C: a minified schema is never rewritten
hub_chart
jq -c . "${HUB_SCHEMA}" > "${WORK}/min.json" && mv "${WORK}/min.json" "${HUB_SCHEMA}"
cp "${HUB_SCHEMA}" "${WORK}/hub.schema.before"
run_steps streaming-hub '[{"name":"streaming-hub","version":"1.1.0","values_key":"streamingHub","env_vars":{"TRUSTED_PROXIES":"x"}}]'
expect "C: payload passes" 0 "${RC}"
check "C: minified schema untouched" cmp -s "${HUB_SCHEMA}" "${WORK}/hub.schema.before"
check "C: ConfigMap untouched" cmp -s "${HUB_CM}" "${WORK}/hub.cm.before"
expect "C: reported as not wired" '{"TRUSTED_PROXIES":"configmap"}' "$(skipped streaming-hub)"

# 8. M: a range with no allowlist to extend is never silent
hub_chart
rm -f "${HUB_SCHEMA}"
run_steps streaming-hub '[{"name":"streaming-hub","version":"1.1.0","values_key":"streamingHub","env_vars":{"TRUSTED_PROXIES":"x"}}]'
expect "M: payload passes" 0 "${RC}"
check "M: ConfigMap untouched" cmp -s "${HUB_CM}" "${WORK}/hub.cm.before"
expect "M: reported as not wired" '{"TRUSTED_PROXIES":"configmap"}' "$(skipped streaming-hub)"
check "M: the log gives the reason" grep -qF "has no allowlist this run can extend" <<< "${OUT}"

# 9. K: a copy loop is not a passthrough, whatever the schema says
new_chart plugin-x plugin-x-helm
printf '%s\n' 'app:' '  image:' '    tag: "1.0.0"' '  configmap: {}' > "${CH}/values.yaml"
# shellcheck disable=SC2016 # Helm template text, written verbatim
printf '%s\n' \
  '{{- $cm := dict -}}' \
  '{{- range $k, $v := (.Values.app.configmap | default dict) -}}' \
  '{{- $_ := set $cm $k $v -}}' \
  '{{- end -}}' \
  'data:' \
  '  LOG_LEVEL: {{ index $cm "LOG_LEVEL" | quote }}' > "${CH}/templates/configmap.yaml"
schema_for app '["LOG_LEVEL"]'
cp "${CH}/templates/configmap.yaml" "${WORK}/k.cm.before"
cp "${CH}/values.schema.json" "${WORK}/k.schema.before"
run_steps plugin-x '[{"name":"plugin-x","version":"1.1.0","values_key":"app","env_vars":{"NEW_FLAG":"on"}}]'
expect "K: payload passes" 0 "${RC}"
check "K: ConfigMap untouched" cmp -s "${CH}/templates/configmap.yaml" "${WORK}/k.cm.before"
check "K: schema untouched" cmp -s "${CH}/values.schema.json" "${WORK}/k.schema.before"
expect "K: reported as not wired" '{"NEW_FLAG":"configmap"}' "$(skipped plugin-x)"

# ConfigMap in the shape of flowker (dotted reference) and system-facts / bc-correios (index form)
# shellcheck disable=SC2016 # Helm template text, written verbatim
root_chart() { # <values key> <opening line> <reference> <marker line> [extra line above the marker]
  new_chart "$1" "$1-helm"
  printf '%s\n' "$1:" '  enabled: true' '  image:' '    tag: "1.0.0"' '  configmap:' '    LOG_LEVEL: info' > "${CH}/values.yaml"
  printf '%s\n' \
    "$2" \
    'apiVersion: v1' \
    'kind: ConfigMap' \
    'metadata:' \
    "  name: $1" \
    'data:' \
    "  LOG_LEVEL: {{ $3.configmap.LOG_LEVEL | default \"info\" | quote }}" \
    "${@:5}" \
    "$4" \
    '  {{- with '"$3"'.extraEnvVars }}' \
    '  {{- toYaml . | nindent 2 }}' \
    '  {{- end }}' \
    '{{- end }}' > "${CH}/templates/configmap.yaml"
}
flowker_chart() { root_chart flowker '{{- if .Values.flowker.enabled }}' '.Values.flowker' '  # Extra Env Vars' "$@"; }
sysfacts_chart() {
  root_chart system-facts '{{- if (index .Values "system-facts").enabled }}' '(index .Values "system-facts")' \
    '  # Extra Env Vars (IDP_DECLARATION_ENABLED / IDP_HOST here already fed lerian-common.idp.env)' "$@"
}
FLOWKER_CM="${CHARTS}/flowker/templates/configmap.yaml"

# 10. D: flowker shape
flowker_chart
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on","LOG_LEVEL":"debug"}}]'
expect "D: payload passes" 0 "${RC}"
cp "${FLOWKER_CM}" "${WORK}/d.cm.after"
flowker_chart '  NEW_FLAG: {{ .Values.flowker.configmap.NEW_FLAG | default "on" | quote }}'
check "D: exactly one line above the marker" cmp -s "${FLOWKER_CM}" "${WORK}/d.cm.after"
check "D: no templates/flowker dir" test ! -e "${CHARTS}/flowker/templates/flowker"
expect "D: env_vars" "NEW_FLAG" "$(env_keys flowker)"
expect "D: nothing allowlisted" "" "$(passthrough flowker)"
expect "D: feat title" "feat(flowker): update flowker@1.1.0" "$(output pr_title)"

# D2: a hand-formatted schema that lists no ConfigMap keys needs no write, so the line still goes in
flowker_chart
jq -n '{type: "object", properties: {flowker: {type: "object", properties: {configmap: {type: "object", properties: {IDP_HOST: {type: "string"}}}}}}}' | jq -c . > "${CH}/values.schema.json"
cp "${CH}/values.schema.json" "${WORK}/d2.schema.before"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
check "D2: the line is inserted" grep -qxF '  NEW_FLAG: {{ .Values.flowker.configmap.NEW_FLAG | default "on" | quote }}' "${FLOWKER_CM}"
check "D2: the schema is untouched" cmp -s "${CH}/values.schema.json" "${WORK}/d2.schema.before"

# 11. E: system-facts shape, hyphenated key, marker with a suffix
sysfacts_chart
run_steps system-facts '[{"name":"system-facts","version":"1.1.0","values_key":"system-facts","env_vars":{"NEW_FLAG":"on"}}]'
expect "E: payload passes" 0 "${RC}"
cp "${CHARTS}/system-facts/templates/configmap.yaml" "${WORK}/e.cm.after"
sysfacts_chart '  NEW_FLAG: {{ (index .Values "system-facts").configmap.NEW_FLAG | default "on" | quote }}'
check "E: index form line, marker suffix kept" cmp -s "${CHARTS}/system-facts/templates/configmap.yaml" "${WORK}/e.cm.after"
expect "E: env_vars" "NEW_FLAG" "$(env_keys system-facts)"

# bc-correios shape: the component is bound to a variable, the file reads it through index
new_chart plugin-bc-correios plugin-bc-correios-helm
printf '%s\n' 'bc-correios:' '  enabled: true' '  image:' '    tag: "1.0.0"' '  configmap: {}' > "${CH}/values.yaml"
# shellcheck disable=SC2016 # Helm template text, written verbatim
printf '%s\n' \
  '{{- $component := index .Values "bc-correios" -}}' \
  '{{- if $component.enabled }}' \
  'data:' \
  '  LOG_LEVEL: {{ $component.configmap.LOG_LEVEL | default "info" | quote }}' \
  '  # Extra Env Vars (must be a map of key: value pairs)' \
  '  {{- with $component.extraEnvVars }}{{- toYaml . | nindent 2 }}{{- end }}' \
  '{{- end }}' > "${CH}/templates/configmap.yaml"
run_steps plugin-bc-correios '[{"name":"plugin-bc-correios","version":"1.1.0","values_key":"bc-correios","env_vars":{"NEW_FLAG":"on"}}]'
expect "bc-correios: payload passes" 0 "${RC}"
check "bc-correios: index form line above the suffixed marker" \
  grep -qxF '  NEW_FLAG: {{ (index .Values "bc-correios").configmap.NEW_FLAG | default "on" | quote }}' "${CH}/templates/configmap.yaml"
expect "bc-correios: env_vars" "NEW_FLAG" "$(env_keys plugin-bc-correios)"

# 12. F: a root file that does not read the dispatched component
flowker_chart
printf '%s\n' 'other:' '  image:' '    tag: "1.0.0"' '  configmap: {}' >> "${CH}/values.yaml"
sed -i 's/\.Values\.flowker/.Values.other/g' "${FLOWKER_CM}"
cp "${FLOWKER_CM}" "${WORK}/f.cm.before"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
expect "F: payload passes" 0 "${RC}"
check "F: file untouched" cmp -s "${FLOWKER_CM}" "${WORK}/f.cm.before"
expect "F: reported as not wired" '{"NEW_FLAG":"configmap"}' "$(skipped flowker)"

# 13. G: no <values key>.configmap map
flowker_chart
yq -i 'del(.flowker.configmap)' "${CH}/values.yaml"
cp "${FLOWKER_CM}" "${WORK}/g.cm.before"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
check "G: file untouched" cmp -s "${FLOWKER_CM}" "${WORK}/g.cm.before"
expect "G: reported as not wired" '{"NEW_FLAG":"configmap"}' "$(skipped flowker)"
check "G: the log gives the reason" grep -qF "values.yaml has no flowker.configmap map" <<< "${OUT}"

# 14. H: two markers, or a marker at four spaces
flowker_chart '  # Extra Env Vars'
cp "${FLOWKER_CM}" "${WORK}/h.cm.before"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
check "H: two markers: file untouched" cmp -s "${FLOWKER_CM}" "${WORK}/h.cm.before"
expect "H: two markers: reported as not wired" '{"NEW_FLAG":"configmap"}' "$(skipped flowker)"
flowker_chart
sed -i 's/^  # Extra Env Vars/    # Extra Env Vars/' "${FLOWKER_CM}"
cp "${FLOWKER_CM}" "${WORK}/h.cm.before"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
check "H: four-space marker: file untouched" cmp -s "${FLOWKER_CM}" "${WORK}/h.cm.before"
expect "H: four-space marker: reported as not wired" '{"NEW_FLAG":"configmap"}' "$(skipped flowker)"

# 15. L: a credential-like name is not written into a plain ConfigMap; a value round-trips
flowker_chart
cp "${FLOWKER_CM}" "${WORK}/l.cm.before"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"FOO_ACCESS_KEY_ID":"","FOO_PASS":"x"}}]'
check "L: file untouched" cmp -s "${FLOWKER_CM}" "${WORK}/l.cm.before"
expect "L: reported as not wired, labelled secret" '{"FOO_ACCESS_KEY_ID":"secret","FOO_PASS":"secret"}' "$(skipped flowker)"
flowker_chart
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"QUOTED":"a\"b\\c"}}]'
expect "L: quoted value: payload passes" 0 "${RC}"
check "L: the value is escaped for the Go string literal" \
  grep -qxF '  QUOTED: {{ .Values.flowker.configmap.QUOTED | default "a\"b\\c" | quote }}' "${FLOWKER_CM}"

# 16. Secret guard: a secret var never makes templates/<key>/ appear next to a root layout
flowker_chart
printf '%s\n' '{{- define "flowker.fullname" -}}flowker{{- end }}' '{{- define "flowker.labels" -}}{{- end }}' > "${CH}/templates/_helpers.tpl"
sed -i 's/^name: flowker-helm/name: flowker/' "${CH}/Chart.yaml"
cp "${FLOWKER_CM}" "${WORK}/s.cm.before"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"API_TOKEN":""}}]'
expect "secret guard: payload passes" 0 "${RC}"
check "secret guard: no templates/flowker dir" test ! -e "${CH}/templates/flowker"
check "secret guard: ConfigMap untouched" cmp -s "${FLOWKER_CM}" "${WORK}/s.cm.before"
expect "secret guard: reported as not wired" '{"API_TOKEN":"secret"}' "$(skipped flowker)"
check "secret guard: the log says why" grep -qF "holds this chart's manifests at the templates root" <<< "${OUT}"

# 17. Precedence: templates/<key>/ exists but has no ConfigMap; the root file is not touched
flowker_chart
mkdir -p "${CH}/templates/flowker"
printf '%s\n' 'kind: Deployment' > "${CH}/templates/flowker/deployment.yaml"
cp "${FLOWKER_CM}" "${WORK}/p.cm.before"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
check "precedence: root file untouched" cmp -s "${FLOWKER_CM}" "${WORK}/p.cm.before"
expect "precedence: reported as not wired, as before" '{"NEW_FLAG":"configmap"}' "$(skipped flowker)"
check "precedence: the log names the directory path" grep -qF "templates/flowker/configmap.yaml" <<< "${OUT}"

# midaz / reporter shapes: templates/<key>/configmap.yaml
# shellcheck disable=SC2016 # Helm template text, written verbatim
dir_chart() { # <values key> <range: yes|no> <enum or anyOf propertyNames json>
  new_chart midaz midaz-helm
  mkdir -p "${CH}/templates/$1"
  printf '%s\n' "$1:" '  image:' '    tag: "1.0.0"' '  configmap: {}' > "${CH}/values.yaml"
  {
    printf '%s\n' 'data:' "  LOG_LEVEL: {{ .Values.$1.configmap.LOG_LEVEL | default \"info\" | quote }}"
    if [[ $2 == yes ]]; then
      printf '%s\n' "  {{- range \$key, \$value := .Values.$1.configmap }}" '  {{ $key }}: {{ $value | quote }}' '  {{- end }}'
    fi
    printf '%s\n' '  # Extra Env Vars'
  } > "${CH}/templates/$1/configmap.yaml"
  SCHEMA_FILE="${CH}/values.schema.json"
  write_schema "$1" "$3"
}

# 18. I: midaz shape
dir_chart ledger no '{"enum":["ZED","LOG_LEVEL"]}'
cp "${SCHEMA_FILE}" "${WORK}/i.schema.before"
run_steps midaz '[{"name":"midaz-ledger","version":"1.1.0","values_key":"ledger","env_vars":{"NEW_FLAG":"on"}}]'
expect "I: payload passes" 0 "${RC}"
check "I: the line is the same as before" grep -qxF '  NEW_FLAG: {{ .Values.ledger.configmap.NEW_FLAG | default "on" | quote }}' "${CH}/templates/ledger/configmap.yaml"
expect "I: the key joins the enum" '["ZED","LOG_LEVEL","NEW_FLAG"]' "$(jq -c '.properties.ledger.properties.configmap.propertyNames.enum' "${SCHEMA_FILE}")"
check "I: the rest of the schema is identical" cmp -s <(jq -S 'del(.properties.ledger.properties.configmap.propertyNames.enum)' "${SCHEMA_FILE}") \
  <(jq -S 'del(.properties.ledger.properties.configmap.propertyNames.enum)' "${WORK}/i.schema.before")
expect "I: nothing is reported as a passthrough" "" "$(passthrough midaz-ledger)"

# 19. J: reporter shape: a range and an anyOf allowlist
dir_chart manager yes '{"anyOf":[{"enum":["LOG_LEVEL"]},{"pattern":"^X_"}]}'
cp "${SCHEMA_FILE}" "${WORK}/j.schema.before"
run_steps midaz '[{"name":"reporter-manager","version":"1.1.0","values_key":"manager","env_vars":{"NEW_FLAG":"on"}}]'
expect "J: payload passes" 0 "${RC}"
check "J: the line is inserted as before" grep -qxF '  NEW_FLAG: {{ .Values.manager.configmap.NEW_FLAG | default "on" | quote }}' "${CH}/templates/manager/configmap.yaml"
check "J: the schema is untouched" cmp -s "${SCHEMA_FILE}" "${WORK}/j.schema.before"
check "J: the run warns that the key cannot be overridden" grep -qF "NEW_FLAG cannot be overridden through manager.configmap" <<< "${OUT}"
expect "J: still counted as added" "NEW_FLAG" "$(env_keys reporter-manager)"

# 20. N: directory path with a schema this run cannot extend: the line stays, with a warning
dir_chart ledger no '{"enum":["LOG_LEVEL"]}'
jq -c . "${SCHEMA_FILE}" > "${WORK}/min.json" && mv "${WORK}/min.json" "${SCHEMA_FILE}"
cp "${SCHEMA_FILE}" "${WORK}/n.schema.before"
run_steps midaz '[{"name":"midaz-ledger","version":"1.1.0","values_key":"ledger","env_vars":{"NEW_FLAG":"on"}}]'
check "N: the line is still inserted" grep -qxF '  NEW_FLAG: {{ .Values.ledger.configmap.NEW_FLAG | default "on" | quote }}' "${CH}/templates/ledger/configmap.yaml"
check "N: the schema is untouched" cmp -s "${SCHEMA_FILE}" "${WORK}/n.schema.before"
check "N: the run warns" grep -qF "has an allowlist this run cannot extend" <<< "${OUT}"

# ---------------------------------------------------------------------------------------------
# Reviewed edge cases
# ---------------------------------------------------------------------------------------------
# 21. Root render scope: a template in a subdirectory counts, another component's directory does not
# shellcheck disable=SC2016 # Helm template text, written verbatim
hub_chart
printf '%s\n' '{{- define "hub.env" -}}' '- name: LICENSE_FILE_PATH' '  value: /x' '{{- end -}}' > "${CH}/templates/_deployment.tpl"
mkdir -p "${CH}/templates/all"
printf '%s\n' 'kind: Deployment' 'env:' '{{ include "hub.env" . | nindent 2 }}' > "${CH}/templates/all/deployment.yaml"
cp "${HUB_CM}" "${WORK}/hub.cm.before"
hub_rest > "${WORK}/hub.rest.before"
run_steps streaming-hub '[{"name":"streaming-hub","version":"1.1.0","values_key":"streamingHub","env_vars":{"LICENSE_FILE_PATH":"/x","TRUSTED_PROXIES":"10.0.0.0/8"}}]'
expect "scope: payload passes" 0 "${RC}"
check "scope: a helper included from templates/all/ counts as rendered" grep -qF "Skipping LICENSE_FILE_PATH: the chart already renders it" <<< "${OUT}"
expect "scope: the enum gains only the key nothing renders" '["LOG_LEVEL","ZED","ALREADY_ALLOWED","MID","TRUSTED_PROXIES"]' "$(hub_enum)"
check "scope: the rest of the schema is identical" cmp -s <(hub_rest) "${WORK}/hub.rest.before"
check "scope: ConfigMap untouched" cmp -s "${HUB_CM}" "${WORK}/hub.cm.before"
expect "scope: only the other key is added" "TRUSTED_PROXIES" "$(env_keys streaming-hub)"

# flowker shape: the worker has its own directory and values key; its env is not the component's
flowker_chart
printf '%s\n' 'worker:' '  image:' '    tag: "1.0.0"' '  configmap: {}' >> "${CH}/values.yaml"
mkdir -p "${CH}/templates/worker" "${CH}/templates/tools"
printf '%s\n' 'kind: Deployment' 'env:' '  - name: ONLY_WORKER' > "${CH}/templates/worker/deployment.yaml"
printf '%s\n' 'kind: Job' 'env:' '  - name: IN_TOOLS' > "${CH}/templates/tools/job.yaml"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"ONLY_WORKER":"1","IN_TOOLS":"1"}}]'
expect "scope: another component's key is wired for this one" "ONLY_WORKER" "$(env_keys flowker)"
check "scope: a directory that is not a component still counts" grep -qF "Skipping IN_TOOLS: the chart already renders it" <<< "${OUT}"
check "scope: the line is in the root ConfigMap" grep -qxF '  ONLY_WORKER: {{ .Values.flowker.configmap.ONLY_WORKER | default "1" | quote }}' "${FLOWKER_CM}"

# 22. A condition on the key variable other than a negated literal prefix / suffix is not a passthrough
# shellcheck disable=SC2016 # Helm template text, written verbatim
hub_guard_chart() { # <replacement for the (not (hasPrefix ...)) condition>
  hub_chart
  local t
  t=$(cat "${HUB_CM}")
  printf '%s\n' "${t//'(not (hasPrefix "MULTI_TENANT_" $key))'/$1}" > "${HUB_CM}"
}
for guard in '(hasPrefix "X_" $key)' '(hasSuffix "_X" $key)' '(has $key (list "A" "B"))' '(eq $key "FOO")' '(ne $key "FOO")' \
  '(contains "X" $key)' '(regexMatch "^X" $key)' '(or (not (hasPrefix "X_" $key)) $value)'; do
  hub_guard_chart "${guard}"
  cp "${HUB_CM}" "${WORK}/g.cm.before"
  cp "${HUB_SCHEMA}" "${WORK}/g.schema.before"
  run_steps streaming-hub '[{"name":"streaming-hub","version":"1.1.0","values_key":"streamingHub","env_vars":{"TRUSTED_PROXIES":"x"}}]'
  expect "guard ${guard}: payload passes" 0 "${RC}"
  check "guard ${guard}: ConfigMap untouched" cmp -s "${HUB_CM}" "${WORK}/g.cm.before"
  check "guard ${guard}: schema untouched" cmp -s "${HUB_SCHEMA}" "${WORK}/g.schema.before"
  expect "guard ${guard}: not wired" '{"TRUSTED_PROXIES":"configmap"}' "$(skipped streaming-hub)"
done
# the negated forms stay passthroughs
hub_guard_chart '(not (hasSuffix "_X" $key))'
expect "a negated hasSuffix is still a passthrough, its suffix recorded" "suffix:_X" "$(configmap_passthrough "${HUB_CM}" streamingHub || echo NOT)"
# shellcheck disable=SC2016 # Helm template text, written verbatim
printf '%s\n' \
  'data:' \
  '  {{- range $key, $value := .Values.hub.configmap }}' \
  '  {{- if not (hasPrefix "A_" $key) }}' \
  '  # nothing' \
  '  {{- else }}' \
  '  {{ $key }}: {{ $value | quote }}' \
  '  {{- end }}' \
  '  {{- end }}' > "${scan_dir}/else.yaml"
if configmap_passthrough "${scan_dir}/else.yaml" hub > /dev/null; then flunk "an else branch inverts the guard: not a passthrough"; else pass "an else branch inverts the guard: not a passthrough"; fi
# shellcheck disable=SC2016 # Helm template text, written verbatim
printf '%s\n' \
  'data:' \
  '  {{- range $key, $value := .Values.hub.configmap }}' \
  '  {{- $isX := hasPrefix "X_" $key }}' \
  '  {{- if $isX }}' \
  '  {{ $key }}: {{ $value | quote }}' \
  '  {{- end }}' \
  '  {{- end }}' > "${scan_dir}/derived.yaml"
if configmap_passthrough "${scan_dir}/derived.yaml" hub > /dev/null; then flunk "a derived variable is not a passthrough"; else pass "a derived variable is not a passthrough"; fi

# 23. What counts as ranging over, or emitting, the whole ConfigMap
# shellcheck disable=SC2016 # Helm template text, written verbatim
scan_case() { # <name> <template lines...>; writes ${scan_dir}/<name>.yaml
  local n="$1"
  shift
  printf '%s\n' "$@" > "${scan_dir}/${n}.yaml"
}
scan_case with_range 'data:' '  {{- with .Values.hub.configmap }}' '  {{- range $k, $v := . }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}' '  {{- end }}'
check "with + range over the dot ranges" configmap_ranges_values "${scan_dir}/with_range.yaml" hub
check "with + range over the dot is a passthrough" configmap_passthrough "${scan_dir}/with_range.yaml" hub
scan_case with_toyaml 'data:' '  {{- with .Values.hub.configmap }}' '  {{- toYaml . | nindent 2 }}' '  {{- end }}'
check "with + toYaml of the dot ranges" configmap_ranges_values "${scan_dir}/with_toyaml.yaml" hub
if configmap_passthrough "${scan_dir}/with_toyaml.yaml" hub > /dev/null; then flunk "toYaml is not a passthrough"; else pass "toYaml is not a passthrough"; fi
scan_case toyaml_arg 'data:' '  {{- toYaml .Values.hub.configmap | nindent 2 }}'
check "toYaml of the map ranges" configmap_ranges_values "${scan_dir}/toyaml_arg.yaml" hub
scan_case toyaml_pipe 'data:' '  {{- .Values.hub.configmap | default dict | toYaml | nindent 2 }}'
check "the map piped to toYaml ranges" configmap_ranges_values "${scan_dir}/toyaml_pipe.yaml" hub
scan_case toyaml_var '{{- $cm := .Values.hub.configmap -}}' 'data:' '  {{- toYaml $cm | nindent 2 }}'
check "toYaml of a variable bound to the map ranges" configmap_ranges_values "${scan_dir}/toyaml_var.yaml" hub
scan_case toyaml_other 'data:' '  {{- toYaml .Values.hub.extraEnvVars | nindent 2 }}'
if configmap_ranges_values "${scan_dir}/toyaml_other.yaml" hub; then flunk "toYaml of another map does not range"; else pass "toYaml of another map does not range"; fi
scan_case paren 'data:' '  {{- range $k, $v := (.Values.hub).configmap }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}'
check "the (.Values.<key>).configmap form is found" configmap_passthrough "${scan_dir}/paren.yaml" hub
scan_case dig 'data:' '  {{- range $k, $v := (dig "hub" "configmap" dict .Values) }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}'
check "a dig of the map is found" configmap_passthrough "${scan_dir}/dig.yaml" hub
scan_case split 'data:' '  {{- range $k, $v :=' '      .Values.hub.configmap }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}'
check "a range clause split over lines is found" configmap_passthrough "${scan_dir}/split.yaml" hub
scan_case lookup '{{- $cm := .Values.hub.configmap -}}' 'data:' '  A: {{ include "lerian-common.get" (dict "cm" .Values.hub.configmap "k" "A") }}' '  B: {{ include "lerian-common.get" (dict "cm" $cm "k" "B") }}'
if configmap_ranges_values "${scan_dir}/lookup.yaml" hub; then flunk "passing the map to include for a lookup is not ranging"; else pass "passing the map to include for a lookup is not ranging"; fi

# the operand must BE the map: a sub-key, or a value derived from the map, is not a passthrough
scan_case sub_with 'data:' '  {{- with .Values.hub.configmap.annotations }}' '  {{- range $k, $v := . }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}' '  {{- end }}'
if configmap_passthrough "${scan_dir}/sub_with.yaml" hub > /dev/null; then flunk "a with over configmap.annotations is not a passthrough"; else pass "a with over configmap.annotations is not a passthrough"; fi
if configmap_ranges_values "${scan_dir}/sub_with.yaml" hub; then flunk "a with over configmap.annotations is not ranging over the map"; else pass "a with over configmap.annotations is not ranging over the map"; fi
scan_case sub_range 'data:' '  {{- range $k, $v := .Values.hub.configmap.annotations }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}'
if configmap_passthrough "${scan_dir}/sub_range.yaml" hub > /dev/null; then flunk "a range over configmap.annotations is not a passthrough"; else pass "a range over configmap.annotations is not a passthrough"; fi
scan_case sub_var '{{- $a := .Values.hub.configmap.annotations -}}' 'data:' '  {{- range $k, $v := $a }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}'
if configmap_passthrough "${scan_dir}/sub_var.yaml" hub > /dev/null; then flunk "a var bound to configmap.annotations is not a passthrough"; else pass "a var bound to configmap.annotations is not a passthrough"; fi
scan_case derived '{{- $cm := .Values.hub.configmap | default dict -}}' '{{- $x := include "h" (dict "configmap" $cm) | fromYaml -}}' 'data:' '  {{- range $k, $v := $x }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}'
if configmap_passthrough "${scan_dir}/derived.yaml" hub > /dev/null; then flunk "a var bound to an include over the map is not a passthrough"; else pass "a var bound to an include over the map is not a passthrough"; fi
check "a var bound to an include over the map still counts as ranging" configmap_ranges_values "${scan_dir}/derived.yaml" hub
scan_case nested '{{- $n := index .Values.hub.configmap "nested" -}}' 'data:' '  {{- range $k, $v := $n }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}'
if configmap_passthrough "${scan_dir}/nested.yaml" hub > /dev/null; then flunk "a var bound to a nested key is not a passthrough"; else pass "a var bound to a nested key is not a passthrough"; fi
scan_case default_paren 'data:' '  {{- range $k, $v := (.Values.hub.configmap | default (dict)) }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}'
check "the map with | default (dict) in parentheses is a passthrough" configmap_passthrough "${scan_dir}/default_paren.yaml" hub
scan_case idx_default 'data:' '  {{- range $k, $v := (index .Values "hub").configmap | default dict }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}'
check "the index form with | default dict is a passthrough" configmap_passthrough "${scan_dir}/idx_default.yaml" hub

# the dot is the component inside a with over it
scan_case dot_range 'data:' '  {{- with .Values.hub }}' '  {{- range $k, $v := .configmap }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}' '  {{- end }}'
check "a range over .configmap inside with <component> is a passthrough" configmap_passthrough "${scan_dir}/dot_range.yaml" hub
scan_case dot_index 'data:' '  {{- with (index .Values "hub") }}' '  {{- range $k, $v := .configmap }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}' '  {{- end }}'
check "the same through with (index .Values <key>)" configmap_passthrough "${scan_dir}/dot_index.yaml" hub
scan_case dot_toyaml 'data:' '  {{- with .Values.hub }}' '  {{- toYaml .configmap | nindent 2 }}' '  {{- end }}'
check "toYaml .configmap inside with <component> ranges" configmap_ranges_values "${scan_dir}/dot_toyaml.yaml" hub
scan_case dot_with 'data:' '  {{- with .Values.hub }}' '  {{- with .configmap }}' '  {{- range $k, $v := . }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}' '  {{- end }}' '  {{- end }}'
check "with .configmap inside with <component> binds the dot to the map" configmap_passthrough "${scan_dir}/dot_with.yaml" hub
scan_case dot_other 'data:' '  {{- with .Values.hub }}' '  {{- range $k, $v := .extraEnvVars }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}' '  {{- end }}'
if configmap_ranges_values "${scan_dir}/dot_other.yaml" hub; then flunk "ranging over .extraEnvVars inside with <component> is not ranging"; else pass "ranging over .extraEnvVars inside with <component> is not ranging"; fi
scan_case dot_outside 'data:' '  {{- with .Values.hub }}' '  {{- end }}' '  {{- range $k, $v := .configmap }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}'
if configmap_ranges_values "${scan_dir}/dot_outside.yaml" hub; then flunk ".configmap after the with ended is not the component's"; else pass ".configmap after the with ended is not the component's"; fi

# directory path: a with + range over the dot is a range, so the schema stays and the run warns
# shellcheck disable=SC2016 # Helm template text, written verbatim
new_chart midaz midaz-helm
mkdir -p "${CH}/templates/ledger"
printf '%s\n' 'ledger:' '  image:' '    tag: "1.0.0"' '  configmap: {}' > "${CH}/values.yaml"
# shellcheck disable=SC2016 # Helm template text, written verbatim
printf '%s\n' \
  'data:' \
  '  LOG_LEVEL: {{ .Values.ledger.configmap.LOG_LEVEL | default "info" | quote }}' \
  '  {{- with .Values.ledger.configmap }}' \
  '  {{- range $k, $v := . }}' \
  '  {{ $k }}: {{ $v | quote }}' \
  '  {{- end }}' \
  '  {{- end }}' \
  '  # Extra Env Vars' > "${CH}/templates/ledger/configmap.yaml"
SCHEMA_FILE="${CH}/values.schema.json"
write_schema ledger '{"enum":["LOG_LEVEL"]}'
cp "${SCHEMA_FILE}" "${WORK}/w.schema.before"
run_steps midaz '[{"name":"midaz-ledger","version":"1.1.0","values_key":"ledger","env_vars":{"NEW_FLAG":"on"}}]'
check "dir with-range: the line is inserted as today" grep -qxF '  NEW_FLAG: {{ .Values.ledger.configmap.NEW_FLAG | default "on" | quote }}' "${CH}/templates/ledger/configmap.yaml"
check "dir with-range: the schema is untouched" cmp -s "${SCHEMA_FILE}" "${WORK}/w.schema.before"
check "dir with-range: the run warns" grep -qF "NEW_FLAG cannot be overridden through ledger.configmap" <<< "${OUT}"

# root marker file that writes the whole map: refused
# shellcheck disable=SC2016 # Helm template text, written verbatim
flowker_chart '  {{- toYaml .Values.flowker.configmap | nindent 2 }}'
cp "${FLOWKER_CM}" "${WORK}/ty.cm.before"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
check "root toYaml: file untouched" cmp -s "${FLOWKER_CM}" "${WORK}/ty.cm.before"
expect "root toYaml: reported as not wired" '{"NEW_FLAG":"configmap"}' "$(skipped flowker)"
check "root toYaml: the log gives the reason" grep -qF "it ranges over flowker.configmap" <<< "${OUT}"

# 24. A marker inside a with / range / define / block is refused; inside an if it is fine
# shellcheck disable=SC2016 # Helm template text, written verbatim
flowker_chart '  {{- with .Values.flowker.extra }}'
cp "${FLOWKER_CM}" "${WORK}/mb.cm.before"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
check "marker in with: file untouched" cmp -s "${FLOWKER_CM}" "${WORK}/mb.cm.before"
expect "marker in with: reported as not wired" '{"NEW_FLAG":"configmap"}' "$(skipped flowker)"
check "marker in with: the log gives the reason" grep -qF "the marker sits inside a with, range, define or block" <<< "${OUT}"
# shellcheck disable=SC2016 # Helm template text, written verbatim
flowker_chart '  {{- with .Values.flowker.extra }}' '  X: 1' '  {{- end }}' '  {{- if .Values.flowker.enabled }}'
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
expect "marker after a closed with, inside an if: wired" "NEW_FLAG" "$(env_keys flowker)"

# 25. The document that holds the marker must read the component
new_chart multi multi-helm
printf '%s\n' 'api:' '  image:' '    tag: "1.0.0"' '  configmap:' '    LOG_LEVEL: info' 'worker:' '  image:' '    tag: "1.0.0"' '  configmap:' '    LOG_LEVEL: info' > "${CH}/values.yaml"
# shellcheck disable=SC2016 # Helm template text, written verbatim
printf '%s\n' \
  'apiVersion: v1' 'kind: ConfigMap' 'metadata:' '  name: api' 'data:' \
  '  LOG_LEVEL: {{ .Values.api.configmap.LOG_LEVEL | default "info" | quote }}' \
  '  # Extra Env Vars' \
  '---' \
  'apiVersion: v1' 'kind: ConfigMap' 'metadata:' '  name: worker' 'data:' \
  '  LOG_LEVEL: {{ .Values.worker.configmap.LOG_LEVEL | default "info" | quote }}' > "${CH}/templates/configmap.yaml"
cp "${CH}/templates/configmap.yaml" "${WORK}/doc.cm.before"
run_steps multi '[{"name":"worker","version":"1.1.0","values_key":"worker","env_vars":{"NEW_FLAG":"on"}}]'
check "two documents: the worker's payload leaves the file untouched" cmp -s "${CH}/templates/configmap.yaml" "${WORK}/doc.cm.before"
expect "two documents: the worker is not wired" '{"NEW_FLAG":"configmap"}' "$(skipped worker)"
check "two documents: the log gives the reason" grep -qF "the YAML document that holds the marker does not read worker" <<< "${OUT}"
run_steps multi '[{"name":"api","version":"1.1.0","values_key":"api","env_vars":{"NEW_FLAG":"on"}}]'
check "two documents: the api's payload is wired" grep -qxF '  NEW_FLAG: {{ .Values.api.configmap.NEW_FLAG | default "on" | quote }}' "${CH}/templates/configmap.yaml"

# 26. A values.schema.json that is not valid JSON is never read as open
hub_chart
printf '%s\n' '{ not json' > "${HUB_SCHEMA}"
cp "${HUB_SCHEMA}" "${WORK}/bad.schema.before"
SCHEMA_FILE="${HUB_SCHEMA}"
expect "an invalid schema is invalid" invalid "$(schema_state streamingHub X)"
run_steps streaming-hub '[{"name":"streaming-hub","version":"1.1.0","values_key":"streamingHub","env_vars":{"TRUSTED_PROXIES":"x"}}]'
expect "invalid schema, passthrough: payload passes" 0 "${RC}"
check "invalid schema, passthrough: file untouched" cmp -s "${HUB_SCHEMA}" "${WORK}/bad.schema.before"
expect "invalid schema, passthrough: not wired" '{"TRUSTED_PROXIES":"configmap"}' "$(skipped streaming-hub)"
check "invalid schema, passthrough: the log says so" grep -qF "is not valid JSON" <<< "${OUT}"
flowker_chart
printf '%s\n' '{ not json' > "${CH}/values.schema.json"
cp "${FLOWKER_CM}" "${WORK}/bad.cm.before"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
check "invalid schema, root marker: file untouched" cmp -s "${FLOWKER_CM}" "${WORK}/bad.cm.before"
expect "invalid schema, root marker: not wired" '{"NEW_FLAG":"configmap"}' "$(skipped flowker)"
dir_chart ledger no '{"enum":["LOG_LEVEL"]}'
printf '%s\n' '{ not json' > "${SCHEMA_FILE}"
cp "${SCHEMA_FILE}" "${WORK}/bad.schema.before"
run_steps midaz '[{"name":"midaz-ledger","version":"1.1.0","values_key":"ledger","env_vars":{"NEW_FLAG":"on"}}]'
check "invalid schema, dir: the line is inserted as before" grep -qxF '  NEW_FLAG: {{ .Values.ledger.configmap.NEW_FLAG | default "on" | quote }}' "${CH}/templates/ledger/configmap.yaml"
check "invalid schema, dir: the schema file is not touched" cmp -s "${SCHEMA_FILE}" "${WORK}/bad.schema.before"
check "invalid schema, dir: the run warns" grep -qF "is not valid JSON" <<< "${OUT}"

# 27. Hyphenated values keys on the directory path use the index form (the .Values.<a-b> line
# this path wrote before does not parse); a key neither form can express gets no secret line
# shellcheck disable=SC2016 # Helm template text, written verbatim
hyphen_dir_chart() {
  new_chart plugin-bc-correios plugin-bc-correios-helm
  mkdir -p "${CH}/templates/bc-correios"
  printf '%s\n' 'bc-correios:' '  image:' '    tag: "1.0.0"' '  configmap: {}' > "${CH}/values.yaml"
  printf '%s\n' 'apiVersion: v1' 'kind: ConfigMap' 'metadata:' '  name: bc' 'data:' '  LOG_LEVEL: x' '  # Extra Env Vars' > "${CH}/templates/bc-correios/configmap.yaml"
}
hyphen_dir_chart
run_steps plugin-bc-correios '[{"name":"plugin-bc-correios","version":"1.1.0","values_key":"bc-correios","env_vars":{"NEW_FLAG":"on"}}]'
check "hyphenated key on the directory path: index form" grep -qxF '  NEW_FLAG: {{ (index .Values "bc-correios").configmap.NEW_FLAG | default "on" | quote }}' "${CH}/templates/bc-correios/configmap.yaml"
new_chart odd odd-helm
printf '%s\n' 'a:' '  b-c:' '    image:' '      tag: "1.0.0"' '    configmap: {}' > "${CH}/values.yaml"
run_steps odd '[{"name":"odd","version":"1.1.0","values_key":"a.b-c","env_vars":{"API_TOKEN":"x"}}]'
expect "unreferenceable key, secret: payload passes" 0 "${RC}"
expect "unreferenceable key, secret: not wired" '{"API_TOKEN":"secret"}' "$(skipped odd)"
check "unreferenceable key, secret: its own warning" grep -qF "a.b-c cannot be referenced from a template, so no Secret line can read a.b-c.secrets.API_TOKEN" <<< "${OUT}"
check "unreferenceable key, secret: no templates dir created" test ! -e "${CH}/templates/a.b-c"

# 28. The PR body, job Summary and Slack card list what was made settable apart from what was added
mkdir -p "${WORK}/bin"
printf '%s\n' '#!/usr/bin/env bash' 'while [ $# -gt 0 ]; do if [ "$1" = --data ]; then printf "%s" "$2" > "${SLACK_OUT}"; fi; shift; done' "echo '{\"ok\":true}'" > "${WORK}/bin/curl"
chmod +x "${WORK}/bin/curl"
SLACK_STEP=$(yq '.jobs.update-chart.steps[] | select(.name == "Send Slack notification") | .run' "${WORKFLOW}")
SUMMARY_STEP=$(yq '.jobs.update-chart.steps[] | select(.name == "Summary") | .run' "${WORKFLOW}")
printf '%s\n' "${SLACK_STEP//\/tmp\/components.json/${WORK}/components.json}" > "${WORK}/slack.sh"
printf '%s\n' "${SUMMARY_STEP//\/tmp\/components.json/${WORK}/components.json}" > "${WORK}/summary.sh"
# run_reports <chart>: after run_steps, runs the Slack and Summary steps; sets CARD and SUMMARY
run_reports() {
  rm -f "${WORK}/slack.json"
  : > "${WORK}/summary.md"
  SLACK_OUT="${WORK}/slack.json" PATH="${WORK}/bin:${PATH}" CHART="$1" CHARTS_PATH="${WORK}/charts" \
    HAS_NEW_ENV_VARS="$(output has_new_env_vars)" HAS_SKIPPED_ENV_VARS="$(output has_skipped_env_vars)" \
    SKIPPED_COUNT="$(output skipped_env_vars_count)" SOURCE_REPO=o/r SOURCE_ACTOR=a SOURCE_SHA=abc SOURCE_REF=main \
    PR_URL=https://example.test/pr/1 WORKFLOW_URL=https://example.test/run WORKFLOW_NUM=1 BASE_BRANCH=main \
    NOTIFICATION_CHANNEL=C1 SLACK_BOT_TOKEN=x IS_LEGACY=false VERSION_LINE="" MENTION_GROUP="" bash -e "${WORK}/slack.sh" > /dev/null 2>&1 || true
  CARD=$(jq -r '[.attachments[0].blocks[] | select(.type == "section") | .text.text? // empty] | join("\n---\n")' "${WORK}/slack.json" 2> /dev/null || true)
  GITHUB_STEP_SUMMARY="${WORK}/summary.md" BASE_BRANCH=main CHART="$1" BRANCH_NAME=b HAS_CHANGES=true IS_LEGACY=false CHART_TAG="" VERSION_LINE="" \
    HAS_SKIPPED_ENV_VARS="$(output has_skipped_env_vars)" bash -e "${WORK}/summary.sh" > /dev/null 2>&1 || true
  SUMMARY=$(cat "${WORK}/summary.md")
}
hub_chart
run_steps streaming-hub '[{"name":"streaming-hub","version":"1.1.0","values_key":"streamingHub","env_vars":{"TRUSTED_PROXIES":"x","AUTH_CACHE_TTL":"5m"}}]'
run_reports streaming-hub
body=$(pr_body)
check "card: the passthrough vars have their own line" grep -qF '*Settable through streamingHub.configmap (no chart default):* TRUSTED_PROXIES, AUTH_CACHE_TTL' <<< "${CARD}"
if grep -qF "Added to the chart" <<< "${CARD}"; then flunk "card: passthrough vars are not listed as added"; else pass "card: passthrough vars are not listed as added"; fi
# shellcheck disable=SC2016 # the backticks are literal Markdown
check "summary: the passthrough vars have their own line" grep -qF 'Settable through `streamingHub.configmap`' <<< "${SUMMARY}"
check "summary: the table does not list them as new env vars" grep -qF '| streaming-hub | 1.1.0 | - |' <<< "${SUMMARY}"
check "body: the table does not list them as new env vars" grep -qF '| streaming-hub | 1.1.0 | - |' <<< "${body}"
if grep -qF 'renders twice' <<< "${body}"; then flunk "body: no extraEnvVars note for passthrough-only vars"; else pass "body: no extraEnvVars note for passthrough-only vars"; fi
flowker_chart
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
run_reports flowker
# shellcheck disable=SC2016 # the backticks are literal Markdown
check "body: the extraEnvVars note for a ConfigMap template line" grep -qF 'renders twice; move it to `<values key>.configmap`' <<< "$(pr_body)"
check "card: a template line is listed as added" grep -qF '*Added to the chart:* NEW_FLAG' <<< "${CARD}"
if grep -qF "Settable through" <<< "${CARD}"; then flunk "card: no passthrough line without passthrough vars"; else pass "card: no passthrough line without passthrough vars"; fi
hyphen_dir_chart
printf '%s\n' 'apiVersion: v1' 'kind: Secret' 'metadata:' '  name: bc' 'data:' '  # Extra Secret Vars' > "${CH}/templates/bc-correios/secret.yaml"
run_steps plugin-bc-correios '[{"name":"plugin-bc-correios","version":"1.1.0","values_key":"bc-correios","env_vars":{"API_TOKEN":"x"}}]'
expect "secret-only: payload passes" 0 "${RC}"
expect "secret-only: written to the Secret template" API_TOKEN "$(env_keys plugin-bc-correios)"
check "secret-only: the PR body lists the var" grep -qF '| plugin-bc-correios | 1.1.0 | API_TOKEN |' <<< "$(pr_body)"
check "secret-only: the Secret line is there" grep -qF 'API_TOKEN: {{ (index .Values "bc-correios").secrets.API_TOKEN' "${CH}/templates/bc-correios/secret.yaml"
if grep -qF 'renders twice' <<< "$(pr_body)"; then flunk "body: no extraEnvVars note for a secret-only run"; else pass "body: no extraEnvVars note for a secret-only run"; fi

# ---------------------------------------------------------------------------------------------
# Renders (helm on PATH): the new key reaches the ConfigMap exactly once.
# ---------------------------------------------------------------------------------------------
render() { # <chart dir> [helm args]; prints the ConfigMap data as "KEY: value" lines
  local dir="$1"
  shift
  helm template t "${dir}" "$@" 2> "${WORK}/helm.err" | yq -r 'select(.kind == "ConfigMap") | .data | to_entries | .[] | .key + ": " + .value'
}
if command -v helm > /dev/null 2>&1; then
  # A
  hub_chart
  cp -r "${CH}" "${WORK}/hub.render.before"
  run_steps streaming-hub '[{"name":"streaming-hub","version":"1.1.0","values_key":"streamingHub","env_vars":{"TRUSTED_PROXIES":"10.0.0.0/8"}}]'
  check "render A: default render is identical" cmp -s <(render "${WORK}/hub.render.before") <(render "${CH}")
  got=$(render "${CH}" --set-string streamingHub.configmap.TRUSTED_PROXIES=probe | grep -c '^TRUSTED_PROXIES: ' || true)
  expect "render A: --set-string emits the key exactly once" 1 "${got}"
  expect "render A: ... with the value set" "TRUSTED_PROXIES: probe" "$(render "${CH}" --set-string streamingHub.configmap.TRUSTED_PROXIES=probe | grep '^TRUSTED_PROXIES: ')"
  # D
  flowker_chart
  run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on","QUOTED":"a\"b\\c"}}]'
  expect "render D: the default is the payload value" "NEW_FLAG: on" "$(render "${CH}" | grep '^NEW_FLAG: ')"
  expect "render D: a quoted default round-trips" 'QUOTED: a"b\c' "$(render "${CH}" | grep '^QUOTED: ')"
  got=$(render "${CH}" --set-string flowker.configmap.NEW_FLAG=probe | grep -c '^NEW_FLAG: ' || true)
  expect "render D: --set-string emits the key exactly once" 1 "${got}"
  # E
  sysfacts_chart
  run_steps system-facts '[{"name":"system-facts","version":"1.1.0","values_key":"system-facts","env_vars":{"NEW_FLAG":"on"}}]'
  got=$(render "${CH}" --set-string system-facts.configmap.NEW_FLAG=probe | grep -c '^NEW_FLAG: ' || true)
  expect "render E: --set-string emits the key exactly once" 1 "${got}"
  # I
  dir_chart ledger no '{"enum":["LOG_LEVEL"]}'
  # shellcheck disable=SC2016 # Helm template text, written verbatim
  printf '%s\n' 'apiVersion: v1' 'kind: ConfigMap' 'metadata:' '  name: ledger' | cat - "${CH}/templates/ledger/configmap.yaml" > "${WORK}/i.cm" && mv "${WORK}/i.cm" "${CH}/templates/ledger/configmap.yaml"
  run_steps midaz '[{"name":"midaz-ledger","version":"1.1.0","values_key":"ledger","env_vars":{"NEW_FLAG":"on"}}]'
  got=$(render "${CH}" --set-string ledger.configmap.NEW_FLAG=probe | grep -c '^NEW_FLAG: ' || true)
  expect "render I: --set-string passes the schema and emits the key exactly once" 1 "${got}"
  # hyphenated values key on the directory path
  hyphen_dir_chart
  run_steps plugin-bc-correios '[{"name":"plugin-bc-correios","version":"1.1.0","values_key":"bc-correios","env_vars":{"NEW_FLAG":"on"}}]'
  got=$(render "${CH}" --set-string bc-correios.configmap.NEW_FLAG=probe | grep -c '^NEW_FLAG: ' || true)
  expect "render hyphen: the index form parses and emits the key exactly once" 1 "${got}"
else
  echo "ok - helm not on PATH, render checks skipped"
fi

# 13. W: a with over a sub-key of the map, written before the marker, is not a passthrough; the
# ConfigMap still gets the line above the marker, and without a marker nothing is written
# shellcheck disable=SC2016 # Helm template text, written verbatim
with_block=('  {{- with .Values.flowker.configmap.annotations }}' '  {{- toYaml . | nindent 2 }}' '  {{- end }}')
flowker_chart "${with_block[@]}"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
expect "W: payload passes" 0 "${RC}"
expect "W: env_vars" "NEW_FLAG" "$(env_keys flowker)"
w_line=$(grep -n -F 'NEW_FLAG' "${FLOWKER_CM}" | head -n1 | cut -d: -f1)
expect "W: the line sits right above the marker" "  # Extra Env Vars" "$(sed -n "$((w_line + 1))p" "${FLOWKER_CM}")"

flowker_chart "${with_block[@]}"
grep -vF '# Extra Env Vars' "${FLOWKER_CM}" > "${WORK}/w2.cm.before"
cp "${WORK}/w2.cm.before" "${FLOWKER_CM}"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}}]'
expect "W2: payload passes" 0 "${RC}"
check "W2: the file is untouched" cmp -s "${FLOWKER_CM}" "${WORK}/w2.cm.before"
expect "W2: reported as not wired" '{"NEW_FLAG":"configmap"}' "$(skipped flowker)"

# 14. Lines written earlier in the run must not make another component look wired. A
# system-facts shaped chart: the root ConfigMap belongs to the hyphenated key, the worker has
# its own root ConfigMap that ranges over worker.configmap through a helper, and neither
# worker nor migrations has a templates/<key>/ dir.
# shellcheck disable=SC2016 # Helm template text, written verbatim
sf_workers_chart() {
  root_chart system-facts '{{- if (index .Values "system-facts").enabled }}' '(index .Values "system-facts")' '  # Extra Env Vars'
  printf '%s\n' \
    'system-facts:' '  enabled: true' '  image:' '    tag: "1.0.0"' '  configmap:' '    LOG_LEVEL: info' \
    'worker:' '  image:' '    tag: "1.0.0"' '  configmap: {}' \
    'migrations:' '  image:' '    tag: "1.0.0"' '  configmap: {}' > "${CH}/values.yaml"
  printf '%s\n' \
    'apiVersion: v1' 'kind: ConfigMap' 'metadata:' '  name: worker' 'data:' \
    '  {{- include "system-facts.worker.configmap" . | nindent 2 }}' \
    '  EXISTING_FLAG: "x"' > "${CH}/templates/worker-configmap.yaml"
  printf '%s\n' \
    '{{- define "system-facts.worker.configmap" -}}' \
    '{{- range $k, $v := .Values.worker.configmap }}' \
    '{{ $k }}: {{ $v | quote }}' \
    '{{- end }}' \
    '{{- end }}' > "${CH}/templates/_worker.tpl"
  printf '%s\n' 'apiVersion: apps/v1' 'kind: Deployment' 'metadata:' '  name: worker' 'spec:' '  envFrom:' '    - configMapRef:' '        name: worker' > "${CH}/templates/worker-deployment.yml"
}
SF_LINE='  NEW_FLAG: {{ (index .Values "system-facts").configmap.NEW_FLAG | default "on" | quote }}'
sf_components() { # <var> <names in payload order: sf worker migrations>
  local var="$1" out="" n
  shift
  for n in "$@"; do
    case "$n" in
      sf) out+='{"name":"system-facts","version":"1.1.0","values_key":"system-facts","env_vars":{"'"$var"'":"on"}},' ;;
      worker) out+='{"name":"system-facts-worker","version":"1.1.0","values_key":"worker","env_vars":{"'"$var"'":"on"}},' ;;
      migrations) out+='{"name":"system-facts-migrations","version":"1.1.0","values_key":"migrations","env_vars":{"'"$var"'":"on"}},' ;;
    esac
  done
  printf '[%s]' "${out%,}"
}
for order in "sf worker migrations" "worker migrations sf"; do
  sf_workers_chart
  # shellcheck disable=SC2086 # the names are separate words
  run_steps system-facts "$(sf_components NEW_FLAG ${order})"
  expect "14 (${order}): payload passes" 0 "${RC}"
  expect "14 (${order}): the line is written once" 1 "$(grep -cF 'NEW_FLAG:' "${CH}/templates/configmap.yaml")"
  check "14 (${order}): ... in the system-facts form" grep -qxF "${SF_LINE}" "${CH}/templates/configmap.yaml"
  expect "14 (${order}): system-facts env_vars" "NEW_FLAG" "$(env_keys system-facts)"
  expect "14 (${order}): worker is not wired" '{"NEW_FLAG":"configmap"}' "$(skipped system-facts-worker)"
  expect "14 (${order}): migrations is not wired" '{"NEW_FLAG":"configmap"}' "$(skipped system-facts-migrations)"
  expect "14 (${order}): worker env_vars" "" "$(env_keys system-facts-worker)"
  expect "14 (${order}): has_skipped_env_vars" true "$(output has_skipped_env_vars)"
  expect "14 (${order}): skipped count" 2 "$(output skipped_env_vars_count)"
  body=$(pr_body)
  check "14 (${order}): the PR body has the Not Wired section" grep -qF "## ⚠️ Env Vars Not Wired (2)" <<< "${body}"
  # Only the Not Wired section counts: the component table names every component anyway
  not_wired=$(awk '/^## .*Env Vars Not Wired/ {f=1; next} /^## / {f=0} f' <<< "${body}")
  check "14 (${order}): ... naming the worker" grep -qF "system-facts-worker" <<< "${not_wired}"
  check "14 (${order}): ... naming migrations" grep -qF "system-facts-migrations" <<< "${not_wired}"
  if grep -qF "Skipping NEW_FLAG: the chart already renders it" <<< "${OUT}" && [[ ${order} == "sf worker migrations" ]]; then
    flunk "14 (${order}): worker and migrations are not credited with the line just written"
  else
    pass "14 (${order}): worker and migrations are not credited with the line just written"
  fi
done

# 14c. A var the original chart already renders is still skipped, in no list
sf_workers_chart
run_steps system-facts "$(sf_components EXISTING_FLAG worker)"
expect "14c: payload passes" 0 "${RC}"
expect "14c: not in env_vars" "" "$(env_keys system-facts-worker)"
expect "14c: not in skipped_env_vars" '{}' "$(skipped system-facts-worker)"
check "14c: logged as already rendered" grep -qF "Skipping EXISTING_FLAG: the chart already renders it" <<< "${OUT}"
expect "14c: has_skipped_env_vars" false "$(output has_skipped_env_vars)"

# 14b. The same key never goes twice into one file: two components on one directory
dir_chart ledger no '{"enum":["LOG_LEVEL"]}'
run_steps midaz '[{"name":"midaz-ledger","version":"1.1.0","values_key":"ledger","env_vars":{"NEW_FLAG":"on"}},{"name":"midaz-ledger-b","version":"1.1.0","values_key":"ledger","env_vars":{"NEW_FLAG":"on"}}]'
expect "14b dir: payload passes" 0 "${RC}"
expect "14b dir: exactly one line in the file" 1 "$(grep -cF 'NEW_FLAG:' "${CH}/templates/ledger/configmap.yaml")"
check "14b dir: the second component logs the new skip" grep -qF "Skipping NEW_FLAG: this run already added it to ${CH}/templates/ledger/configmap.yaml" <<< "${OUT}"
expect "14b dir: first component env_vars" "NEW_FLAG" "$(env_keys midaz-ledger)"
expect "14b dir: second component env_vars" "" "$(env_keys midaz-ledger-b)"
expect "14b dir: second component skipped" '{}' "$(skipped midaz-ledger-b)"
expect "14b dir: the enum lists the key once" '["LOG_LEVEL","NEW_FLAG"]' "$(jq -c '.properties.ledger.properties.configmap.propertyNames.enum' "${SCHEMA_FILE}")"

# 14b. ... and a Secret file
dir_chart ledger no '{"enum":["LOG_LEVEL"]}'
printf '%s\n' '{{- define "midaz.fullname" -}}x{{- end -}}' '{{- define "midaz.labels" -}}a: b{{- end -}}' > "${CH}/templates/_helpers.tpl"
printf '%s\n' 'data:' '  # Extra Secret Vars' > "${CH}/templates/ledger/secret.yaml"
run_steps midaz '[{"name":"midaz-ledger","version":"1.1.0","values_key":"ledger","env_vars":{"DB_PASSWORD":"x"}},{"name":"midaz-ledger-b","version":"1.1.0","values_key":"ledger","env_vars":{"DB_PASSWORD":"x"}}]'
expect "14b secret: payload passes" 0 "${RC}"
expect "14b secret: exactly one line in the Secret" 1 "$(grep -cF 'DB_PASSWORD:' "${CH}/templates/ledger/secret.yaml")"
check "14b secret: the second component logs the new skip" grep -qF "Skipping DB_PASSWORD: this run already added it to ${CH}/templates/ledger/secret.yaml" <<< "${OUT}"
expect "14b secret: second component env_vars" "" "$(env_keys midaz-ledger-b)"

# 14b. ... and one root ConfigMap that two components read
flowker_chart '  OTHER: {{ .Values.other.configmap.OTHER | default "" | quote }}'
printf '%s\n' 'other:' '  image:' '    tag: "1.0.0"' '  configmap: {}' >> "${CH}/values.yaml"
run_steps flowker '[{"name":"flowker","version":"1.1.0","values_key":"flowker","env_vars":{"NEW_FLAG":"on"}},{"name":"other","version":"1.1.0","values_key":"other","env_vars":{"NEW_FLAG":"on"}}]'
expect "14b root: payload passes" 0 "${RC}"
expect "14b root: exactly one line in the file" 1 "$(grep -cF 'NEW_FLAG:' "${CH}/templates/configmap.yaml")"
check "14b root: the second component logs the new skip" grep -qF "Skipping NEW_FLAG: this run already added it to ${CH}/templates/configmap.yaml" <<< "${OUT}"
expect "14b root: second component env_vars" "" "$(env_keys other)"
expect "14b root: second component skipped" '{}' "$(skipped other)"

# 15. A component the chart's file would refuse is reported as not wired whatever the payload
# order: the "already added" skip only applies where a line would really be written.
# 15a. one root configmap.yaml, two ConfigMap documents: app's (marker) and the worker's own
for order in "app worker" "worker app"; do
  new_chart app app-helm
  printf '%s\n' 'app:' '  image:' '    tag: "1.0.0"' '  configmap:' '    LOG_LEVEL: info' \
    'worker:' '  image:' '    tag: "1.0.0"' '  configmap:' '    LOG_LEVEL: info' > "${CH}/values.yaml"
  printf '%s\n' \
    'apiVersion: v1' 'kind: ConfigMap' 'metadata:' '  name: app' 'data:' \
    '  LOG_LEVEL: {{ .Values.app.configmap.LOG_LEVEL | default "info" | quote }}' \
    '  # Extra Env Vars' '---' \
    'apiVersion: v1' 'kind: ConfigMap' 'metadata:' '  name: worker' 'data:' \
    '  LOG_LEVEL: {{ .Values.worker.configmap.LOG_LEVEL | default "info" | quote }}' > "${CH}/templates/configmap.yaml"
  p=""
  for n in ${order}; do p+='{"name":"'"$n"'","version":"1.1.0","values_key":"'"$n"'","env_vars":{"NEW_FLAG":"on"}},'; done
  run_steps app "[${p%,}]"
  expect "15a (${order}): payload passes" 0 "${RC}"
  expect "15a (${order}): the line is written once" 1 "$(grep -cF 'NEW_FLAG:' "${CH}/templates/configmap.yaml")"
  expect "15a (${order}): app env_vars" "NEW_FLAG" "$(env_keys app)"
  expect "15a (${order}): worker is reported as not wired" '{"NEW_FLAG":"configmap"}' "$(skipped worker)"
  expect "15a (${order}): has_skipped_env_vars" true "$(output has_skipped_env_vars)"
  expect "15a (${order}): skipped count" 1 "$(output skipped_env_vars_count)"
done

# 15b. the app's root ConfigMap mentions .Values.worker, which has no configmap map
for order in "app worker" "worker app"; do
  new_chart app app-helm
  printf '%s\n' 'app:' '  image:' '    tag: "1.0.0"' '  configmap:' '    LOG_LEVEL: info' \
    'worker:' '  enabled: true' '  image:' '    tag: "1.0.0"' '  env: {}' > "${CH}/values.yaml"
  printf '%s\n' \
    'apiVersion: v1' 'kind: ConfigMap' 'metadata:' '  name: app' 'data:' \
    '  LOG_LEVEL: {{ .Values.app.configmap.LOG_LEVEL | default "info" | quote }}' \
    '  WORKER_ENABLED: {{ .Values.worker.enabled | quote }}' \
    '  # Extra Env Vars' > "${CH}/templates/configmap.yaml"
  printf '%s\n' \
    'apiVersion: v1' 'kind: ConfigMap' 'metadata:' '  name: worker' 'data:' \
    '  {{- range $k, $v := .Values.worker.env }}' '  {{ $k }}: {{ $v | quote }}' '  {{- end }}' > "${CH}/templates/worker-configmap.yaml"
  p=""
  for n in ${order}; do p+='{"name":"'"$n"'","version":"1.1.0","values_key":"'"$n"'","env_vars":{"NEW_FLAG":"on"}},'; done
  run_steps app "[${p%,}]"
  expect "15b (${order}): payload passes" 0 "${RC}"
  expect "15b (${order}): the line is written once" 1 "$(grep -cF 'NEW_FLAG:' "${CH}/templates/configmap.yaml")"
  expect "15b (${order}): app env_vars" "NEW_FLAG" "$(env_keys app)"
  expect "15b (${order}): worker is reported as not wired" '{"NEW_FLAG":"configmap"}' "$(skipped worker)"
  expect "15b (${order}): skipped count" 1 "$(output skipped_env_vars_count)"
done

# 16. One root ConfigMap: a marker for app and, below it, a range over hub.configmap. A line
# written for app must not be followed by an allowlist entry for hub: setting
# hub.configmap.NEW_FLAG would render the key twice.
s2_chart() {
  new_chart s2 s2-helm
  printf '%s\n' 'app:' '  image:' '    tag: "1.0.0"' '  configmap:' '    LOG_LEVEL: info' 'hub:' '  image:' '    tag: "1.0.0"' '  configmap: {}' > "${CH}/values.yaml"
  printf '%s\n' \
    'apiVersion: v1' 'kind: ConfigMap' 'metadata:' '  name: app' 'data:' \
    '  LOG_LEVEL: {{ .Values.app.configmap.LOG_LEVEL | default "info" | quote }}' \
    '  # Extra Env Vars' \
    '  {{- range $k, $v := .Values.hub.configmap }}' \
    '  {{ $k }}: {{ $v | quote }}' \
    '  {{- end }}' > "${CH}/templates/configmap.yaml"
  jq -n '{type:"object",properties:{app:{type:"object",properties:{configmap:{type:"object",propertyNames:{enum:["LOG_LEVEL"]}}}},hub:{type:"object",properties:{configmap:{type:"object",propertyNames:{enum:["X"]}}}}}}' \
    | jq --indent 2 . > "${CH}/values.schema.json"
  SCHEMA_FILE="${CH}/values.schema.json"
}
C_APP16='{"name":"app","version":"1.1.0","values_key":"app","env_vars":{"NEW_FLAG":"on"}}'
C_HUB16='{"name":"hub","version":"1.1.0","values_key":"hub","env_vars":{"NEW_FLAG":"on"}}'
s2_chart
run_steps s2 "[${C_APP16},${C_HUB16}]"
expect "16: payload passes" 0 "${RC}"
expect "16: one line in the file" 1 "$(grep -cF 'NEW_FLAG:' "${CH}/templates/configmap.yaml")"
expect "16: app env_vars" "NEW_FLAG" "$(env_keys app)"
expect "16: hub env_vars" "" "$(env_keys hub)"
expect "16: hub is not made settable" "" "$(passthrough hub)"
expect "16: hub allowlist untouched" '["X"]' "$(jq -c '.properties.hub.properties.configmap.propertyNames.enum' "${SCHEMA_FILE}")"
check "16: hub logs the skip" grep -qF "Skipping NEW_FLAG: this run already added it to ${CH}/templates/configmap.yaml" <<< "${OUT}"
# hub alone: nothing was written to the file, so the name is allowlisted as ever
s2_chart
run_steps s2 "[${C_HUB16}]"
expect "16b: hub alone is allowlisted" "NEW_FLAG" "$(passthrough hub)"
expect "16b: hub allowlist has the key" '["NEW_FLAG","X"]' "$(jq -c '.properties.hub.properties.configmap.propertyNames.enum' "${SCHEMA_FILE}")"

# 17. A symlinked templates/ is read through the link: a var the chart already renders is not
# written a second time
new_chart midaz midaz-helm
rmdir "${CH}/templates"
mkdir -p "${CH}/tpl/ledger"
ln -s tpl "${CH}/templates"
printf '%s\n' 'ledger:' '  image:' '    tag: "1.0.0"' '  configmap: {}' > "${CH}/values.yaml"
printf '%s\n' 'data:' '  LOG_LEVEL: {{ .Values.ledger.configmap.LOG_LEVEL | default "info" | quote }}' '  # Extra Env Vars' > "${CH}/tpl/ledger/configmap.yaml"
run_steps midaz '[{"name":"ledger","version":"1.1.0","values_key":"ledger","env_vars":{"LOG_LEVEL":"debug"}}]'
expect "17: payload passes" 0 "${RC}"
expect "17: the key stays in the file once" 1 "$(grep -cF 'LOG_LEVEL:' "${CH}/tpl/ledger/configmap.yaml")"
expect "17: env_vars" "" "$(env_keys ledger)"
check "17: logged as already rendered" grep -qF "Skipping LOG_LEVEL: the chart already renders it" <<< "${OUT}"

# 18. A directory the run created (a Secret template) is judged on the pristine chart like
# everything else: the second component on the key still skips a var the chart's top-level
# manifests render
new_chart svc svc
printf '%s\n' 'api:' '  image:' '    tag: "1.0.0"' '  configmap: {}' > "${CH}/values.yaml"
printf '%s\n' '{{- define "svc.fullname" -}}svc{{- end -}}' '{{- define "svc.labels" -}}a: b{{- end -}}' > "${CH}/templates/_helpers.tpl"
printf '%s\n' 'apiVersion: apps/v1' 'kind: Deployment' 'metadata:' '  name: api' 'spec:' '  env:' '    - name: EXISTING_TOKEN' '      value: x' > "${CH}/templates/deployment.yaml"
run_steps svc '[{"name":"api","version":"1.1.0","values_key":"api","env_vars":{"DB_PASSWORD":"x","EXISTING_TOKEN":"y"}},{"name":"api-b","version":"1.1.0","values_key":"api","env_vars":{"DB_PASSWORD":"x","EXISTING_TOKEN":"y"}}]'
expect "18: payload passes" 0 "${RC}"
expect "18: first component env_vars" "DB_PASSWORD" "$(env_keys api)"
expect "18: second component env_vars" "" "$(env_keys api-b)"
expect "18: second component skipped" '{}' "$(skipped api-b)"
expect "18: the already rendered var is never written" 0 "$(grep -cF 'EXISTING_TOKEN' "${CH}/templates/api/secret.yaml")"
expect "18: the Secret has one DB_PASSWORD line" 1 "$(grep -cF 'DB_PASSWORD:' "${CH}/templates/api/secret.yaml")"

# 19. The component-key view of values.yaml is the one from before the run. migrations has
# neither an image nor a configmap in the chart; the tag write for it during the run must not
# make it a component, which would drop templates/migrations from the app's render
for order in "app migrations" "migrations app"; do
  new_chart app app-helm
  printf '%s\n' 'app:' '  image:' '    tag: "1.0.0"' '  configmap:' '    LOG_LEVEL: info' 'migrations:' '  enabled: true' > "${CH}/values.yaml"
  printf '%s\n' \
    'apiVersion: v1' 'kind: ConfigMap' 'metadata:' '  name: app' 'data:' \
    '  LOG_LEVEL: {{ .Values.app.configmap.LOG_LEVEL | default "info" | quote }}' \
    '  # Extra Env Vars' > "${CH}/templates/configmap.yaml"
  mkdir -p "${CH}/templates/migrations"
  printf '%s\n' 'apiVersion: batch/v1' 'kind: Job' 'metadata:' '  name: m' 'spec:' '  env:' '    - name: APP_FLAG' '      value: x' > "${CH}/templates/migrations/job.yaml"
  p=""
  for n in ${order}; do p+='{"name":"'"$n"'","version":"1.1.0","values_key":"'"$n"'","env_vars":{"APP_FLAG":"on"}},'; done
  run_steps app "[${p%,}]"
  expect "19 (${order}): payload passes" 0 "${RC}"
  expect "19 (${order}): nothing is written" 0 "$(grep -cF 'APP_FLAG' "${CH}/templates/configmap.yaml")"
  expect "19 (${order}): app env_vars" "" "$(env_keys app)"
  expect "19 (${order}): migrations env_vars" "" "$(env_keys migrations)"
done

# 20. The snapshot dir is gone once the run ends (the run leaves files in TMPDIR, no directory)
tmp_probe=$(mktemp -d)
new_chart midaz midaz-helm
mkdir -p "${CH}/templates/ledger"
printf '%s\n' 'ledger:' '  image:' '    tag: "1.0.0"' '  configmap: {}' > "${CH}/values.yaml"
printf '%s\n' 'data:' '  LOG_LEVEL: x' '  # Extra Env Vars' > "${CH}/templates/ledger/configmap.yaml"
TMPDIR="${tmp_probe}" run_steps midaz '[{"name":"ledger","version":"1.1.0","values_key":"ledger","env_vars":{"NEW_FLAG":"on"}}]'
expect "20: payload passes" 0 "${RC}"
expect "20: no directory left in TMPDIR" 0 "$(find "${tmp_probe}" -mindepth 1 -type d | wc -l | tr -d ' ')"
rm -rf "${tmp_probe}"

exit "${fail}"
