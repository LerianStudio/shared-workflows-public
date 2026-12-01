#!/usr/bin/env bash
# Runs the "Get changed files" step of src/config/changed-paths as written against a
# fixture repository shaped like a pull_request run: HEAD is the merge ref built on
# the base branch's current tip, while the event's base.sha is an older base commit.
# Only the pull request's own files may be listed. Requires bash, git and yq v4.
set -euo pipefail

ACTION="${ACTION:-$(cd -- "$(dirname -- "$0")/../.." && pwd)/src/config/changed-paths/action.yml}"
STEP=$(yq '.runs.steps[] | select(.name == "Get changed files") | .run' "${ACTION}")
[[ -n ${STEP} && ${STEP} != null ]] || { echo "not ok - Get changed files step not found" >&2; exit 1; }

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT
printf '%s\n' "${STEP}" > "${WORK}/step.sh"

ORIGIN="${WORK}/origin"
git init -q -b main "${ORIGIN}"
g() { git -C "${ORIGIN}" "$@"; }
g config user.email test@example.com
g config user.name test
commit() { mkdir -p "${ORIGIN}/$(dirname "$1")"; echo "$2" >> "${ORIGIN}/$1"; g add -A; g commit -qm "$1"; }

commit charts/app/values.yaml base
OLD_BASE=$(g rev-parse HEAD)
g checkout -q -b feature
commit charts/app/values.yaml change
g checkout -q main
commit charts/other/values.yaml main-moved
commit charts/third/values.yaml main-moved
# The branch catches up with main, as a PR updated from its base does.
g checkout -q feature
g merge -q --no-edit main
HEAD_SHA=$(g rev-parse HEAD)
g checkout -q main
# GitHub's merge ref: the PR head merged into the base branch's current tip.
g checkout -q --detach main
# --no-ff: the branch already merged main, so a plain merge would fast-forward and
# HEAD would be the PR head itself instead of a merge commit.
g merge -q --no-ff --no-edit "${HEAD_SHA}"
MERGE_SHA=$(g rev-parse HEAD)
g checkout -q main

[[ "${MERGE_SHA}" != "${HEAD_SHA}" ]] || { echo "not ok - fixture merge ref equals the PR head" >&2; exit 1; }
# A tag named like the remote base must not shadow it.
git -C "${ORIGIN}" -c tag.gpgSign=false tag origin/main "${HEAD_SHA}"

CLONE="${WORK}/clone"
git clone -q "${ORIGIN}" "${CLONE}"
git -C "${CLONE}" fetch -q origin "${MERGE_SHA}"
git -C "${CLONE}" checkout -q --detach "${MERGE_SHA}"

fail=0
run() { # <base.sha> <head.sha> <base_ref>
  : > "${WORK}/out"
  (cd "${CLONE}" && EVENT_NAME=pull_request PR_BASE_SHA="$1" PR_HEAD_SHA="$2" BASE_REF="$3" \
    EVENT_BEFORE="" EVENT_SHA="${MERGE_SHA}" RUNNER_TEMP="${WORK}" GITHUB_OUTPUT="${WORK}/out" \
    bash -e "${WORK}/step.sh")
  FILES=$(sort "${WORK}/changed-paths-files.txt" | sed '/^$/d' | tr '\n' ' ')
}
check() { # <label> <expected>
  if [[ "${FILES}" == "$2" ]]; then echo "ok - $1"; else echo "not ok - $1: got '${FILES}', want '$2'"; fail=1; fi
}

run "${OLD_BASE}" "${HEAD_SHA}" main
check "a stale base.sha lists only the pull request's files" "charts/app/values.yaml "

run "${OLD_BASE}" "0000000000000000000000000000000000000001" main
check "a head missing from the clone falls back to base.sha..HEAD" "charts/app/values.yaml charts/other/values.yaml charts/third/values.yaml "

exit "${fail}"
