#!/usr/bin/env bash
# Runs the "Resolve configuration" and "Install + upgrade each chart" steps of
# helm-install-test.yml as written, against a fixture repository and a stub of
# install-test.sh whose install result is scripted per chart and mode (its --variants
# and --allow-class answers come from the real script).
# Requires bash, git, jq and mikefarah/yq v4.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "$0")/../.." && pwd)"
WORKFLOW="${WORKFLOW:-${ROOT}/.github/workflows/helm-install-test.yml}"
REAL_SCRIPT="${ROOT}/src/test/helm-install-test/install-test.sh"
step() { yq ".jobs.install-test.steps[] | select(.name == \"$1\") | .run" "${WORKFLOW}"; }
CFG=$(step "Resolve configuration")
LOOP=$(step "Install + upgrade each chart")
for s in "${CFG}" "${LOOP}"; do
  [[ -n ${s} && ${s} != null ]] || { echo "not ok - step not found" >&2; exit 1; }
done

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT
printf '%s\n' "${CFG}" > "${WORK}/cfg.sh"
printf '%s\n' "${LOOP}" > "${WORK}/loop.sh"

# The stub: --variants / --allow-class go to the real script; an install exits with
# FAKE_RC_<chart>[_<mode>] (non-alphanumerics as _), 0 by default, and records what
# it was given.
cat > "${WORK}/stub.sh" <<STUB
#!/usr/bin/env bash
case "\$1" in --variants|--allow-class) exec bash "${REAL_SCRIPT}" "\$@" ;; esac
key="\$(basename "\$1")\${3:+.\$3}"
echo "\$key dir=\$1 lic=\${IT_LICENSE_KEY:-} car=\${IT_LICENSE_KEY_CARADHRAS:-} pull=\${IT_PULL_SECRET:-} dry=\${IT_DRY_RUN:-} base=\${IT_BASE_REF} layered=\$(printf '%s' "\${IT_BASE_VALUES_DIRS}" | tr '\n' ,)" >> "${WORK}/calls"
var="FAKE_RC_\${key//[^A-Za-z0-9]/_}"
exit "\${!var:-0}"
STUB

REPO="${WORK}/repo"
git init -q -b main "${REPO}"
git -C "${REPO}" config user.email test@example.com
git -C "${REPO}" config user.name test
mkdir -p "${REPO}/deploy/app" "${REPO}/deploy/db" "${REPO}/cfg/install"
printf 'apiVersion: v2\nname: app\nversion: 1.0.0\n' > "${REPO}/deploy/app/Chart.yaml"
printf 'apiVersion: v2\nname: db\nversion: 1.0.0\n' > "${REPO}/deploy/db/Chart.yaml"
printf 'a: 1\n' > "${REPO}/cfg/install/app.multi.yaml"
cat > "${REPO}/allow.txt" <<'TXT'
# known failures
db readiness   # needs a datastore
app.multi      # any
TXT
git -C "${REPO}" add -A
git -C "${REPO}" commit -qm base
git -C "${REPO}" update-ref refs/remotes/origin/main HEAD
git -C "${REPO}" update-ref refs/remotes/origin/release HEAD

fail=0
ok() { echo "ok - $1"; }
no() { echo "not ok - $1"; fail=1; }

