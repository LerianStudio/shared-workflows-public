#!/usr/bin/env bash
# Runs the "Process all components" and "Build PR body" steps of helm-update-chart.yml as
# written against a chart whose ConfigMap and Secret are template-owned
# (templates/configmap.yaml and templates/secrets.yaml at the templates root, no
# "# Extra Env Vars" / "# Extra Secret Vars" marker), like plugin-br-payments, and
# asserts that the new vars the run could not write are reported apart from the ones it
# added (shared-workflows-public#70): never in the "New Env Vars" column, always in the
# "Env Vars Not Wired" section, with the feat title and the Attention note kept so the
# PR stays off the routine auto-merge path. Requires bash, jq and mikefarah/yq v4.
set -euo pipefail

WORKFLOW="${WORKFLOW:-$(cd -- "$(dirname -- "$0")/../.." && pwd)/.github/workflows/helm-update-chart.yml}"
PROCESS=$(yq '.jobs.update-chart.steps[] | select(.name == "Process all components") | .run' "${WORKFLOW}")
BODY=$(yq '.jobs.update-chart.steps[] | select(.name == "Build PR body") | .run' "${WORKFLOW}")
[[ -n ${PROCESS} && ${PROCESS} != null ]] || { echo "not ok - Process all components step not found" >&2; exit 1; }
[[ -n ${BODY} && ${BODY} != null ]] || { echo "not ok - Build PR body step not found" >&2; exit 1; }

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT
# The steps read and write fixed /tmp paths; point them at this run's copies.
PROCESS="${PROCESS//\/tmp\/components.json/${WORK}/components.json}"
BODY="${BODY//\/tmp\/components.json/${WORK}/components.json}"
BODY="${BODY//\/tmp\/pr_body.md/${WORK}/pr_body.md}"
printf '%s\n' "${PROCESS}" > "${WORK}/process.sh"
printf '%s\n' "${BODY}" > "${WORK}/body.sh"

fail=0
pass() { echo "ok - $1"; }
flunk() { echo "not ok - $1"; fail=1; }

output() { grep -E "^$1=" "${WORK}/github_output" | tail -n1 | cut -d= -f2-; }

# run_steps <chart> <components json>; sets RC and OUT. Runs the way Actions runs a bash
# step (bash -e) with the env the workflow passes in.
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

# A single-service chart shaped like plugin-br-payments: root image, values under app,
# template-owned ConfigMap and Secret at the templates root, helpers not named after
# the chart.
# shellcheck disable=SC2016 # Helm template text, written verbatim
payments_chart() {
  rm -rf "${WORK}/charts"
  local dir="${WORK}/charts/plugin-br-payments"
  mkdir -p "${dir}/templates"
  printf '%s\n' \
    'apiVersion: v2' \
    'name: plugin-br-payments-helm' \
    'annotations:' \
    '  lerian.studio/chart-type: single-service' \
    'version: 2.8.0' \
    'appVersion: "1.6.0"' > "${dir}/Chart.yaml"
  printf '%s\n' 'image:' '  tag: "1.6.0"' 'app:' '  configmap: {}' '  secrets: {}' > "${dir}/values.yaml"
  printf '%s\n' '{{- define "plugin-br-payments.fullname" -}}plugin-br-payments{{- end }}' > "${dir}/templates/_helpers.tpl"
  printf '%s\n' \
    '{{- $cm := .Values.app.configmap | default dict -}}' \
    'data:' \
    '  {{- if hasKey $cm "LOG_LEVEL" }}' \
    '  LOG_LEVEL: {{ index $cm "LOG_LEVEL" | quote }}' \
    '  {{- end }}' > "${dir}/templates/configmap.yaml"
  printf '%s\n' \
    'stringData:' \
    '  {{- range $key := list "POSTGRES_PASSWORD" }}' \
    '  {{- end }}' > "${dir}/templates/secrets.yaml"
}
CHART_DIR="${WORK}/charts/plugin-br-payments"

# 1. The plugin-br-payments 1.7.0 shape: one var the chart renders, new configmap and
#    secret vars it has no marked template for.
payments_chart
before_cm=$(cat "${CHART_DIR}/templates/configmap.yaml")
before_sec=$(cat "${CHART_DIR}/templates/secrets.yaml")
run_steps plugin-br-payments '[{"name":"plugin-br-payments","version":"1.7.0","values_key":"app","env_vars":{
  "LOG_LEVEL":"info","COLLECTIONS_SILOC_BASE_URL":"https://siloc","COLLECTIONS_SILOC_CLIENT_SECRET":"",
  "CNAB_AMENDMENTS_ENABLED":"false"}}]'
if [[ ${RC} -eq 0 ]]; then pass "template-owned payload passes"; else flunk "template-owned payload passes (exit ${RC}): ${OUT}"; fi
if [[ $(yq -r '.image.tag' "${CHART_DIR}/values.yaml") == "1.7.0" ]]; then pass "root image tag bumped"; else flunk "root image tag bumped"; fi
if [[ $(cat "${CHART_DIR}/templates/configmap.yaml") == "${before_cm}" && $(cat "${CHART_DIR}/templates/secrets.yaml") == "${before_sec}" ]]; then
  pass "templates left untouched"
else
  flunk "templates left untouched"
