#!/usr/bin/env bash
# Runs the "Detect chart line pull request" and "Determine render scope" steps of
# helm-chart-standard.yml as written against a fixture repository and a fake gh.
# Requires bash, git, awk and mikefarah/yq v4.
set -euo pipefail

WORKFLOW="${WORKFLOW:-$(cd -- "$(dirname -- "$0")/../.." && pwd)/.github/workflows/helm-chart-standard.yml}"
step() { yq ".jobs.validate.steps[] | select(.name == \"$1\") | .run" "${WORKFLOW}"; }
LINE=$(step "Detect chart line pull request")
SCOPE=$(step "Determine render scope")
for s in "${LINE}" "${SCOPE}"; do
  [[ -n ${s} && ${s} != null ]] || { echo "not ok - step not found" >&2; exit 1; }
done

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT
printf '%s\n' "${LINE}" > "${WORK}/line.sh"
printf '%s\n' "${SCOPE}" > "${WORK}/scope.sh"
mkdir "${WORK}/bin"
cat > "${WORK}/bin/gh" <<'GH'
#!/usr/bin/env bash
# gh api repos/<r>/pulls/<n>/files ... | gh api repos/<r>/pulls/<n> --jq .changed_files
case "$2" in
  */files) cat "${FAKE_FILES}" ;;
  *) echo "${FAKE_TOTAL}" ;;
esac
GH
chmod +x "${WORK}/bin/gh"

REPO="${WORK}/repo"
git init -q -b main "${REPO}"
git -C "${REPO}" config user.email test@example.com
git -C "${REPO}" config user.name test
mk() { mkdir -p "${REPO}/charts/$1"; printf 'apiVersion: v2\nname: %s\nversion: 1.0.0\n%s\n' "$1" "${2:-}" > "${REPO}/charts/$1/Chart.yaml"; }
mk app; mk other; mk lib 'type: library'; mk qlib 'type: "library"'; mk clib 'type: library # helpers'
mkdir -p "${REPO}/.github/configs/helm-render-values"
git -C "${REPO}" add -A
git -C "${REPO}" commit -qm base
BASE_SHA=$(git -C "${REPO}" rev-parse HEAD)

fail=0
ok() { echo "ok - $1"; }
no() { echo "not ok - $1"; fail=1; }

scope() { # <total> <files...>; sets RC and CHARTS
  local total=$1; shift
  printf '%s\n' "$@" > "${WORK}/files"
  : > "${WORK}/out"
  set +e
  (cd "${REPO}" && PATH="${WORK}/bin:${PATH}" FAKE_FILES="${WORK}/files" FAKE_TOTAL="${total}" \
    GH_TOKEN=x EVENT_NAME="${EVENT:-pull_request}" REPO=o/r PR_NUMBER=1 BASE_SHA="${BASE_SHA}" \
    SAMPLE_VALUES_DIR=.github/configs/helm-render-values RENDER_ALL_PATHS=$'.github/workflows/gate.yml' \
    DRY_RUN=false GITHUB_OUTPUT="${WORK}/out" bash -e "${WORK}/scope.sh" > "${WORK}/log" 2>&1)
  RC=$?
  set -e
  CHARTS=$(sed -n 's/^charts=//p' "${WORK}/out")
}
expect() { # <label> <want charts> <total> <files...>
  local label=$1 want=$2; shift 2
  scope "$@"
  if [[ ${RC} -eq 0 && "${CHARTS}" == "${want}" ]]; then ok "${label}"; else no "${label} (rc=${RC} charts='${CHARTS}' want '${want}'): $(cat "${WORK}/log")"; fi
}

expect "a changed chart is the scope" "app" 1 charts/app/values.yaml
expect "a sample values file scopes its chart" "app,other" 2 charts/app/values.yaml .github/configs/helm-render-values/other.yaml
expect "a .yml sample file is not read by the render gate" "app" 2 charts/app/x.yaml .github/configs/helm-render-values/other.yml
expect "a library change renders every chart" "" 1 charts/lib/templates/_x.tpl
expect "a quoted library type is a library" "" 1 charts/qlib/templates/_x.tpl
expect "a commented library type is a library" "" 1 charts/clib/templates/_x.tpl
expect "a render_all_paths change renders every chart" "" 2 .github/workflows/gate.yml charts/app/values.yaml
expect "a deleted chart alone renders every chart" "" 1 charts/gone/values.yaml
expect "more than 3000 files renders every chart" "" 3001 charts/app/values.yaml
EVENT=schedule expect "a non pull_request event renders every chart" "" 1 charts/app/values.yaml
if [[ ! -s "${WORK}/log" ]]; then ok "dry_run false prints no notice"; else no "dry_run false printed: $(cat "${WORK}/log")"; fi

