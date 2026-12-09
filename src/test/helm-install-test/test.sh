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
printf '# Allow-list format: <chart>[.<mode>] [class]\n\n# every entry fixed\n' > header-only.txt
IT_ALLOW_FAILURE_FILE=header-only.txt run_script --allow-class app
eq "an allow-list of only comments exits 0 with no class" "${RC}:${OUT}" "0:"
: > empty.txt
IT_ALLOW_FAILURE_FILE=empty.txt run_script --allow-class app
eq "an empty allow-list exits 0 with no class" "${RC}:${OUT}" "0:"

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


# ----------------- Readiness needs everything applied -----------------
eq "readiness_rc: an admission webhook timeout is not readiness" "$(readiness_rc 'failed calling webhook "x": context deadline exceeded')" "1"
NS=it-app
helm() { [[ "$1 $2" == "get manifest" ]] && printf '%s' "${FAKE_MANIFEST:-}"; }
# The lookup must default to the release namespace without enforcing it: the stub
# records the namespace set on the temporary kubeconfig, refuses an explicit -n (which
# would reject objects pinned to their own namespace), and finds the objects only when
# the default is $NS.
kubectl() {
  case "$*" in
    "config view --raw") echo "apiVersion: v1" ;;
    "config set-context --current --namespace "*) echo "${@: -1}" >"${KUBECONFIG}.ns" ;;
    "get -f - -o name")
      cat >/dev/null
      [[ "$(cat "${KUBECONFIG}.ns" 2>/dev/null)" == "$NS" ]] || return 1
      return "${FAKE_GET_RC:-0}" ;;
    *) return 1 ;;
  esac
}
FAKE_MANIFEST=$'kind: Deployment\nmetadata:\n  name: x' FAKE_GET_RC=0
eq "readiness_rc: a wait timeout with every object applied is readiness" "$(readiness_rc 'Error: context deadline exceeded' app)" "2"
FAKE_GET_RC=1
eq "readiness_rc: a timeout before every object exists is not readiness" "$(readiness_rc 'Error: context deadline exceeded' app)" "1"
FAKE_GET_RC=0
eq "readiness_rc: an upgrade patch that timed out is not readiness" "$(readiness_rc 'Error: UPGRADE FAILED: cannot patch "x" with kind Deployment: Timeout: request did not complete within requested timeout - context deadline exceeded' app)" "1"
eq "readiness_rc: a create the API refused is not readiness" "$(readiness_rc 'Error: failed to create resource: context deadline exceeded' app)" "1"
FAKE_MANIFEST="" FAKE_GET_RC=0
eq "readiness_rc: no stored manifest is not readiness" "$(readiness_rc 'Error: context deadline exceeded' app)" "1"
unset -f helm kubectl

# ----------------- Objects are counted from the release manifest -----------------
# The count comes from the release's stored manifest, so a release of only
# cluster-scoped objects (a StorageClass) counts, and an empty manifest counts 0.
# The stub answers `kubectl get -f -` with one name per object it reads, the way
# kubectl does, and drops the objects named in FAKE_MISSING when --ignore-not-found.
NS=it-app
helm() { [[ "$1 $2" == "get manifest" ]] && printf '%s' "${FAKE_MANIFEST:-}"; }
kubectl() {
  case "$*" in
    "config view --raw") echo "apiVersion: v1" ;;
    "config set-context --current --namespace "*) : ;;
    "get -f - -o name"*)
      local names
      names="$(awk '/^kind:/ { k = tolower($2) } /^  name:/ { print k "/" $2 }')"
      if [[ -n "${FAKE_MISSING:-}" ]]; then
        names="$(grep -vxF "${FAKE_MISSING}" <<<"${names}")"
        [[ "$*" == *--ignore-not-found* ]] || { printf '%s\n' "${names}"; return 1; }
      fi
      printf '%s\n' "${names}" ;;
    *) return 1 ;;
  esac
}
FAKE_MANIFEST=$'---\napiVersion: storage.k8s.io/v1\nkind: StorageClass\nmetadata:\n  name: fast\nprovisioner: x\n'
eq "release_objects: a release of only a StorageClass counts it" "$(release_objects app)" "1"
if all_applied app; then ok "all_applied: a cluster-scoped release that exists is applied"; else no "all_applied rejected an existing cluster-scoped release"; fi
FAKE_MANIFEST=$'---\nkind: ClusterRole\nmetadata:\n  name: r\n---\nkind: ConfigMap\nmetadata:\n  name: c\n---\nkind: Deployment\nmetadata:\n  name: d\n'
eq "release_objects: every kind and scope in the manifest counts" "$(release_objects app)" "3"
FAKE_MISSING=configmap/c
eq "release_objects: an object missing from the cluster is not counted" "$(release_objects app)" "2"
if all_applied app; then no "all_applied accepted a release with a missing object"; else ok "all_applied: a release with a missing object is not applied"; fi
FAKE_MISSING=""
FAKE_MANIFEST=$'\n  \n'
eq "release_objects: an empty manifest counts 0" "$(release_objects app)" "0"
FAKE_MANIFEST=""
eq "release_objects: no stored manifest counts 0" "$(release_objects app)" "0"
unset -f helm kubectl
unset FAKE_MANIFEST FAKE_MISSING

