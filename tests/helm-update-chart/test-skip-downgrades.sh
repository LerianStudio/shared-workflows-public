#!/usr/bin/env bash
# Runs the "Process all components" and "Build PR body" steps of helm-update-chart.yml as
# written and asserts that a chart bump never lowers a version: a component whose requested
# version is below its image tag in the chart keeps the chart's tag, appVersion never goes
# down, the run warns instead of failing, and the PR body lists what was kept. The case is
# LerianStudio/helm#3451: midaz maintenance/v3.8.x released crm and ledger as 3.8.12 for the
# 9.1.x chart line, which runs ledger 4.0.2. Requires bash, jq and mikefarah/yq v4.
set -euo pipefail

WORKFLOW="${WORKFLOW:-$(cd -- "$(dirname -- "$0")/../.." && pwd)/.github/workflows/helm-update-chart.yml}"
PROCESS=$(yq '.jobs.update-chart.steps[] | select(.name == "Process all components") | .run' "${WORKFLOW}")
BODY=$(yq '.jobs.update-chart.steps[] | select(.name == "Build PR body") | .run' "${WORKFLOW}")
[[ -n ${PROCESS} && ${PROCESS} != null ]] || { echo "not ok - Process all components step not found" >&2; exit 1; }
[[ -n ${BODY} && ${BODY} != null ]] || { echo "not ok - Build PR body step not found" >&2; exit 1; }

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT
# The steps read and write fixed /tmp paths; point them at this run's copies.
for f in components.json pr_body.md downgrades.md; do
  PROCESS="${PROCESS//\/tmp\/${f}/${WORK}/${f}}"
  BODY="${BODY//\/tmp\/${f}/${WORK}/${f}}"
done
printf '%s\n' "${PROCESS}" > "${WORK}/process.sh"
printf '%s\n' "${BODY}" > "${WORK}/body.sh"

fail=0
pass() { echo "ok - $1"; }
flunk() { echo "not ok - $1"; fail=1; }

output() { grep -E "^$1=" "${WORK}/github_output" | tail -n1 | cut -d= -f2-; }

CHART=midaz
CHART_DIR="${WORK}/charts/${CHART}"

# The 9.1.x chart line: crm on the 3.8.x app line, ledger and appVersion on 4.0.x.
fixture_chart() {
  rm -rf "${WORK}/charts"
  mkdir -p "${CHART_DIR}/templates"
  printf '%s\n' \
    'apiVersion: v2' \
    "name: ${CHART}" \
    'version: 9.1.4' \
    'appVersion: "4.0.2"' > "${CHART_DIR}/Chart.yaml"
  printf '%s\n' \
    'crm:' '  image:' '    tag: "3.8.11"' \
    'ledger:' '  image:' '    tag: "4.0.2"' > "${CHART_DIR}/values.yaml"
}

# components <crm version> <ledger version>
components() {
  printf '[{"name":"midaz-crm","version":"%s","values_key":"crm","env_vars":{}},{"name":"midaz-ledger","version":"%s","values_key":"ledger","env_vars":{}}]' "$1" "$2"
}

# run_steps <components json> <is_legacy>; sets RC and OUT. Runs the way Actions runs a
# bash step (bash -e) with the env the workflow passes in.
run_steps() {
  printf '%s\n' "$1" > "${WORK}/components.json"
  : > "${WORK}/github_output"
  rm -f "${WORK}/pr_body.md" "${WORK}/downgrades.md"
  set +e
  OUT=$(CHART="${CHART}" CHARTS_PATH="${WORK}/charts" IS_LEGACY="$2" UPDATE_APP_VERSION=true \
    GITHUB_OUTPUT="${WORK}/github_output" bash -e "${WORK}/process.sh" 2>&1)
  RC=$?
  if [[ ${RC} -eq 0 ]]; then
    OUT+=$(CHART="${CHART}" BASE_BRANCH=maintenance/midaz-9.1.x IS_LEGACY="$2" \
      SOURCE_BRANCH=maintenance/v3.8.x VERSION_LINE=3.8 CHART_TAG=midaz-v9.1.0 \
      HAS_NEW_ENV_VARS="$(output has_new_env_vars)" \
      HAS_SKIPPED_ENV_VARS="$(output has_skipped_env_vars)" \
      SKIPPED_COUNT="$(output skipped_env_vars_count)" \
      UPDATED_COMPONENTS="$(output updated_components)" \
      GITHUB_OUTPUT="${WORK}/github_output" bash -e "${WORK}/body.sh" 2>&1)
    RC=$?
  fi
  set -e
}

tag() { yq -r ".$1.image.tag" "${CHART_DIR}/values.yaml"; }
app_version() { yq -r '.appVersion' "${CHART_DIR}/Chart.yaml"; }
expect() { # <label> <got> <want>
  if [[ $2 == "$3" ]]; then pass "$1"; else flunk "$1 (got '$2', want '$3')"; fi
}

