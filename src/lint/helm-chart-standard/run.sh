#!/usr/bin/env bash
# Runs the Helm chart standard validator for the composite action.
#
# Inputs arrive only as environment variables (INPUT_*), never interpolated into
# the script. Every path input is relative to the caller's workspace
# ($GITHUB_WORKSPACE, or the current directory outside Actions) and is resolved
# to an absolute path here, because the validator runs from this action's own
# directory, where its go.mod is.
set -euo pipefail

workspace="${GITHUB_WORKSPACE:-$PWD}"
action_dir="${GITHUB_ACTION_PATH:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"

fail() {
  echo "::error::helm-chart-standard: $*" >&2
  exit 1
}

# Resolves a workspace-relative path; an absolute one is kept as given.
resolve() {
  case "$1" in
    /*) printf '%s\n' "$1" ;;
    *) printf '%s\n' "$workspace/$1" ;;
  esac
}

mode="${INPUT_MODE:-strict}"
root_input="${INPUT_ROOT:-.}"
charts="${INPUT_CHARTS:-}"
baseline="${INPUT_BASELINE:-}"
allow_stale="${INPUT_ALLOW_STALE:-false}"
sample_values_dir="${INPUT_SAMPLE_VALUES_DIR:-}"
config="${INPUT_CONFIG:-}"

case "$allow_stale" in
  true | false) ;;
  *) fail "allow-stale-baseline must be true or false, got '$allow_stale'" ;;
esac

root="$(resolve "$root_input")"
[[ -d "$root/charts" ]] || fail "no charts directory under root '$root_input' ($root/charts)"

args=(--root "$root")
if [[ -n "$config" ]]; then
  args+=(--config "$(resolve "$config")")
fi

case "$mode" in
  strict)
    args+=(--strict)
    if [[ -n "$baseline" ]]; then
      args+=(--baseline "$(resolve "$baseline")")
    fi
    ;;
  baseline)
    [[ -n "$baseline" ]] || fail "mode baseline requires the baseline input"
    args+=(--baseline "$(resolve "$baseline")")
    if [[ "$allow_stale" == "true" ]]; then
      args+=(--allow-stale-baseline)
    fi
    ;;
  write-baseline)
    [[ -n "$baseline" ]] || fail "mode write-baseline requires the baseline input"
    args+=(--write-baseline --baseline "$(resolve "$baseline")")
    ;;
  render-gate)
    command -v helm >/dev/null 2>&1 || fail "mode render-gate needs helm on PATH; install it in an earlier step (azure/setup-helm)"
    args+=(--render-gate)
    if [[ -n "${charts//[[:space:],]/}" ]]; then
      args+=(--charts "$charts")
    else
      args+=(--all)
    fi
    if [[ -n "$sample_values_dir" ]]; then
      args+=(--sample-values-dir "$(resolve "$sample_values_dir")")
    fi
    ;;
  *)
    fail "mode must be strict, baseline, write-baseline or render-gate, got '$mode'"
    ;;
esac

if [[ "$mode" != "render-gate" && -n "$charts" ]]; then
  fail "the charts input applies to mode render-gate only"
fi
if [[ "$mode" != "baseline" && "$allow_stale" == "true" ]]; then
  fail "allow-stale-baseline applies to mode baseline only"
fi

cd "$action_dir"
# The validator's own module, never a go.work the runner happens to see.
export GOWORK=off
export GOFLAGS=-mod=readonly
exec go run ./validate-helm-charts "${args[@]}"
