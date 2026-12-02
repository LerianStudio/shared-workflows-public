#!/usr/bin/env bash
# Tests run.sh: how each input combination becomes validator arguments, and which
# ones it refuses. `go` and `helm` are stubbed on PATH, so this runs no validator;
# the validator itself is covered by `go test ./...` in this directory.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

mkdir -p "$tmp/bin" "$tmp/ws/charts" "$tmp/nohelm"
cat >"$tmp/bin/go" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$PWD|GOWORK=$GOWORK|$*"
EOF
printf '#!/usr/bin/env bash\n' >"$tmp/bin/helm"
chmod +x "$tmp/bin/go" "$tmp/bin/helm"
# A PATH holding go but no helm, for the render-gate precondition.
ln -s "$tmp/bin/go" "$tmp/nohelm/go"

failures=0
ws="$tmp/ws"

# run_case <name> <want exit> <want output substring> [VAR=value ...]
run_case() {
  local name="$1" want_code="$2" want="$3"
  shift 3
  local out code=0
  out="$(env -i PATH="$tmp/bin:/usr/bin:/bin" GITHUB_WORKSPACE="$ws" GITHUB_ACTION_PATH="$here" "$@" bash "$here/run.sh" 2>&1)" || code=$?
  if [[ "$code" != "$want_code" || "$out" != *"$want"* ]]; then
    echo "FAIL: $name: exit $code (want $want_code), output: $out (want: $want)"
    failures=$((failures + 1))
  else
    echo "ok:   $name"
  fi
}

C="--config $ws/.github/configs/helm-chart-standard.yml"

run_case "defaults run strict from the action dir" 0 "$here|GOWORK=off|run ./validate-helm-charts --root $ws/. $C --strict" \
  INPUT_CONFIG=.github/configs/helm-chart-standard.yml
run_case "strict with a baseline" 0 "--strict --baseline $ws/b.yaml" \
  INPUT_MODE=strict INPUT_BASELINE=b.yaml
run_case "baseline" 0 "--root $ws/. --baseline $ws/b.yaml" \
  INPUT_MODE=baseline INPUT_BASELINE=b.yaml
run_case "baseline allowing stale entries" 0 "--baseline $ws/b.yaml --allow-stale-baseline" \
  INPUT_MODE=baseline INPUT_BASELINE=b.yaml INPUT_ALLOW_STALE=true
run_case "write-baseline" 0 "--write-baseline --baseline /abs/b.yaml" \
  INPUT_MODE=write-baseline INPUT_BASELINE=/abs/b.yaml
run_case "render-gate, every chart" 0 "--render-gate --all --sample-values-dir $ws/v" \
  INPUT_MODE=render-gate INPUT_SAMPLE_VALUES_DIR=v
run_case "render-gate, named charts" 0 "--render-gate --charts a, b" \
  INPUT_MODE=render-gate "INPUT_CHARTS=a, b"
run_case "render-gate, blank charts means every chart" 0 "--render-gate --all" \
  INPUT_MODE=render-gate "INPUT_CHARTS= , "
run_case "an input carrying shell stays one argument" 0 "--charts \$(touch $tmp/pwned);x" \
  INPUT_MODE=render-gate "INPUT_CHARTS=\$(touch $tmp/pwned);x"
[[ ! -e "$tmp/pwned" ]] || { echo "FAIL: an input was evaluated by the shell"; failures=$((failures + 1)); }

run_case "unknown mode" 1 "mode must be strict, baseline, write-baseline or render-gate" INPUT_MODE=lint
run_case "baseline without a baseline" 1 "mode baseline requires the baseline input" INPUT_MODE=baseline
run_case "write-baseline without a baseline" 1 "mode write-baseline requires the baseline input" INPUT_MODE=write-baseline
run_case "charts outside render-gate" 1 "the charts input applies to mode render-gate only" INPUT_CHARTS=a
run_case "allow-stale outside baseline" 1 "allow-stale-baseline applies to mode baseline only" INPUT_ALLOW_STALE=true
run_case "allow-stale not a boolean" 1 "allow-stale-baseline must be true or false" INPUT_ALLOW_STALE=yes
run_case "root without charts" 1 "no charts directory under root 'nope'" INPUT_ROOT=nope

code=0
out="$(env -i PATH="$tmp/nohelm:/usr/bin:/bin" GITHUB_WORKSPACE="$ws" GITHUB_ACTION_PATH="$here" INPUT_MODE=render-gate bash "$here/run.sh" 2>&1)" || code=$?
if [[ "$code" != 1 || "$out" != *"needs helm on PATH"* ]]; then
  echo "FAIL: render-gate without helm: exit $code, output: $out"
  failures=$((failures + 1))
else
  echo "ok:   render-gate without helm"
fi

if [[ "$failures" -gt 0 ]]; then
  echo "$failures failure(s)"
  exit 1
fi
echo "all run.sh cases passed"