fi
if [[ ! -e ${CHART_DIR}/templates/app ]]; then pass "no templates/app directory created"; else flunk "no templates/app directory created"; fi
got=$(jq -c '.[0].env_vars' "${WORK}/components.json")
if [[ ${got} == "{}" ]]; then pass "no var reported as added"; else flunk "no var reported as added (got ${got})"; fi
got=$(jq -c '.[0].skipped_env_vars' "${WORK}/components.json")
want='{"COLLECTIONS_SILOC_BASE_URL":"configmap","COLLECTIONS_SILOC_CLIENT_SECRET":"secret","CNAB_AMENDMENTS_ENABLED":"configmap"}'
if [[ ${got} == "${want}" ]]; then pass "the three new vars reported as not wired"; else flunk "the three new vars reported as not wired (got ${got})"; fi
for kv in has_new_env_vars=true has_skipped_env_vars=true skipped_env_vars_count=3; do
  got=$(output "${kv%%=*}")
  if [[ ${got} == "${kv#*=}" ]]; then pass "${kv}"; else flunk "${kv} (got ${got})"; fi
done
if grep -qF "::warning::3 new env var(s) were not wired into plugin-br-payments" <<< "${OUT}"; then pass "run warns with the count"; else flunk "run warns with the count"; fi
got=$(output pr_title)
if [[ ${got} == "feat(plugin-br-payments): update plugin-br-payments@1.7.0" ]]; then pass "feat title kept"; else flunk "feat title kept (got ${got})"; fi
PR_BODY=$(cat "${WORK}/pr_body.md" 2>/dev/null || true)
if grep -qF "| plugin-br-payments | 1.7.0 | - |" <<< "${PR_BODY}"; then pass "New Env Vars column empty"; else flunk "New Env Vars column empty"; fi
if grep -qF "## ⚠️ Env Vars Not Wired (3)" <<< "${PR_BODY}"; then pass "body has the not-wired section"; else flunk "body has the not-wired section"; fi
for row in "| plugin-br-payments | COLLECTIONS_SILOC_BASE_URL | configmap |" \
           "| plugin-br-payments | COLLECTIONS_SILOC_CLIENT_SECRET | secret |" \
           "| plugin-br-payments | CNAB_AMENDMENTS_ENABLED | configmap |"; do
  if grep -qF "${row}" <<< "${PR_BODY}"; then pass "body lists ${row}"; else flunk "body lists ${row}"; fi
done
if grep -qF "**Attention:**" <<< "${PR_BODY}"; then pass "Attention note kept (not routine)"; else flunk "Attention note kept (not routine)"; fi
if ! grep -qF "LOG_LEVEL" <<< "${PR_BODY}"; then pass "already-rendered var not listed"; else flunk "already-rendered var not listed"; fi

# 2. Every new var already rendered: a routine fix bump, no section.
payments_chart
run_steps plugin-br-payments '[{"name":"plugin-br-payments","version":"1.7.1","values_key":"app","env_vars":{"LOG_LEVEL":"info"}}]'
if [[ ${RC} -eq 0 ]]; then pass "already-rendered payload passes"; else flunk "already-rendered payload passes (exit ${RC}): ${OUT}"; fi
for kv in has_new_env_vars=false has_skipped_env_vars=false skipped_env_vars_count=0; do
  got=$(output "${kv%%=*}")
  if [[ ${got} == "${kv#*=}" ]]; then pass "${kv}"; else flunk "${kv} (got ${got})"; fi
done
got=$(output pr_title)
if [[ ${got} == "fix(plugin-br-payments): update plugin-br-payments@1.7.1" ]]; then pass "fix title"; else flunk "fix title (got ${got})"; fi
PR_BODY=$(cat "${WORK}/pr_body.md" 2>/dev/null || true)
if ! grep -qF "Not Wired" <<< "${PR_BODY}" && ! grep -qF "Attention" <<< "${PR_BODY}"; then pass "no section, no note"; else flunk "no section, no note"; fi

# 3. A chart with the marker: vars are added and reported in the column, no section.
rm -rf "${WORK}/charts"
APP="${WORK}/charts/plugin-x"
mkdir -p "${APP}/templates/api"
printf '%s\n' 'apiVersion: v2' 'name: plugin-x' 'version: 1.0.0' 'appVersion: "1.0.0"' > "${APP}/Chart.yaml"
printf '%s\n' 'api:' '  image:' '    tag: "1.0.0"' > "${APP}/values.yaml"
printf '%s\n' 'data:' '  # Extra Env Vars' > "${APP}/templates/api/configmap.yaml"
run_steps plugin-x '[{"name":"plugin-x","version":"1.1.0","values_key":"api","env_vars":{"LOG_LEVEL":"info"}}]'
if [[ ${RC} -eq 0 ]]; then pass "marked chart passes"; else flunk "marked chart passes (exit ${RC}): ${OUT}"; fi
got=$(output has_skipped_env_vars)
if [[ ${got} == "false" ]]; then pass "nothing skipped"; else flunk "nothing skipped (got ${got})"; fi
PR_BODY=$(cat "${WORK}/pr_body.md" 2>/dev/null || true)
if grep -qF "| plugin-x | 1.1.0 | LOG_LEVEL |" <<< "${PR_BODY}" && ! grep -qF "Not Wired" <<< "${PR_BODY}"; then
  pass "added var in the column, no section"
else
  flunk "added var in the column, no section"
fi

exit "${fail}"