line() { # <event> <base_ref>; sets RC and IS_LINE
  : > "${WORK}/out"
  set +e
  EVENT_NAME="$1" BASE_REF="$2" PATTERN='^(maintenance|hotfix)/.+-(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.x$' \
    DRY_RUN=false GITHUB_OUTPUT="${WORK}/out" bash -e "${WORK}/line.sh" > "${WORK}/log" 2>&1
  RC=$?
  set -e
  IS_LINE=$(sed -n 's/^is_line=//p' "${WORK}/out")
}
line pull_request maintenance/midaz-9.1.x
if [[ ${RC} -eq 0 && ${IS_LINE} == true ]]; then ok "a maintenance line is a chart line"; else no "maintenance line (rc=${RC} is_line=${IS_LINE})"; fi
line pull_request main
if [[ ${RC} -eq 0 && ${IS_LINE} == false ]]; then ok "main is not a chart line"; else no "main (rc=${RC} is_line=${IS_LINE})"; fi
line pull_request maintenance/midaz-01.2.x
if [[ ${RC} -eq 0 && ${IS_LINE} == false ]]; then ok "a leading-zero range is not a chart line"; else no "leading zero (rc=${RC} is_line=${IS_LINE})"; fi
line pull_request_target main
if [[ ${RC} -ne 0 ]] && grep -q "cannot run on pull_request_target" "${WORK}/log"; then ok "pull_request_target is refused"; else no "pull_request_target (rc=${RC}): $(cat "${WORK}/log")"; fi

MODE=$(step "Check static mode")
[[ -n ${MODE} && ${MODE} != null ]] || { echo "not ok - Check static mode step not found" >&2; exit 1; }
printf '%s\n' "${MODE}" > "${WORK}/mode.sh"
mode() { # <static_mode>; sets RC
  set +e
  STATIC_MODE="$1" bash -e "${WORK}/mode.sh" > "${WORK}/log" 2>&1
  RC=$?
  set -e
}
for m in strict baseline; do
  mode "$m"
  if [[ ${RC} -eq 0 ]]; then ok "static_mode ${m} is accepted"; else no "static_mode ${m} (rc=${RC})"; fi
done
for m in render-gate write-baseline lenient; do
  mode "$m"
  if [[ ${RC} -ne 0 ]] && grep -q "must be strict or baseline" "${WORK}/log"; then ok "static_mode ${m} is refused"; else no "static_mode ${m} (rc=${RC})"; fi
done

# The static step forwards static_mode and the baseline, and skips a chart line.
# shellcheck disable=SC2016  # the literal GitHub expressions are what is compared
WANT_MODE='${{ inputs.static_mode }}' WANT_BASELINE='${{ inputs.baseline }}'
VALIDATE='.jobs.validate.steps[] | select(.name == "Validate chart standard")'
if [[ "$(yq "${VALIDATE} | .with.mode" "${WORKFLOW}")" == "${WANT_MODE}" ]]; then ok "the static step runs in static_mode"; else no "the static step's mode is $(yq "${VALIDATE} | .with.mode" "${WORKFLOW}")"; fi
if [[ "$(yq "${VALIDATE} | .with.baseline" "${WORKFLOW}")" == "${WANT_BASELINE}" ]]; then ok "the static step gets the baseline"; else no "the static step's baseline is $(yq "${VALIDATE} | .with.baseline" "${WORKFLOW}")"; fi
if [[ "$(yq "${VALIDATE} | .if" "${WORKFLOW}")" == "steps.chart-line.outputs.is_line != 'true'" ]]; then ok "the static step skips a chart line"; else no "the static step's condition is $(yq "${VALIDATE} | .if" "${WORKFLOW}")"; fi

exit "${fail}"