# ----------------- Resolve configuration -----------------
cfg() { # sets RC; env overrides through the caller
  : > "${WORK}/out"
  set +e
  (cd "${REPO}" && EVENT_NAME="${EVENT:-pull_request}" BASE_REF_INPUT="${BASE:-}" DEFAULT_BRANCH=main \
    VALUES_DIRS="${VDIRS:-$'./cfg/render/\ncfg/install\ncfg/extra'}" INSTALL_VALUES_DIR=cfg/install/ \
    DRY_RUN=false GITHUB_OUTPUT="${WORK}/out" bash -e "${WORK}/cfg.sh" > "${WORK}/log" 2>&1)
  RC=$?
  set -e
}
cfg
if [[ ${RC} -eq 0 ]] && grep -qx 'base_ref=origin/main' "${WORK}/out"; then ok "base_ref defaults to the default branch"; else no "default base_ref (rc=${RC}): $(cat "${WORK}/log" "${WORK}/out")"; fi
want=$'base_values_dirs<<__DIRS__\ncfg/render\ncfg/extra\n__DIRS__'
if grep -qF "${want}" <<< "$(cat "${WORK}/out")"; then ok "layered dirs: every values dir but the install dir, in order, normalised"; else no "layered dirs: $(cat "${WORK}/out")"; fi
if grep -qx 'install_values_dir=cfg/install' "${WORK}/out"; then ok "install dir normalised"; else no "install dir: $(cat "${WORK}/out")"; fi
BASE=release cfg
if [[ ${RC} -eq 0 ]] && grep -qx 'base_ref=origin/release' "${WORK}/out"; then ok "base_ref input wins"; else no "base_ref input (rc=${RC})"; fi
BASE=missing cfg
if [[ ${RC} -ne 0 ]] && grep -q 'was not fetched' "${WORK}/log"; then ok "an unfetched base_ref fails"; else no "unfetched base_ref (rc=${RC}): $(cat "${WORK}/log")"; fi
BASE='bad..ref' cfg
if [[ ${RC} -ne 0 ]] && grep -q 'not a branch name' "${WORK}/log"; then ok "an invalid base_ref fails"; else no "invalid base_ref (rc=${RC})"; fi
EVENT=pull_request_target cfg
if [[ ${RC} -ne 0 ]]; then ok "pull_request_target is refused"; else no "pull_request_target ran"; fi

# ----------------- Install loop -----------------
loop() { # <charts>; sets RC; FAKE_RC_* and LICENSES/DRY through the caller
  : > "${WORK}/out"; : > "${WORK}/calls"
  set +e
  (cd "${REPO}" && env CHARTS="$1" CHARTS_PATH=deploy/ IT_SCRIPT="${WORK}/stub.sh" \
    IT_PULL_SECRET="${PULL-it-registry}" IT_INSTALL_VALUES_DIR=cfg/install IT_BASE_VALUES_DIRS=$'cfg/render\ncfg/extra' \
    IT_BASE_REF=origin/main IT_ALLOW_FAILURE_FILE=allow.txt CHART_LICENSE_KEYS="${LICENSES:-}" \
    CARADHRAS_LICENSE_KEY="${CARADHRAS:-}" DRY_RUN="${DRY:-false}" GITHUB_OUTPUT="${WORK}/out" \
    bash -e "${WORK}/loop.sh" > "${WORK}/log" 2>&1)
  RC=$?
  set -e
  ALLOWED=$(sed -n 's/^allowed_failures=//p' "${WORK}/out" | tail -1)
}
log_has() { grep -qF -- "$1" "${WORK}/log"; }

loop "  "
if [[ ${RC} -eq 0 ]] && log_has "nothing to test"; then ok "an empty scope passes"; else no "empty scope (rc=${RC})"; fi

loop "app db"
calls=$(cut -d' ' -f1 "${WORK}/calls" | tr '\n' ' ')
if [[ "${calls}" == "app app.multi db " ]]; then ok "each chart, then each mode variant, is installed"; else no "install order: '${calls}'"; fi
if grep -q '^app dir=deploy/app ' "${WORK}/calls"; then ok "charts_path is the chart dir prefix (trailing slash dropped)"; else no "chart dir: $(cat "${WORK}/calls")"; fi
if grep -q 'base=origin/main layered=cfg/render,cfg/extra' "${WORK}/calls"; then ok "the baseline and layered dirs reach the script"; else no "env: $(cat "${WORK}/calls")"; fi
if [[ ${RC} -eq 0 ]] && log_has "[db] installed and became Ready but is still allow-listed" && log_has "[app.multi] installed and became Ready but is still allow-listed"; then
  ok "a passing allow-listed chart gets the still-allow-listed notice"
else no "still allow-listed notice (rc=${RC}): $(cat "${WORK}/log")"; fi
if ! log_has "[app] installed and became Ready but is still"; then ok "no notice for a chart that is not listed"; else no "notice for unlisted chart"; fi

PULL="" loop "db"
if ! log_has "still allow-listed"; then ok "no still-allow-listed notice in shallow mode"; else no "notice in shallow mode"; fi

