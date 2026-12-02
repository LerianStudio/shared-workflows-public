#!/usr/bin/env bash
# Tests the parts of install-test.sh that need no cluster and no helm: argument
# handling, variant discovery, allow-list parsing, values layering, license
# placeholders, mode selection and the readiness exit class.
set -euo pipefail

SCRIPT="$(cd -- "$(dirname -- "$0")" && pwd)/install-test.sh"
WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT

fail=0
ok() { echo "ok - $1"; }
no() { echo "not ok - $1"; fail=1; }
eq() { # <label> <got> <want>
  if [[ "$2" == "$3" ]]; then ok "$1"; else no "$1 (got '$2', want '$3')"; fi
}

# ----------------- Fixture repository -----------------
cd "${WORK}"
mkdir -p charts/app charts/lib deploy/charts/nested cfg/render cfg/install cfg/extra
printf 'apiVersion: v2\nname: app\nversion: 1.0.0\n' > charts/app/Chart.yaml
printf 'apiVersion: v2\nname: lib\nversion: 1.0.0\ntype: library\n' > charts/lib/Chart.yaml
printf 'apiVersion: v2\nname: nested\nversion: 1.0.0\n' > deploy/charts/nested/Chart.yaml
printf 'a: 1\n' > cfg/render/app.yaml
printf 'b: 2\n' > cfg/extra/app.yaml
printf 'key: "IT_LICENSE_KEY"\nother: "IT_LICENSE_KEY_CARADHRAS"\n' > cfg/install/app.yaml
printf 'c: 3\n' > cfg/install/app.multi-tenant.yaml
printf 'c: 4\n' > cfg/install/app.alpha.yaml
printf 'x: 1\n' > cfg/install/application.yaml   # another chart whose name starts with "app"
printf 'x: 1\n' > cfg/install/app.Bad_Mode.yaml
cat > allow.txt <<'TXT'
# header comment
  # indented comment

app readiness          # sound, needs a datastore
app.multi-tenant       # no class: any
other # comment where the class would be
typo transient
TXT

export IT_INSTALL_VALUES_DIR=cfg/install
export IT_BASE_VALUES_DIRS=$'cfg/render\ncfg/extra/'
export IT_ALLOW_FAILURE_FILE=allow.txt
unset IT_PULL_SECRET IT_NO_HOOKS IT_TIMEOUT IT_LICENSE_KEY IT_LICENSE_KEY_CARADHRAS IT_DRY_RUN

run_script() { # <args...>; sets RC and OUT
  set +e
  OUT=$(bash "${SCRIPT}" "$@" 2>&1)
  RC=$?
  set -e
}

# ----------------- Argument handling -----------------
run_script;                                eq "no argument prints usage and exits 1" "${RC}:$(grep -c Usage <<< "${OUT}")" "1:1"
run_script --help;                         eq "--help exits 0" "${RC}" "0"
run_script --bogus;                        eq "an unknown flag exits 1" "${RC}" "1"
run_script --variants;                     eq "--variants without a chart exits 1" "${RC}" "1"
run_script charts/missing;                 eq "a chart dir without Chart.yaml exits 1" "${RC}" "1"
run_script charts/app "" Bad_Mode;         eq "a mode that is not a DNS label exits 1" "${RC}" "1"
run_script charts/app "" absent;           eq "a mode without its values file exits 1" "${RC}:$(grep -c 'variant values file' <<< "${OUT}")" "1:1"
run_script charts/app missing.yaml;        eq "a missing explicit values file exits 1" "${RC}" "1"
run_script ./charts/lib/;                  eq "a library chart is skipped with exit 0" "${RC}:$(grep -c 'library chart' <<< "${OUT}")" "0:1"

# ----------------- Variant discovery -----------------
run_script --variants app
eq "--variants lists every mode file, sorted, without the default or a lookalike chart" "${OUT}" $'Bad_Mode\nalpha\nmulti-tenant'
run_script --variants none
eq "--variants of a chart with no mode file prints nothing" "${RC}:${OUT}" "0:"
IT_INSTALL_VALUES_DIR=does/not/exist run_script --variants app
eq "--variants with no install values dir prints nothing" "${RC}:${OUT}" "0:"