# 1. helm#3451: the legacy patch bumps crm and leaves ledger and appVersion where they are.
fixture_chart
run_steps "$(components 3.8.12 3.8.12)" true
expect "legacy downgrade: job steps pass" "${RC}" 0
[[ ${RC} -eq 0 ]] || echo "${OUT}"
expect "legacy downgrade: crm is bumped" "$(tag crm)" 3.8.12
expect "legacy downgrade: ledger keeps its tag" "$(tag ledger)" 4.0.2
expect "legacy downgrade: appVersion is kept" "$(app_version)" 4.0.2
expect "legacy downgrade: only crm is reported as updated" "$(output updated_components)" "midaz-crm@3.8.12"
if grep -qF "::warning::Downgrade requested but not applied: midaz-ledger 4.0.2 -> 3.8.12" <<< "${OUT}"; then
  pass "legacy downgrade: the ledger downgrade is a warning"
else
  flunk "legacy downgrade: the ledger downgrade is a warning"
fi
if grep -qF "::warning::Downgrade requested but not applied: appVersion 4.0.2 -> 3.8.12" <<< "${OUT}"; then
  pass "legacy downgrade: the appVersion downgrade is a warning"
else
  flunk "legacy downgrade: the appVersion downgrade is a warning"
fi
PR_BODY=$(cat "${WORK}/pr_body.md" 2>/dev/null || true)
for line in "## ⚠️ Downgrade Requested but Not Applied" "| midaz-ledger | 4.0.2 | 3.8.12 |" "| appVersion | 4.0.2 | 3.8.12 |"; do
  if grep -qF -- "${line}" <<< "${PR_BODY}"; then pass "legacy downgrade: PR body has '${line}'"; else flunk "legacy downgrade: PR body has '${line}'"; fi
done
if grep -qF "| midaz-ledger | 3.8.12 |" <<< "${PR_BODY}"; then
  flunk "legacy downgrade: the components table leaves the kept ledger out"
else
  pass "legacy downgrade: the components table leaves the kept ledger out"
fi

# 2. Every component goes up: nothing is kept and the PR body has no downgrade section.
fixture_chart
run_steps "$(components 3.8.12 4.0.3)" true
expect "upgrade: job steps pass" "${RC}" 0
expect "upgrade: crm is bumped" "$(tag crm)" 3.8.12
expect "upgrade: ledger is bumped" "$(tag ledger)" 4.0.3
expect "upgrade: appVersion follows the highest version" "$(app_version)" 4.0.3
if grep -qF "Downgrade" "${WORK}/pr_body.md"; then
  flunk "upgrade: PR body has no downgrade section"
else
  pass "upgrade: PR body has no downgrade section"
fi

# 3. Every component would go down: the chart is left untouched and the run still passes.
fixture_chart
run_steps "$(components 3.8.10 4.0.1)" true
expect "all downgrades: job steps pass" "${RC}" 0
expect "all downgrades: crm keeps its tag" "$(tag crm)" 3.8.11
expect "all downgrades: ledger keeps its tag" "$(tag ledger)" 4.0.2
expect "all downgrades: appVersion is kept" "$(app_version)" 4.0.2
expect "all downgrades: nothing is reported as updated" "$(output updated_components)" ""

# 4. A non-semver tag in the chart is not compared: the requested version is written.
fixture_chart
yq -i '.ledger.image.tag = "latest"' "${CHART_DIR}/values.yaml"
run_steps "$(components 3.8.12 3.8.12)" true
expect "non-semver tag: job steps pass" "${RC}" 0
expect "non-semver tag: ledger is written" "$(tag ledger)" 3.8.12

# 5. A payload not flagged as legacy whose components all sit below the chart (a
#    maintenance tag dispatched without is_legacy_patch) is still refused, even though
#    every component was skipped and nothing was applied.
fixture_chart
run_steps "$(components 3.8.10 3.8.12)" false
if [[ ${RC} -ne 0 ]] && grep -qF "refusing to roll the mainline chart back" <<< "${OUT}"; then
  pass "mainline all downgrades: the rollback check refuses the payload"
else
  flunk "mainline all downgrades: the rollback check refuses the payload (exit ${RC}): ${OUT}"
fi
expect "mainline all downgrades: appVersion is kept" "$(app_version)" 4.0.2
expect "mainline all downgrades: ledger keeps its tag" "$(tag ledger)" 4.0.2

# 6. A skipped component's env vars are left alone: the ledger ConfigMap is not touched
#    and the run reports no new env vars.
fixture_chart
mkdir -p "${CHART_DIR}/templates/ledger"
printf '%s\n' 'data:' '  # Extra Env Vars' > "${CHART_DIR}/templates/ledger/configmap.yaml"
cp "${CHART_DIR}/templates/ledger/configmap.yaml" "${WORK}/configmap.before"
run_steps '[{"name":"midaz-crm","version":"3.8.12","values_key":"crm","env_vars":{}},{"name":"midaz-ledger","version":"3.8.12","values_key":"ledger","env_vars":{"NEW_LEDGER_VAR":"on"}}]' true
expect "skipped env vars: job steps pass" "${RC}" 0
if cmp -s "${WORK}/configmap.before" "${CHART_DIR}/templates/ledger/configmap.yaml"; then
  pass "skipped env vars: the ledger ConfigMap is untouched"
else
  flunk "skipped env vars: the ledger ConfigMap is untouched"
fi
expect "skipped env vars: has_new_env_vars=false" "$(output has_new_env_vars)" false

exit "${fail}"
