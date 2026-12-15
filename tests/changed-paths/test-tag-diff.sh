#!/usr/bin/env bash
# Runs the "Get changed files" step of src/config/changed-paths as written against
# fixture repositories shaped like a tag push (github.event.before is all zeros).
# The diff base must be the newest tag of the same channel on a strict ancestor of
# HEAD, never a newer tag of the channel. Requires bash, git and yq v4.
set -euo pipefail

ACTION="${ACTION:-$(cd -- "$(dirname -- "$0")/../.." && pwd)/src/config/changed-paths/action.yml}"
STEP=$(yq '.runs.steps[] | select(.name == "Get changed files") | .run' "${ACTION}")
[[ -n ${STEP} && ${STEP} != null ]] || { echo "not ok - Get changed files step not found" >&2; exit 1; }

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT
printf '%s\n' "${STEP}" > "${WORK}/step.sh"

REPO="${WORK}/repo"
g() { git -C "${REPO}" -c tag.gpgSign=false -c commit.gpgSign=false "$@"; }

# Starts a new fixture repository.
fixture() {
  rm -rf "${REPO}"
  git init -q -b main "${REPO}"
  g config user.email test@example.com
  g config user.name test
}

# commit <file> [tag...]: one commit that adds <file>, then each tag on it.
commit() {
  local file=$1
  shift
  mkdir -p "${REPO}/$(dirname "${file}")"
  echo "${file}" > "${REPO}/${file}"
  g add -A
  g commit -qm "${file}"
  local tag
  for tag in "$@"; do g tag "${tag}"; done
}

FILES=""
LOG=""
# run <tag>: checks out <tag> and runs the step as a tag push.
run() {
  g checkout -q --detach "$1"
  : > "${WORK}/out"
  LOG=$(cd "${REPO}" && EVENT_NAME=push EVENT_BEFORE=0000000000000000000000000000000000000000 \
    EVENT_SHA=HEAD PR_BASE_SHA="" PR_HEAD_SHA="" BASE_REF="" \
    RUNNER_TEMP="${WORK}" GITHUB_OUTPUT="${WORK}/out" bash -e "${WORK}/step.sh")
  FILES=$(sort "${WORK}/changed-paths-files.txt" | sed '/^$/d' | tr '\n' ' ')
}

fail=0
# check <label> <expected files> <expected log text>
check() {
  if [[ "${FILES}" == "$2" && "${LOG}" == *"$3"* ]]; then
    echo "ok - $1"
  else
    echo "not ok - $1: got files '${FILES}', want '$2'; log '${LOG}', want '$3'"
    fail=1
  fi
}

fixture
commit a/1 v1.0.3
commit a/2 v1.0.4
commit b/3 v1.0.5

run v1.0.5
check "a tag push diffs against the previous tag" "b/3 " "comparing v1.0.4..v1.0.5"

run v1.0.4
check "a newer tag of the same channel is not the base" "a/2 " "comparing v1.0.3..v1.0.4"

for channel in beta rc; do
  fixture
  commit a/1 "v1.1.0-${channel}.1"
  commit a/2 "v1.1.0-${channel}.2"
  commit b/3 "v1.1.0-${channel}.3"
  run "v1.1.0-${channel}.2"
  check "a newer ${channel} tag is not the base" "a/2 " "comparing v1.1.0-${channel}.1..v1.1.0-${channel}.2"
done

fixture
commit a/1 v1.0.3
commit a/2 v1.0.4 v1.0.5
run v1.0.4
check "a newer tag on the same commit is not the base" "a/2 " "comparing v1.0.3.."

# v1.1.0 is on main. v1.0.5 is a hotfix cut from v1.0.4 and never merged back.
fixture
commit a/1 v1.0.4
commit b/2 v1.1.0
g checkout -q --detach v1.0.4
commit c/3 v1.0.5
run v1.0.5
check "a newer tag on another branch is not the base" "c/3 " "comparing v1.0.4..v1.0.5"

fixture
commit a/1 v1.0.0-beta.1
commit b/2 v1.0.0
run v1.0.0
check "the first tag of a channel lists every file" "a/1 b/2 " "First tag for channel 'release'"

exit "${fail}"