# ----------------- Explicit values get the license -----------------
parse_args charts/app cfg/install/app.yaml >/dev/null
IT_LICENSE_KEY='lic-xyz' resolve_values >/dev/null
eq "values: an explicit file gets the license substituted" "$(head -1 "${VARGS[1]}")" 'key: "lic-xyz"'

# ----------------- Pull credentials -----------------
PULL_SECRET=it-registry
eq "sa_pull_patch: no secrets adds the list" "$(sa_pull_patch '')" '[{"op":"add","path":"/imagePullSecrets","value":[{"name":"it-registry"}]}]'
eq "sa_pull_patch: existing secrets are kept, ours appended" "$(sa_pull_patch 'regcred')" '[{"op":"add","path":"/imagePullSecrets/-","value":{"name":"it-registry"}}]'
eq "sa_pull_patch: already there means no patch" "$(sa_pull_patch 'regcred it-registry')" ""

rendered=$'---\nkind: Secret\nmetadata:\n  name: own-secret\n---\nkind: Deployment\nmetadata:\n  name: api\nspec:\n  template:\n    spec:\n      imagePullSecrets:\n        - name: regcred\n        - name: "own-secret"\n      containers:\n        - name: c\n---\nkind: ServiceAccount\nmetadata:\n  name: sa\nimagePullSecrets:\n- name: other\n'
eq "pull_secret_names: referenced names, minus Secrets the chart renders" "$(pull_secret_names <<< "${rendered}" | tr '\n' ' ')" "other regcred "

pods=$'stuck\t\tErrImagePull \tReplicaSet\nbackoff\t\t ImagePullBackOff\tJob\nnamed\tregcred\tImagePullBackOff \tReplicaSet\nbare\t\tErrImagePull \t\nrunning\t\t \tReplicaSet\n'
eq "pods_to_recreate: controller-owned, no pull secrets, stuck on a pull" "$(pods_to_recreate <<< "${pods}" | tr '\n' ' ')" "stuck backoff "

# ----------------- Baseline tree with file:// dependencies -----------------
eq "norm_path collapses .." "$(norm_path charts/app/../lib)" "charts/lib"
eq "norm_path keeps a nested path" "$(norm_path deploy/charts/./x)" "deploy/charts/x"
if norm_path charts/../../x >/dev/null; then no "norm_path accepts a path leaving the repository"; else ok "norm_path rejects a path leaving the repository"; fi
deps=$'dependencies:\n  - name: lib\n    repository: "file://../lib"\n  - name: c\n    repository: file://../common # helpers\n  - name: redis\n    repository: https://charts.example.com\n'
eq "file_deps lists file:// repositories, quoted or not" "$(file_deps <<< "${deps}" | tr '\n' ' ')" "../lib ../common "

BR="${WORK}/base-repo"
git init -q -b main "${BR}"
git -C "${BR}" config user.email t@example.com; git -C "${BR}" config user.name t
mkdir -p "${BR}/charts/app/templates" "${BR}/charts/lib/templates" "${BR}/charts/common"
printf 'apiVersion: v2\nname: app\nversion: 1.0.0\ndependencies:\n  - name: lib\n    repository: "file://../lib"\n' > "${BR}/charts/app/Chart.yaml"
printf 'apiVersion: v2\nname: lib\nversion: 1.0.0\ntype: library\ndependencies:\n  - name: common\n    repository: file://../common\n' > "${BR}/charts/lib/Chart.yaml"
printf 'apiVersion: v2\nname: common\nversion: 1.0.0\ntype: library\n' > "${BR}/charts/common/Chart.yaml"
printf 'x\n' > "${BR}/charts/lib/templates/_h.tpl"
git -C "${BR}" add -A; git -C "${BR}" commit -qm base
printf 'changed\n' > "${BR}/charts/lib/templates/_h.tpl"   # the working tree differs from the ref
root=$(mktemp -d)
INSTALL_NAME=app
if (cd "${BR}" && extract_base_tree HEAD charts/app "${root}") \
   && [[ -f "${root}/charts/app/Chart.yaml" && -f "${root}/charts/common/Chart.yaml" && "$(cat "${root}/charts/lib/templates/_h.tpl")" == x ]]; then
  ok "extract_base_tree brings file:// dependencies (recursively) from the ref, in the same layout"
else no "extract_base_tree: $(cd "${root}" && find . -type f)"; fi
printf 'apiVersion: v2\nname: app\nversion: 1.0.1\ndependencies:\n  - name: gone\n    repository: file://../gone\n' > "${BR}/charts/app/Chart.yaml"
git -C "${BR}" commit -qam missing-dep
if (cd "${BR}" && extract_base_tree HEAD charts/app "$(mktemp -d)") >/dev/null 2>&1; then no "extract_base_tree accepted a missing dependency"; else ok "extract_base_tree fails on a file:// dependency missing on the ref"; fi