# ----------------- Allow-list parsing -----------------
run_script --allow-class app;              eq "a class is read" "${OUT}" "readiness"
run_script --allow-class app.multi-tenant; eq "no class means any" "${OUT}" "any"
run_script --allow-class other;            eq "a comment in the class position means any" "${OUT}" "any"
run_script --allow-class typo;             eq "an unknown class is returned as written (absorbs nothing)" "${OUT}" "transient"
run_script --allow-class app.alpha;        eq "a chart line does not cover its variants" "${RC}:${OUT}" "0:"
run_script --allow-class header;           eq "comments are not entries" "${OUT}" ""
IT_ALLOW_FAILURE_FILE=missing.txt run_script --allow-class app
eq "a missing allow-list file means no entries" "${RC}:${OUT}" "0:"

# ----------------- Pure functions (sourced) -----------------
# shellcheck source-path=SCRIPTDIR source=install-test.sh
source "${SCRIPT}"
set +u

eq "readiness_rc: a --wait timeout is readiness" "$(readiness_rc 'Error: context deadline exceeded')" "2"
eq "readiness_rc: resources not ready is readiness" "$(readiness_rc 'resource Deployment/x not ready')" "2"
eq "readiness_rc: a hook timeout is not readiness" "$(readiness_rc 'Error: failed pre-install: timed out waiting for the condition')" "1"
eq "readiness_rc: hooks failed is not readiness" "$(readiness_rc 'pre-upgrade hooks failed: timed out waiting')" "1"
eq "readiness_rc: a render error is not readiness" "$(readiness_rc 'Error: template: x.yaml:3: nil pointer')" "1"

parse_args charts/app "" multi-tenant >/dev/null
eq "parse_args names release and namespace after the mode" "${CHART}|${INSTALL_NAME}|${REL}|${NS}" "app|app.multi-tenant|app-multi-tenant|it-app-multi-tenant"
parse_args deploy/charts/nested/ >/dev/null
eq "parse_args takes a nested charts path" "${CHART_DIR}|${CHART}|${NS}" "deploy/charts/nested|nested|it-nested"

parse_args charts/app >/dev/null
resolve_values >/dev/null
eq "values: base dirs in order, install file last" "${#VARGS[@]}" "6"
eq "values: first base dir first" "${VARGS[1]}" "cfg/render/app.yaml"
eq "values: second base dir second (trailing slash dropped)" "${VARGS[3]}" "cfg/extra/app.yaml"
eq "values: install file untouched without a license" "${VARGS[5]}" "cfg/install/app.yaml"

IT_LICENSE_KEY='lic-123' IT_LICENSE_KEY_CARADHRAS='car-456' resolve_values >/dev/null
eq "values: install file rewritten with the license" "$(cat "${VARGS[5]}")" $'key: "lic-123"\nother: "car-456"'
eq "values: the source file keeps its placeholder" "$(head -1 cfg/install/app.yaml)" 'key: "IT_LICENSE_KEY"'

parse_args charts/app "" multi-tenant >/dev/null
resolve_values >/dev/null
eq "values: a mode replaces the default install file" "${VARGS[*]}" "-f cfg/render/app.yaml -f cfg/extra/app.yaml -f cfg/install/app.multi-tenant.yaml"

IT_BASE_VALUES_DIRS="" resolve_values >/dev/null
eq "values: empty base dirs layer the install file alone" "${VARGS[*]}" "-f cfg/install/app.multi-tenant.yaml"

parse_args charts/app cfg/extra/app.yaml >/dev/null
resolve_values >/dev/null
eq "values: an explicit file replaces everything" "${VARGS[*]}" "-f cfg/extra/app.yaml"

# ----------------- Mode selection -----------------
printf '{}' > docker.json
IT_PULL_SECRET=reg IT_DOCKERCONFIG=docker.json select_mode
eq "deep with a pull secret and a docker config" "${MODE}|${WAIT[*]}|${HOOKS[*]}|${TIMEOUT}" "deep|--wait||600s"
IT_PULL_SECRET=reg IT_DOCKERCONFIG=nope.json select_mode
eq "shallow without a docker config (a fork never logged in)" "${MODE}|${HOOKS[*]}|${TIMEOUT}" "shallow|--no-hooks|180s"
IT_PULL_SECRET="" IT_DOCKERCONFIG=docker.json select_mode
eq "shallow without a pull secret" "${MODE}" "shallow"
IT_PULL_SECRET=reg IT_DOCKERCONFIG=docker.json IT_NO_HOOKS=1 select_mode
eq "IT_NO_HOOKS forces shallow" "${MODE}" "shallow"

exit "${fail}"