FAKE_RC_db=2 loop "db"
if [[ ${RC} -eq 0 && "${ALLOWED}" == "db" ]] && log_has "allow-listed as 'readiness'"; then ok "readiness class absorbs exit 2"; else no "readiness exit 2 (rc=${RC} allowed='${ALLOWED}')"; fi
FAKE_RC_db=1 loop "db"
if [[ ${RC} -ne 0 ]] && log_has "Install/upgrade test failed for: db"; then ok "readiness class does not absorb exit 1"; else no "readiness exit 1 (rc=${RC})"; fi
FAKE_RC_app_multi=1 loop "app"
if [[ ${RC} -eq 0 && "${ALLOWED}" == "app.multi" ]]; then ok "class any absorbs every failure of the named mode"; else no "any (rc=${RC} allowed='${ALLOWED}')"; fi
FAKE_RC_app=2 loop "app"
if [[ ${RC} -ne 0 ]] && log_has "failed for: app"; then ok "a mode's line does not cover the default install"; else no "mode line covers default (rc=${RC})"; fi
FAKE_RC_app=1 FAKE_RC_db=1 loop "app db"
if [[ ${RC} -ne 0 ]] && log_has "failed for: app" && [[ "${ALLOWED}" == "" ]]; then ok "an unlisted failure fails the gate; the others still run"; else no "mixed (rc=${RC} allowed='${ALLOWED}')"; fi
if [[ $(wc -l < "${WORK}/calls") -eq 3 ]]; then ok "a failure does not stop the loop"; else no "loop stopped: $(cat "${WORK}/calls")"; fi

LICENSES='{"app":"lic-app","other":"lic-other"}' CARADHRAS=car-1 loop "app db"
if grep -q '^app dir=deploy/app lic=lic-app car=car-1 ' "${WORK}/calls" && grep -q '^app.multi .*lic=lic-app car=car-1 ' "${WORK}/calls" \
   && grep -q '^db dir=deploy/db lic= car=car-1 ' "${WORK}/calls"; then
  ok "each chart gets its own license (modes too), the shared one goes to all"
else no "licenses: $(cat "${WORK}/calls")"; fi
if log_has "::add-mask::lic-app" && log_has "::add-mask::lic-other" && log_has "::add-mask::car-1"; then ok "every license value is masked"; else no "masking: $(cat "${WORK}/log")"; fi
first_mask=$(grep -n 'add-mask' "${WORK}/log" | head -1 | cut -d: -f1)
first_other=$(grep -vn 'add-mask' "${WORK}/log" | head -1 | cut -d: -f1)
if [[ ${first_mask} -lt ${first_other} ]]; then ok "masks are set before anything else prints"; else no "mask order"; fi
if [[ $(grep -v 'add-mask' "${WORK}/log" | grep -c 'lic-app\|lic-other\|car-1') -eq 0 ]]; then ok "no license value printed outside add-mask"; else no "license printed"; fi
if log_has "license: CHART_LICENSE_KEYS[app] set" && ! log_has "CHART_LICENSE_KEYS[db]"; then ok "license presence reported by key, never by value"; else no "license report"; fi

LICENSES='not json' loop "app"
if [[ ${RC} -ne 0 ]] && log_has "must be a JSON object" && [[ ! -s "${WORK}/calls" ]] && ! log_has "not json"; then ok "invalid CHART_LICENSE_KEYS fails before any install, without echoing it"; else no "invalid json (rc=${RC})"; fi
LICENSES='{"app":1}' loop "app"
if [[ ${RC} -ne 0 ]]; then ok "a non-string license fails"; else no "non-string license accepted"; fi

DRY=true PULL="" loop "db"
if [[ ${RC} -eq 0 ]] && grep -q '^db .*dry=1 ' "${WORK}/calls" && log_has "allow-listed: readiness"; then ok "dry_run reaches the script and reports the allow-list class"; else no "dry run (rc=${RC}): $(cat "${WORK}/log")"; fi

# A fork pull request never reaches the self-hosted runner: the job itself is skipped.
# shellcheck disable=SC2016 # the literal Actions expression, not a shell one
if [[ "$(yq '.jobs.install-test.if' "${WORKFLOW}")" == '${{ !github.event.pull_request.head.repo.fork }}' ]]; then ok "the job is skipped on a fork pull request"; else no "the job has no fork guard: $(yq '.jobs.install-test.if' "${WORKFLOW}")"; fi

exit "${fail}"