# ----------------- Baseline plan (shared by the run and the dry run) -----------------
mkdir -p "${BR}/cfg/install"; printf 'a: 1\n' > "${BR}/cfg/install/app.old.yaml"
git -C "${BR}" add -A; git -C "${BR}" commit -qm modes
plan() { (cd "${BR}" && IT_BASE_REF=HEAD IT_INSTALL_VALUES_DIR=cfg/install CHART_DIR="$1" VARIANT="$2" INSTALL_NAME="app${2:+.$2}" baseline_plan); }
eq "baseline_plan: chart on the ref runs" "$(plan charts/app '')" "run"
eq "baseline_plan: mode with its file on the ref runs" "$(plan charts/app old)" "run"
eq "baseline_plan: mode without its file on the ref is skipped" "$(plan charts/app new)" "none-variant"
eq "baseline_plan: chart not on the ref is skipped" "$(plan charts/none '')" "none-chart"
dry=$(grep -c 'baseline_plan' "${SCRIPT}")
if [[ ${dry} -ge 3 ]]; then ok "the dry run and the real run both use baseline_plan"; else no "baseline_plan used ${dry} times"; fi

# ----------------- A readiness timeout still runs the upgrade legs -----------------
# Every helm/kubectl touch is stubbed. An install of the release named in TIMEOUT_ON
# times out only while helm waits, the way real helm does; without the wait it
# succeeds and the release is deployed. The legs after a timeout must still run, and
# an upgrade that then breaks fails with 1, not the 2 the `readiness` class absorbs.
legs() { # <baseline plan> <release that never becomes Ready> <upgrade-from-base rc>
  (
    LOG="${WORK}/legs.log"; : >"${LOG}"
    PLAN="$1" TIMEOUT_ON="$2" UP_BASE_RC="$3"
    build_deps() { :; }; render() { :; }; cleanup() { :; }; pull_watch_start() { :; }; pull_watch_stop() { :; }
    extract_base_tree() { mkdir -p "$3/$2"; }
    baseline_plan() { echo "$PLAN"; }
    # shellcheck disable=SC2317,SC2329 # called by leg_failed in the sourced script
    readiness_rc() { if grep -q 'context deadline exceeded' <<<"$1"; then echo 2; else echo 1; fi; }
    do_install() {
      echo "install $1 wait=${#WAIT[@]}" >>"${LOG}"
      if [[ "$1" == "$TIMEOUT_ON" && ${#WAIT[@]} -gt 0 ]]; then echo 'Error: context deadline exceeded'; return 1; fi
      echo "deployed $1" >>"${LOG}"
    }
    deployed() { grep -q "^deployed $1\$" "${LOG}"; }
    # shellcheck disable=SC2317,SC2329 # called by run in the sourced script
    release_objects() { echo 1; }
    kubectl() { return 0; }
    # shellcheck disable=SC2317,SC2329 # called by run in the sourced script
    select_mode() { MODE=deep; WAIT=(--wait); HOOKS=(); }
    # shellcheck disable=SC2317,SC2329 # called by leg_failed in the sourced script
    diagnose() { echo "diagnose" >>"${LOG}"; }
    helm() {
      [[ "$1" == upgrade ]] || return 0
      echo "upgrade $2 wait=${#WAIT[@]}" >>"${LOG}"
      if [[ "$2" == *-base && "$UP_BASE_RC" != 0 ]]; then return "$UP_BASE_RC"; fi
      echo "deployed $2" >>"${LOG}"
    }
    IT_BASE_REF=HEAD IT_INSTALL_VALUES_DIR=cfg/install IT_BASE_VALUES_DIRS="" \
      run charts/app >/dev/null 2>&1
  ) </dev/null
}
legs_log() { grep -E '^(install|upgrade) ' "${WORK}/legs.log" | paste -sd, -; }
set +e
legs none-chart app 0; rc=$?
eq "readiness: an install timeout exits 2 only after the in-place upgrade ran" "${rc} $(legs_log)" \
  "2 install app wait=1,upgrade app wait=0"
legs run app 0; rc=$?
eq "readiness: after an install timeout the baseline installs without the wait and is upgraded" "${rc} $(legs_log)" \
  "2 install app wait=1,upgrade app wait=0,install app-base wait=0,upgrade app-base wait=0"
eq "readiness: a timeout is diagnosed when it happens, before the next leg" "$(grep -E '^(install|upgrade|diagnose)' "${WORK}/legs.log" | head -2 | paste -sd, -)" "install app wait=1,diagnose"
legs run app-base 0; rc=$?
eq "readiness: a baseline install timeout still runs the upgrade from it" "${rc} $(legs_log)" \
  "2 install app wait=1,upgrade app wait=1,install app-base wait=1,upgrade app-base wait=0"
legs run app 1; rc=$?
eq "readiness: an upgrade that breaks after an install timeout fails with 1" "${rc}" "1"
legs run "" 0; rc=$?
eq "readiness: a chart that becomes Ready runs every leg with the wait and passes" "${rc} $(legs_log)" \
  "0 install app wait=1,upgrade app wait=1,install app-base wait=1,upgrade app-base wait=1"
set -e

exit "${fail}"
