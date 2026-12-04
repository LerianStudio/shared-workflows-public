#!/usr/bin/env bash
# Runs the "Validate inputs", "Charts given by the caller", "Restrict matrix on chart
# line branches" and "Place the .releaserc" steps of
# helm-chart-release.yml as written, against fixture configs.
# Requires bash, jq and mikefarah/yq v4.
# shellcheck disable=SC2015,SC2016 # `ok || no` reporting; literal ${...} in expected values
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "$0")/../.." && pwd)"
WORKFLOW="${WORKFLOW:-${ROOT}/.github/workflows/helm-chart-release.yml}"
step() { yq ".jobs.$1.steps[] | select(.name == \"$2\") | .run" "${WORKFLOW}"; }

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT
step detect "Restrict matrix on chart line branches" > "${WORK}/restrict.sh"
step release "Place the .releaserc" > "${WORK}/place.sh"
step detect "Validate inputs" > "${WORK}/inputs.sh"
step detect "Charts given by the caller" > "${WORK}/given.sh"
for s in restrict place inputs given; do
  [[ -s "${WORK}/${s}.sh" && "$(cat "${WORK}/${s}.sh")" != null ]] || { echo "not ok - step ${s} not found" >&2; exit 1; }
done

fail=0
ok() { echo "ok - $1"; }
no() { echo "not ok - $1"; fail=1; }
out() { sed -n "s/^$1=//p" "${WORK}/gh_out"; }

MATRIX_TWO='[{"name":"midaz","working_dir":"charts/midaz"},{"name":"tracer","working_dir":"charts/tracer"}]'

cat > "${WORK}/committed.json" <<'JSON'
{"extends":"semantic-release-monorepo","branches":["main",{"name":"maintenance/midaz-5.7.x","range":"5.7.x","channel":"5.7.x"}],
 "plugins":[["@semantic-release/commit-analyzer",{}],["semantic-release-helm3",{"chartPath":".","onlyUpdateVersion":true}],["@semantic-release/git",{"assets":["Chart.yaml"]}]]}
JSON
cat > "${WORK}/template.json" <<'JSON'
{"extends":"semantic-release-monorepo","branches":["main",{"name":"develop","prerelease":"beta"}],
 "plugins":[["@semantic-release/commit-analyzer",{}],["@semantic-release/release-notes-generator",{}],
  ["semantic-release-helm3",{"chartPath":"charts/chart-name","onlyUpdateVersion":true}],
  ["@semantic-release/exec",{"successCmd":"helm push charts/chart-name oci://x"}],
  ["@semantic-release/git",{"message":"chore(release): ${nextRelease.version}","assets":["charts/chart-name/Chart.yaml"]}]]}
JSON
printf '{"plugins":["semantic-release-helm3"]}\n' > "${WORK}/nogit.json"

# ----------------- Validate inputs: charts -----------------
inputs() { # charts dry_run; sets RC
  : > "${WORK}/gh_out"
  RC=0
  ( cd "${WORK}" && SOURCE=template REGISTRIES=oci://ghcr.io/lerianstudio CHARTS_PATH=charts RENDER_GATE=true \
      CHARTS="$1" DRY_RUN="$2" GITHUB_OUTPUT="${WORK}/gh_out" bash "${WORK}/inputs.sh" ) > "${WORK}/log" 2>&1 || RC=$?
}

inputs "" false
[[ ${RC} -eq 0 ]] && ok "no charts list passes" || no "no charts list passes"
inputs "midaz" true
[[ ${RC} -eq 0 ]] && ok "charts with dry_run passes" || no "charts with dry_run passes"
inputs "midaz" false
[[ ${RC} -ne 0 ]] && grep -q 'is for a dry run' "${WORK}/log" && ok "charts without dry_run is refused" || no "charts without dry_run is refused"
inputs " , " true
[[ ${RC} -ne 0 ]] && grep -q 'names no chart' "${WORK}/log" && ok "a separator-only charts list is refused" || no "a separator-only charts list is refused"

# ----------------- Charts given by the caller -----------------
mkdir -p "${WORK}/charts/midaz" "${WORK}/charts/tracer"
touch "${WORK}/charts/midaz/Chart.yaml" "${WORK}/charts/tracer/Chart.yaml"
given() { # charts; sets RC
  : > "${WORK}/gh_out"
  RC=0
  ( cd "${WORK}" && CHARTS="$1" CHARTS_PATH=charts GITHUB_OUTPUT="${WORK}/gh_out" bash "${WORK}/given.sh" ) > "${WORK}/log" 2>&1 || RC=$?
}

