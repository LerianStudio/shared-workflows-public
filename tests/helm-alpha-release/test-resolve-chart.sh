#!/usr/bin/env bash
# Runs the two steps of helm-alpha-release.yml's resolve job as written against a
# fixture git repository: the chart is read from a <prefix>-<chart>/<goal> branch and
# the branch's changes against the default branch's merge base must touch that chart
# only. Requires bash, git and mikefarah/yq v4.
set -euo pipefail

WORKFLOW="${WORKFLOW:-$(cd -- "$(dirname -- "$0")/../.." && pwd)/.github/workflows/helm-alpha-release.yml}"
step() { yq ".jobs.resolve.steps[] | select(.name == \"$1\") | .run" "${WORKFLOW}"; }
RESOLVE=$(step "Resolve chart name from branch")
CROSS=$(step "Cross-check the branch name against the changed charts")
for s in "${RESOLVE}" "${CROSS}"; do
  [[ -n ${s} && ${s} != null ]] || { echo "not ok - resolve step not found" >&2; exit 1; }
done

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT
printf '%s\n' "${RESOLVE}" > "${WORK}/resolve.sh"
printf '%s\n' "${CROSS}" > "${WORK}/cross.sh"

REPO="${WORK}/repo"
git init -q -b main "${REPO}"
git -C "${REPO}" config user.email test@example.com
git -C "${REPO}" config user.name test
for c in chart-a chart-b fix-orders; do
  mkdir -p "${REPO}/charts/${c}"
  printf 'name: %s\n' "${c}" > "${REPO}/charts/${c}/Chart.yaml"
  printf 'a: 1\n' > "${REPO}/charts/${c}/values.yaml"
done
printf 'top\n' > "${REPO}/charts/README.md"
git -C "${REPO}" add -A
git -C "${REPO}" commit -qm base
git -C "${REPO}" update-ref refs/remotes/origin/main main

fail=0
pass() { echo "ok - $1"; }
flunk() { echo "not ok - $1"; fail=1; }

# branch <name> <edit...>: a branch off main with the given shell edits committed.
branch() {
  local name=$1; shift
  git -C "${REPO}" checkout -q -B "${name}" main
  (cd "${REPO}" && eval "$*")
  git -C "${REPO}" add -A
  git -C "${REPO}" commit -qm "${name}" --allow-empty
}

# run <branch> <ref_type>: runs both steps the way Actions does (bash -e); sets RC,
# OUT and CHART.
run() {
  local charts_path="${CHARTS_PATH_IN:-charts}"
  : > "${WORK}/out"
  set +e
  OUT=$(cd "${REPO}" && BRANCH="$1" REF_TYPE="${2:-branch}" PREFIXES="feature fix chore" \
    CHARTS_PATH="${charts_path}" GITHUB_OUTPUT="${WORK}/out" bash -e "${WORK}/resolve.sh" 2>&1)
  RC=$?
  CHART=$(sed -n 's/^chart=//p' "${WORK}/out")
  if [[ ${RC} -eq 0 ]]; then
    OUT=$(cd "${REPO}" && CHART="${CHART}" BRANCH="$1" DEFAULT_BRANCH=main CHARTS_PATH="${charts_path}" \
      bash -e "${WORK}/cross.sh" 2>&1)
    RC=$?
  fi
  set -e
}

expect_ok() { # <label> <branch> <chart>
  run "$2"
  if [[ ${RC} -eq 0 && ${CHART} == "$3" ]]; then pass "$1"; else flunk "$1 (rc=${RC} chart=${CHART}): ${OUT}"; fi
}
expect_fail() { # <label> <branch> <message fragment> [ref_type]
  run "$2" "${4:-branch}"
  if [[ ${RC} -ne 0 && ${OUT} == *"$3"* ]]; then pass "$1"; else flunk "$1 (rc=${RC}): ${OUT}"; fi
}

branch feature-chart-a/x 'echo "b: 2" >> charts/chart-a/values.yaml'
expect_ok "branch touching its own chart publishes it" feature-chart-a/x chart-a
CHARTS_PATH_IN=./charts/ expect_ok "a ./charts/ charts_path resolves the same chart" feature-chart-a/x chart-a

branch chore-chart-a/revert 'true'
expect_ok "branch with no chart change publishes" chore-chart-a/revert chart-a

branch feature-fix-orders/x 'echo "b: 2" >> charts/fix-orders/values.yaml'
expect_ok "only one prefix is stripped" feature-fix-orders/x fix-orders

branch fix-chart-a/root 'echo more >> charts/README.md; echo "b: 2" >> charts/chart-a/values.yaml'
expect_ok "a file directly under charts/ belongs to no chart" fix-chart-a/root chart-a

branch feature-chart-a/two 'echo "b: 2" >> charts/chart-a/values.yaml; echo "b: 2" >> charts/chart-b/values.yaml'
expect_fail "branch touching two charts fails" feature-chart-a/two "more than one chart"

branch feature-chart-a/other 'echo "b: 2" >> charts/chart-b/values.yaml'
expect_fail "branch named after another chart fails" feature-chart-a/other "but this branch changes charts/chart-b"

branch feature-chart-b/move 'git mv charts/chart-a/values.yaml charts/chart-b/moved.yaml'
expect_fail "a file moved out of another chart counts both charts" feature-chart-b/move "more than one chart"

expect_fail "unknown prefix fails" bad-chart-a/x "does not match"
expect_fail "missing goal fails" feature-chart-a "missing the /<goal> segment"
expect_fail "missing chart directory fails" feature-nochart/x "does not exist"
expect_fail "a tag fails" v1.0.0 "not a branch" tag

exit "${fail}"