given "midaz, tracer"
[[ ${RC} -eq 0 && "$(out matrix)" == "${MATRIX_TWO}" ]] && ok "a comma list builds the matrix" || no "a comma list builds the matrix"
given $'tracer\nmidaz\nmidaz'
[[ ${RC} -eq 0 && "$(out matrix)" == "${MATRIX_TWO}" ]] && ok "a newline list is deduplicated" || no "a newline list is deduplicated"
given "midaz,ledger"
[[ ${RC} -ne 0 ]] && grep -q "'ledger' is not a chart directory" "${WORK}/log" && ok "a missing chart is refused" || no "a missing chart is refused"
given "../midaz"
[[ ${RC} -ne 0 ]] && ok "a path outside charts_path is refused" || no "a path outside charts_path is refused"
given ","
[[ ${RC} -ne 0 ]] && grep -q 'names no chart' "${WORK}/log" && ok "an empty list is refused" || no "an empty list is refused"

# ----------------- Restrict -----------------
restrict() { # ref source matrix [releaserc]; sets RC
  : > "${WORK}/gh_out"
  RC=0
  ( cd "${WORK}" && REF_NAME="$1" SOURCE="$2" MATRIX="$3" RELEASERC="${4:-committed.json}" CHARTS_PATH=charts DRY_RUN=false \
      GITHUB_OUTPUT="${WORK}/gh_out" bash "${WORK}/restrict.sh" ) > "${WORK}/log" 2>&1 || RC=$?
}

restrict main committed "${MATRIX_TWO}"
[[ ${RC} -eq 0 && "$(out matrix)" == "${MATRIX_TWO}" && "$(out has_charts)" == true && -z "$(out chart_line_range)" ]] \
  && ok "main keeps the whole matrix" || no "main keeps the whole matrix"

restrict main committed '[]'
[[ ${RC} -eq 0 && "$(out has_charts)" == false ]] && ok "empty matrix has no charts" || no "empty matrix has no charts"

restrict maintenance/midaz-5.7.x committed "${MATRIX_TWO}"
[[ ${RC} -eq 0 && "$(out matrix | jq -r '[.[].name]|join(",")')" == midaz && "$(out chart_line_range)" == 5.7.x ]] \
  && ok "committed chart line restricts to its chart" || no "committed chart line restricts to its chart"

restrict maintenance/tracer-1.2.x committed "${MATRIX_TWO}"
[[ ${RC} -ne 0 ]] && grep -q 'does not declare' "${WORK}/log" && ok "committed refuses an undeclared line" || no "committed refuses an undeclared line"

jq '.branches[1].range = "5.8.x"' "${WORK}/committed.json" > "${WORK}/mismatch.json"
restrict maintenance/midaz-5.7.x committed "${MATRIX_TWO}" mismatch.json
[[ ${RC} -ne 0 ]] && grep -q 'branch name says 5.7.x' "${WORK}/log" && ok "committed refuses a range mismatch" || no "committed refuses a range mismatch"

restrict hotfix/tracer-1.2.x template "${MATRIX_TWO}" missing.json
[[ ${RC} -eq 0 && "$(out matrix | jq -r '.[0].name')" == tracer && "$(out chart_line_range)" == 1.2.x ]] \
  && ok "template reads the range from the branch" || no "template reads the range from the branch"

restrict maintenance/midaz-5.x committed "${MATRIX_TWO}"
[[ ${RC} -ne 0 ]] && ok "unparsable line is refused" || no "unparsable line is refused"

restrict maintenance/midaz-05.7.x template "${MATRIX_TWO}"
[[ ${RC} -ne 0 ]] && ok "leading zero is refused" || no "leading zero is refused"

restrict maintenance/midaz-5.7.x committed '[{"name":"tracer","working_dir":"charts/tracer"}]'
[[ ${RC} -eq 0 && "$(out has_charts)" == false ]] && ok "line without its chart releases nothing" || no "line without its chart releases nothing"

# ----------------- Place -----------------
place() { # source releaserc [range] [branch]; sets RC
  rm -rf "${WORK}/charts" && mkdir -p "${WORK}/charts/midaz"
  RC=0
  ( cd "${WORK}" && CHART_NAME=midaz CHART_DIR=charts/midaz SOURCE="$1" RELEASERC="$2" \
      REGISTRIES=$'oci://ghcr.io/lerianstudio\n  oci://registry-1.docker.io/lerianstudio\n' \
      BRANCH="${4:-main}" CHART_LINE_RANGE="${3:-}" bash "${WORK}/place.sh" ) > "${WORK}/log" 2>&1 || RC=$?
  PLACED="${WORK}/charts/midaz/.releaserc.json"
}

place committed committed.json
[[ ${RC} -eq 0 ]] && cmp -s "${WORK}/committed.json" "${PLACED}" && ok "committed is copied byte for byte" || no "committed is copied byte for byte"

rm -rf "${WORK}/charts" && mkdir -p "${WORK}/charts/midaz" && touch "${WORK}/charts/midaz/.releaserc"
RC=0
( cd "${WORK}" && CHART_NAME=midaz CHART_DIR=charts/midaz SOURCE=committed RELEASERC=committed.json REGISTRIES='' BRANCH=main CHART_LINE_RANGE='' \
    bash "${WORK}/place.sh" ) > "${WORK}/log" 2>&1 || RC=$?
[[ ${RC} -ne 0 ]] && grep -q 'may not carry its own' "${WORK}/log" && ok "a chart's own .releaserc is refused" || no "a chart's own .releaserc is refused"

place template template.json
plugins=$(jq -c '[.plugins[] | if type == "array" then .[0] else . end]' "${PLACED}" 2>/dev/null || true)
prepare=$(jq -r '.plugins[] | select(type == "array" and .[0] == "@semantic-release/exec") | .[1].prepareCmd' "${PLACED}" 2>/dev/null || true)
[[ ${RC} -eq 0 \
   && "$(jq -r .tagFormat "${PLACED}")" == 'midaz-v${version}' \
   && "${plugins}" == '["@semantic-release/commit-analyzer","@semantic-release/release-notes-generator","semantic-release-helm3","@semantic-release/exec","@semantic-release/git"]' \
   && "$(jq -r '.plugins[2][1].chartPath' "${PLACED}")" == . \
   && "$(jq -c '.plugins[4][1].assets' "${PLACED}")" == '["Chart.yaml"]' \
   && "$(jq -r '.plugins[4][1].message' "${PLACED}")" == 'chore(release): ${nextRelease.version}' \
   && "$(jq -r '.plugins[3][1] | keys | join(",")' "${PLACED}")" == prepareCmd \
   && "${prepare}" == *'helm push "$1" oci://ghcr.io/lerianstudio && helm push "$1" oci://registry-1.docker.io/lerianstudio' \
   && "${prepare}" != *'${'* \
   && "$(jq -c .branches "${PLACED}")" == '["main",{"name":"develop","prerelease":"beta"}]' ]] \
  && ok "template fills tagFormat, paths and the push" || { no "template fills tagFormat, paths and the push"; cat "${WORK}/log" "${PLACED}" >&2 || true; }

# The prepare command runs as written: two pushes of the one package it built.
mkdir -p "${WORK}/bin" "${WORK}/chartdir"
cat > "${WORK}/bin/helm" <<'STUB'
#!/usr/bin/env bash
case "$1" in
  package) touch "$4/$(basename "$2")-1.0.0.tgz" ;;
  push) echo "push $(basename "$2") $3" >> "${CALLS}" ;;
esac
STUB
chmod +x "${WORK}/bin/helm"
: > "${WORK}/calls"
( cd "${WORK}/chartdir" && PATH="${WORK}/bin:${PATH}" CALLS="${WORK}/calls" bash -c "${prepare}" ) \
  && [[ "$(cat "${WORK}/calls")" == $'push chartdir-1.0.0.tgz oci://ghcr.io/lerianstudio\npush chartdir-1.0.0.tgz oci://registry-1.docker.io/lerianstudio' ]] \
  && ok "prepare packages once and pushes to every target" || no "prepare packages once and pushes to every target"

place template template.json 5.7.x maintenance/midaz-5.7.x
[[ ${RC} -eq 0 && "$(jq -c '.branches[-1]' "${PLACED}")" == '{"name":"maintenance/midaz-5.7.x","range":"5.7.x","channel":"5.7.x"}' ]] \
  && ok "template appends the chart line" || no "template appends the chart line"

jq '.branches += [{"name":"maintenance/midaz-5.7.x","range":"5.6.x"}]' "${WORK}/template.json" > "${WORK}/dup.json"
place template dup.json 5.7.x maintenance/midaz-5.7.x
[[ ${RC} -eq 0 && "$(jq '[.branches[] | objects | select(.name == "maintenance/midaz-5.7.x")] | length' "${PLACED}")" == 1 \
   && "$(jq -r '.branches[-1].range' "${PLACED}")" == 5.7.x ]] \
  && ok "template replaces a branch it already lists" || no "template replaces a branch it already lists"

place template nogit.json
[[ ${RC} -ne 0 ]] && grep -q 'must list' "${WORK}/log" && ok "template without the git plugin is refused" || no "template without the git plugin is refused"

exit "${fail}"
